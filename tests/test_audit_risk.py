"""Tests for audit_risk and the named defaults for the two open questions. No app import."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import audit_risk
import matcher_flags
import risk_scorer

PO = {"po_number": "PO-9", "vendor": "Acme", "line_items": [{"description": "Bolts", "amount": 100.0}]}
INVOICE = {
    "invoice_number": "INV-9", "po_ref": "PO-9", "vendor": "Acme", "invoice_date": "2026-12-01",
    "line_items": [{"description": "Bolts", "amount": 100.0}], "billed_total": 100.0,
}
LEDGER_ROW = {"po_id": "PO-9", "invoice_id": "INV-9", "vendor": "Acme", "invoice_billed": 100.0,
              "invoice_date": "2026-12-01", "audit_mode": "3-Way Match"}


def test_reaudit_of_same_pair_is_not_a_duplicate_by_default():
    assert audit_risk.history_from_ledger_rows([LEDGER_ROW], po_id="PO-9", invoice_id="inv-9") == []
    kept = audit_risk.history_from_ledger_rows(
        [LEDGER_ROW], po_id="PO-9", invoice_id="INV-9", reaudit_counts_as_duplicate=True
    )
    assert kept[0]["invoice_number"] == "INV-9"


def test_same_invoice_against_another_po_is_a_duplicate_and_critical():
    history = audit_risk.history_from_ledger_rows([dict(LEDGER_ROW, po_id="PO-8")], po_id="PO-9", invoice_id="INV-9")
    result = audit_risk.assess_invoice(PO, {"verified": True}, INVOICE, {"variance": 0.0}, [], history)
    assert [f["code"] for f in result["matcher_flags"]] == ["DUPLICATE_INVOICE"]
    assert result["risk"]["band"] == "CRITICAL" and result["risk"]["forced_critical"] is True


def test_critical_override_can_be_switched_off():
    flags = [{"code": "DUPLICATE_INVOICE", "severity": "CRITICAL", "field": "invoice_number"}]
    on = risk_scorer.score_invoice({}, [], flags)
    off = risk_scorer.score_invoice({}, [], flags, force_critical=False)
    assert (on["band"], on["score"]) == ("CRITICAL", 75)
    assert (off["band"], off["score"], off["forced_critical"]) == ("HIGH", 60, False)


def test_possible_duplicate_check_can_be_switched_off():
    prior = dict(INVOICE, invoice_number="INV-8")
    assert [f["code"] for f in matcher_flags.duplicate_flags(INVOICE, [prior])] == ["POSSIBLE_DUPLICATE_INVOICE"]
    assert matcher_flags.duplicate_flags(INVOICE, [prior], possible_on_amount_and_date=False) == []


def test_clean_invoice_scores_low_and_bad_input_never_raises():
    clean = audit_risk.assess_invoice(PO, {"verified": True}, INVOICE, {"variance": 0.0, "po_authorized": 100.0})
    assert clean["risk"]["band"] == "LOW" and clean["gst_findings"] == [] and clean["matcher_flags"] == []
    odd = audit_risk.assess_invoice(None, None, {"line_items": [{"tax_rate": "abc"}], "tax_split": "x"})
    assert isinstance(odd["risk"]["score"], int)
