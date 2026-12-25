"""System #4 step 4b: the auditor node adds GST findings, matcher flags and a risk score."""
from __future__ import annotations

from pathlib import Path

import pytest

import app
import storage


def _state(tmp_path: Path, client_id: str, po_text: str, inv_text: str) -> dict:
    return {
        "po_text": po_text,
        "invoice_text": inv_text,
        "po_data": app.parse_po_document(po_text),
        "invoice_data": app.parse_invoice_document(inv_text, apply_tax=False),
        "gr_data": {"expected_qty": 10, "delivered_qty": 10, "chaos_triggered": False},
        "audit_mode": "3-Way Match",
        "apply_tax": False,
        "chaos_mode": False,
        "scenario_name": app.DEFAULT_SCENARIO,
        "custom_rule": "",
        "policies": [],
        "client_id": client_id,
        "db_path": str(tmp_path / "overlord.db"),
        "persist_to_global_ledger": False,
        "logs": [],
    }


def test_auditor_node_scores_and_stores_risk_without_changing_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    sc = app.SCENARIOS[app.DEFAULT_SCENARIO]
    state = _state(tmp_path, "risk_client", sc["po_text"], sc["inv_text"])
    result = app.auditor_node(state)
    disc = result["discrepancy"]
    risk = disc["risk"]
    assert 0 <= risk["score"] <= 100 and risk["band"] in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}
    assert isinstance(disc["gst_findings"], list) and isinstance(disc["matcher_flags"], list)
    # The score is information only: the hold decision is the reconciliation's, as before.
    assert result["status"] == ("flagged" if disc["detected"] else "cleared")
    assert any("[RISK] Score" in line for line in result["logs"])

    rows = storage.get_client_ledger("risk_client", db_path=tmp_path / "overlord.db")
    assert rows[0]["risk_score"] == risk["score"] and rows[0]["risk_band"] == risk["band"]

    # Running the same PO + invoice pair again is a re-audit, not a duplicate invoice.
    again = app.auditor_node(_state(tmp_path, "risk_client", sc["po_text"], sc["inv_text"]))
    assert "DUPLICATE_INVOICE" not in [f["code"] for f in again["discrepancy"]["matcher_flags"]]


def test_same_invoice_number_against_another_po_is_flagged_duplicate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    po_a = "PURCHASE ORDER PO-7001\nVendor: Acme Tools\n1. Bolts: $100.00\nAuthorized PO Total: $100.00\n"
    po_b = po_a.replace("PO-7001", "PO-7002")
    inv = (
        "INVOICE INV-555\nVendor: Acme Tools\nPO Reference: {po}\n1. Bolts: $100.00\n"
        "Total Amount Due: $100.00\n"
    )
    app.auditor_node(_state(tmp_path, "dup_client", po_a, inv.format(po="PO-7001")))
    second = app.auditor_node(_state(tmp_path, "dup_client", po_b, inv.format(po="PO-7002")))
    codes = [f["code"] for f in second["discrepancy"]["matcher_flags"]]
    assert "DUPLICATE_INVOICE" in codes
    assert second["discrepancy"]["risk"]["band"] == "CRITICAL"
    # Another client's ledger is never used as history.
    other = app.auditor_node(_state(tmp_path, "other_client", po_b, inv.format(po="PO-7002")))
    assert "DUPLICATE_INVOICE" not in [f["code"] for f in other["discrepancy"]["matcher_flags"]]
