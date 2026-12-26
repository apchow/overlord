"""Tests for matcher_flags (System #4, step 2). Standard library only; no app import."""
from __future__ import annotations

import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import matcher_flags as mf

PO = {
    "po_number": "PO-1001",
    "vendor": "Acme Fasteners",
    "vendor_gstin": "29AAPFU0939F1ZV",
    "line_items": [
        {"description": "Steel bolts", "amount": 400.0},
        {"description": "Washers", "amount": 100.0},
    ],
    "authorized_amount": 500.0,
    "math_check": {"consistent": True},
}
GR = {"verified": True, "chaos_triggered": False}
INVOICE = {
    "invoice_number": "INV-77",
    "po_ref": "PO-1001",
    "vendor": "Acme Fasteners",
    "vendor_gstin": "29AAPFU0939F1ZV",
    "invoice_date": "2026-12-01",
    "line_items": [
        {"description": "Steel bolts", "amount": 400.0},
        {"description": "Washers", "amount": 100.0},
    ],
    "tax_split": {"cgst": 45.0, "sgst": 45.0},
    "billed_total": 590.0,
    "math_check": {"consistent": True},
}


def _codes(findings):
    return [f["code"] for f in findings]


def _inv(**changes):
    inv = copy.deepcopy(INVOICE)
    inv.update(changes)
    return inv


def test_clean_match_has_no_flags():
    assert mf.compute_matcher_flags(PO, GR, INVOICE, history=[]) == []


def test_same_vendor_and_number_is_a_duplicate():
    prior = _inv(invoice_number="inv 77", billed_total=10.0)
    assert _codes(mf.compute_matcher_flags(PO, GR, INVOICE, history=[prior])) == ["DUPLICATE_INVOICE"]


def test_same_number_from_another_vendor_is_not_a_duplicate():
    prior = _inv(vendor_gstin="27AAPFU0939F1ZV")
    assert mf.compute_matcher_flags(PO, GR, INVOICE, history=[prior]) == []


def test_same_vendor_total_and_date_with_new_number_is_a_possible_duplicate():
    prior = _inv(invoice_number="INV-76")
    findings = mf.compute_matcher_flags(PO, GR, INVOICE, history=[prior, prior])
    assert _codes(findings) == ["POSSIBLE_DUPLICATE_INVOICE"]
    assert findings[0]["severity"] == "MEDIUM"


def test_math_mismatch_is_reported_for_invoice_and_po():
    bad = {"consistent": False, "line_sum": 500, "tax_sum": 90, "expected_total": 590, "extracted_total": 650}
    po = dict(PO, math_check=bad)
    findings = mf.compute_matcher_flags(po, GR, _inv(math_check=bad))
    assert [(f["code"], f["field"]) for f in findings] == [
        ("MATH_MISMATCH", "invoice.math_check"),
        ("MATH_MISMATCH", "po.math_check"),
    ]
    assert "650.00" in findings[0]["detail"]


def test_missing_gstin_when_taxed_or_po_names_one():
    assert _codes(mf.compute_matcher_flags(PO, GR, _inv(vendor_gstin=""))) == ["MISSING_GSTIN"]
    untaxed = _inv(vendor_gstin="", tax_split={})
    po_without = dict(PO, vendor_gstin="")
    assert mf.compute_matcher_flags(po_without, GR, untaxed) == []


def test_unmatched_po_cases():
    assert _codes(mf.compute_matcher_flags(None, GR, INVOICE)) == ["UNMATCHED_PO"]
    assert [f["severity"] for f in mf.compute_matcher_flags(PO, GR, _inv(po_ref=""))] == ["MEDIUM"]
    other = mf.compute_matcher_flags(PO, GR, _inv(po_ref="PO-2002"))
    assert _codes(other) == ["UNMATCHED_PO"] and "PO-2002" in other[0]["detail"]
    vendor = mf.compute_matcher_flags(PO, GR, _inv(vendor_gstin="27AAPFU0939F1ZV"))
    assert [(f["code"], f["field"]) for f in vendor] == [("UNMATCHED_PO", "vendor")]


def test_received_but_unbilled_po_line_is_flagged_only_when_gr_verified():
    partial = _inv(line_items=[{"description": "Steel bolts", "amount": 400.0}])
    findings = mf.compute_matcher_flags(PO, GR, partial)
    assert _codes(findings) == ["POTENTIAL_UNBILLED_WORK"]
    assert "Washers" in findings[0]["detail"] and "100.00" in findings[0]["detail"]
    assert mf.compute_matcher_flags(PO, {"verified": False}, partial) == []


def test_flags_do_not_mutate_inputs():
    po, gr, inv = copy.deepcopy(PO), copy.deepcopy(GR), copy.deepcopy(INVOICE)
    mf.compute_matcher_flags(po, gr, inv, history=[copy.deepcopy(INVOICE)])
    assert (po, gr, inv) == (PO, GR, INVOICE)
