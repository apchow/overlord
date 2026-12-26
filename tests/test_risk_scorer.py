"""Tests for risk_scorer (System #4, step 3). Standard library only; no app import."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gst_validator
import matcher_flags
import risk_scorer as rs


def test_clean_invoice_is_low_and_bulk_approvable():
    result = rs.score_invoice({"variance": 0.0, "po_authorized": 500.0}, [], [], [])
    assert result == {"score": 0, "band": "LOW", "bulk_approvable": True, "forced_critical": False, "reasons": []}


def test_band_edges():
    assert [rs.band_for(s) for s in (0, 24, 25, 49, 50, 74, 75, 100)] == [
        "LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH", "CRITICAL", "CRITICAL",
    ]


def test_variance_points_scale_with_overbilling_and_cap():
    small = rs.score_invoice({"variance": 50.0, "po_authorized": 500.0})
    assert small["score"] == 13 and small["band"] == "LOW"
    big = rs.score_invoice({"variance": 5000.0, "po_authorized": 500.0})
    assert big["score"] == 40 and big["band"] == "MEDIUM"
    no_po = rs.score_invoice({"variance": 10.0, "po_authorized": 0})
    assert no_po["score"] == 25


def test_reasons_add_up_to_the_score():
    recon = {"variance": 100.0, "po_authorized": 500.0, "chaos_triggered": True, "flagged_items": [{}, {}]}
    flags = [{"code": "UNMATCHED_PO", "severity": "MEDIUM", "field": "po_ref", "detail": "x"}]
    result = rs.score_invoice(recon, [], flags, [])
    assert [r["code"] for r in result["reasons"]] == ["OVER_PO", "GR_MISMATCH", "FLAGGED_LINES", "UNMATCHED_PO"]
    assert result["score"] == 16 + 25 + 16 + 15 == sum(r["points"] for r in result["reasons"])
    assert result["band"] == "HIGH" and result["bulk_approvable"] is False


def test_critical_policy_forces_critical_band():
    violations = [{"rule_id": "POL-001", "rule_name": "Setup fee", "severity": "CRITICAL"}]
    result = rs.score_invoice({}, violations)
    assert result["band"] == "CRITICAL" and result["score"] == 75 and result["forced_critical"] is True


def test_score_is_capped_at_100():
    flags = [{"code": f"X{i}", "severity": "HIGH", "field": "f"} for i in range(5)]
    assert rs.score_invoice({}, [], flags)["score"] == 100


def test_same_code_and_field_from_matcher_and_gst_counts_once():
    dup = {"code": "MISSING_GSTIN", "severity": "HIGH", "field": "vendor_gstin", "detail": "none"}
    result = rs.score_invoice({}, [], [dup], [dup])
    assert result["score"] == 30 and len(result["reasons"]) == 1


def test_end_to_end_with_validator_and_matcher_is_deterministic():
    po = {"po_number": "PO-1", "vendor_gstin": "", "line_items": [{"description": "Bolts", "amount": 100.0}]}
    invoice = {
        "invoice_number": "A1", "po_ref": "PO-1", "vendor_gstin": "",
        "line_items": [{"description": "Bolts", "amount": 100.0, "tax_rate": 18}],
        "tax_split": {"igst": 18.0}, "billed_total": 118.0,
    }
    gst = gst_validator.validate_invoice_gst(invoice)
    flags = matcher_flags.compute_matcher_flags(po, {"verified": True}, invoice)
    first = rs.score_invoice({"variance": 0.0, "po_authorized": 118.0}, [], flags, gst)
    second = rs.score_invoice({"variance": 0.0, "po_authorized": 118.0}, [], flags, gst)
    assert first == second
    assert [r["code"] for r in first["reasons"]] == ["MISSING_GSTIN"]
    assert first["band"] == "MEDIUM"
