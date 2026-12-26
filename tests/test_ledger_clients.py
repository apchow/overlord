"""System #4 step 5: client_id on every chained ledger entry, and review decisions on the chain."""
from __future__ import annotations

from pathlib import Path

import pytest

import overlord_db
import storage


@pytest.fixture()
def ledger(tmp_path: Path):
    overlord_db.configure_database(f"sqlite:///{(tmp_path / 'ledger.sqlite3').as_posix()}")
    try:
        overlord_db.init_db()
        yield tmp_path
    finally:
        overlord_db.configure_database(None)


def _audit(client_id: str, po: str) -> dict:
    return overlord_db.persist_audit_record({
        "event": "OVERLORD_AUDIT", "client_id": client_id, "po_id": po, "invoice_id": f"INV-{po}",
        "status": "FLAGGED", "po_authorized": 100.0, "invoice_billed": 120.0, "variance": 20.0,
        "recovered": 20.0, "policy_violations": [],
    })


def test_audits_and_events_are_filtered_by_client(ledger):
    _audit("acme", "PO-1")
    _audit("beta", "PO-2")
    assert [a["po_id"] for a in overlord_db.list_audits(10, client_id="acme")] == ["PO-1"]
    assert [a["po_id"] for a in overlord_db.list_audits(10, client_id="beta")] == ["PO-2"]
    assert len(overlord_db.list_audits(10)) == 2
    events = overlord_db.list_compliance_events(client_id="acme")
    assert [e["client_id"] for e in events] == ["acme"]


def test_review_decision_is_chained_and_verifies_per_client(ledger):
    audit = _audit("acme", "PO-1")
    _audit("beta", "PO-2")
    event = overlord_db.record_review_decision_event(
        "acme", 7, "Approved", audit_uid=audit["audit_id"], note="ok", risk_score=40, risk_band="MEDIUM"
    )
    assert event["event"] == "REVIEW_DECISION" and len(event["entry_hash"]) == 64
    with pytest.raises(ValueError):
        overlord_db.record_review_decision_event("acme", 7, "maybe")

    whole = overlord_db.verify_compliance_ledger()
    assert whole == {"valid": True, "events_checked": 3, "head_hash": event["entry_hash"]}
    acme = overlord_db.verify_compliance_ledger(client_id="acme")
    assert acme["valid"] is True and acme["client_events_checked"] == 2
    assert overlord_db.verify_compliance_ledger(client_id="beta")["client_events_checked"] == 1
    kinds = [e["event_type"] for e in overlord_db.list_compliance_events(client_id="acme")]
    assert kinds == ["REVIEW_DECISION", "OVERLORD_AUDIT"]


def test_events_written_before_the_client_column_count_as_default(ledger):
    legacy = overlord_db.persist_audit_record({
        "event": "OVERLORD_AUDIT", "po_id": "PO-OLD", "invoice_id": "INV-OLD", "status": "CLEARED",
    })
    assert legacy["audit_id"]
    rows = overlord_db.list_audits(10, client_id=storage.DEFAULT_CLIENT_ID)
    assert [r["po_id"] for r in rows] == ["PO-OLD"]
    assert overlord_db.list_audits(10, client_id="acme") == []
    assert overlord_db.LEGACY_CLIENT_ID == storage.DEFAULT_CLIENT_ID


def test_ledger_rows_never_show_another_clients_chain(ledger, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import app

    db_path = tmp_path / "clients.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setenv("OVERLORD_DB_PATH", str(db_path))
    storage.init_db(db_path)
    _audit("acme", "PO-1")
    rows, _total = app.build_ledger_rows_and_total("beta")
    assert rows == []
    rows, _total = app.build_ledger_rows_and_total("acme")
    assert [r[1] for r in rows] == ["PO-1"]
