"""System #4 end to end: intake -> risk score -> human approve -> Tally/Zoho CSV -> verified chain.

Uses a scratch SQLite ledger and a scratch client DB. No network and no hosted database.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest

import app
import batch_runner
import executive_brief
import overlord_db
import policy_engine
import storage

CLIENT = "e2e_traders"


@pytest.fixture()
def scratch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    db_path = tmp_path / "clients.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setenv("OVERLORD_DB_PATH", str(db_path))
    pol = tmp_path / "policies.json"
    policy_engine.save_policies(policy_engine.DEFAULT_POLICIES, path=pol)
    monkeypatch.setattr(policy_engine, "POLICY_FILE", pol)
    monkeypatch.setattr(app, "AUDIT_RECEIPTS_PATH", str(tmp_path / "receipts.jsonl"))
    monkeypatch.setattr(app, "CERT_EXPORT_DIR", str(tmp_path / "exports"))
    overlord_db.configure_database(f"sqlite:///{(tmp_path / 'ledger.sqlite3').as_posix()}")
    storage.init_db(db_path)
    try:
        yield tmp_path
    finally:
        overlord_db.configure_database(None)


def _pair(root: Path) -> tuple[Path, Path]:
    po = root / "PO_8801.txt"
    inv = root / "INV_8801.txt"
    po.write_text(
        "PURCHASE ORDER PO-8801\nVendor: Shakti Steel Traders\nPO Reference: PO-8801\n"
        "1. MS Angle 50x50: $500.00\nAuthorized PO Total: $500.00\n",
        encoding="utf-8",
    )
    inv.write_text(
        "INVOICE INV-8801\nVendor: Shakti Steel Traders\nPO Reference: PO-8801\n"
        "1. MS Angle 50x50: $500.00\n2. Setup Fee: $100.00\nTotal Amount Due: $600.00\n",
        encoding="utf-8",
    )
    return po, inv


def test_intake_to_verified_ledger(scratch: Path) -> None:
    po, inv = _pair(scratch)

    # 1. Intake: the batch runner audits the pair for this client.
    result = batch_runner.run_batch_audit([str(po)], [str(inv)], client_id=CLIENT)
    row = result["summary_rows"][0]
    assert row["status"] == "FLAGGED"

    # 2. Risk score: stored with the run and shown in the review queue.
    risk = row["risk"]
    assert risk["band"] in {"MEDIUM", "HIGH", "CRITICAL"} and risk["score"] >= 25
    queue = storage.list_review_queue(CLIENT)
    assert len(queue) == 1
    held = queue[0]
    assert held["risk_score"] == risk["score"] and held["risk_band"] == risk["band"]
    assert held["audit_uid"], "the run should be linked to its chained audit record"

    # 3. Human review: approve the held invoice.
    _rows, msg = app.submit_review_decision(CLIENT, held["id"], "Approved", "Setup fee agreed by phone", False)
    assert "approved for payment" in msg
    assert storage.list_review_queue(CLIENT) == []

    # 4. Tally / Zoho CSV carries the GST and risk columns.
    brief = executive_brief.build_batch_brief_data(result)
    exported = list(csv.DictReader(io.StringIO(executive_brief.render_tally_zoho_csv(brief))))
    assert exported[0]["Invoice_No"] == "INV-8801"
    assert exported[0]["Risk_Score"] == str(risk["score"]) and exported[0]["Risk_Band"] == risk["band"]

    # 5. The SHA-256 chain verifies, and this client's events are the audit and the decision.
    proof = overlord_db.verify_compliance_ledger(client_id=CLIENT)
    assert proof["valid"] is True
    kinds = [e["event_type"] for e in overlord_db.list_compliance_events(client_id=CLIENT)]
    assert kinds[0] == "REVIEW_DECISION" and "OVERLORD_AUDIT" in kinds
    decision = overlord_db.list_compliance_events(client_id=CLIENT)[0]["record"]
    assert decision["decision"] == "approved" and decision["risk_score"] == risk["score"]
    assert proof["client_events_checked"] == len(kinds)
    # Nothing from this client leaks into another workspace's view of the chain.
    assert overlord_db.list_compliance_events(client_id="someone_else") == []
