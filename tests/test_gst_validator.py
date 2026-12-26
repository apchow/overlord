"""Tests for gst_validator (System #4, step 1). Standard library only; no app import."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import gst_validator as gv


def _gstin(state: str, body: str = "AAPFU0939F1Z") -> str:
    """Build a GSTIN with a correct checksum for the given state code."""
    first14 = state + body
    return first14 + gv.gstin_check_char(first14)


KA_VENDOR = _gstin("29")
KA_BUYER = _gstin("29", "AABCT1332L1Z")
MH_BUYER = _gstin("27", "AABCT1332L1Z")


def _codes(findings):
    return sorted(f["code"] for f in findings)


def test_known_valid_gstin_passes_checksum():
    result = gv.validate_gstin("27aapfu0939f1zv ")
    assert result == {"gstin": "27AAPFU0939F1ZV", "valid": True, "errors": [], "state_code": "27"}


def test_gstin_errors_are_specific():
    assert gv.validate_gstin("")["errors"] == ["missing"]
    assert gv.validate_gstin("NOT-A-GSTIN")["errors"] == ["bad_format"]
    assert gv.validate_gstin("27AAPFU0939F1ZA")["errors"] == ["bad_checksum"]
    bad_state = "45AAPFU0939F1Z"
    assert gv.validate_gstin(bad_state + gv.gstin_check_char(bad_state))["errors"] == ["bad_state_code"]


def test_clean_intra_state_invoice_has_no_findings():
    invoice = {
        "vendor_gstin": KA_VENDOR,
        "buyer_gstin": KA_BUYER,
        "tax_split": {"cgst": 90.0, "sgst": 90.0, "igst": 0.0, "place_of_supply": "29-Karnataka"},
        "line_items": [{"description": "Bolts", "tax_rate": 18}],
    }
    assert gv.validate_invoice_gst(invoice) == []


def test_missing_vendor_gstin_on_taxed_invoice_is_flagged():
    invoice = {"tax_split": {"igst": 180.0}, "line_items": []}
    assert _codes(gv.validate_invoice_gst(invoice)) == ["MISSING_GSTIN"]


def test_untaxed_invoice_without_gstin_is_not_flagged():
    assert gv.validate_invoice_gst({"tax_split": {}, "line_items": []}) == []


def test_igst_on_same_state_supply_is_flagged():
    invoice = {
        "vendor_gstin": KA_VENDOR,
        "buyer_gstin": KA_BUYER,
        "tax_split": {"igst": 180.0},
    }
    assert _codes(gv.validate_invoice_gst(invoice)) == ["GST_SUPPLY_TYPE_MISMATCH"]


def test_cgst_sgst_on_inter_state_supply_is_flagged():
    invoice = {
        "vendor_gstin": KA_VENDOR,
        "buyer_gstin": MH_BUYER,
        "tax_split": {"cgst": 90.0, "sgst": 90.0},
    }
    assert _codes(gv.validate_invoice_gst(invoice)) == ["GST_SUPPLY_TYPE_MISMATCH"]


def test_place_of_supply_overrides_buyer_state():
    invoice = {
        "vendor_gstin": KA_VENDOR,
        "buyer_gstin": MH_BUYER,
        "tax_split": {"cgst": 90.0, "sgst": 90.0, "place_of_supply": "29-Karnataka"},
    }
    assert gv.validate_invoice_gst(invoice) == []


def test_unequal_cgst_sgst_and_unknown_rate_are_flagged():
    invoice = {
        "vendor_gstin": KA_VENDOR,
        "buyer_gstin": KA_BUYER,
        "tax_split": {"cgst": 90.0, "sgst": 80.0},
        "line_items": [{"tax_rate": 17}, {"tax_rate": 17}, {"tax_rate": "18"}],
    }
    assert _codes(gv.validate_invoice_gst(invoice)) == ["GST_RATE_UNKNOWN", "GST_SPLIT_UNEQUAL"]


def test_invalid_vendor_and_buyer_gstin_are_flagged_with_severity():
    invoice = {
        "vendor_gstin": "29AAPFU0939F1ZA",
        "buyer_gstin": "27AAPFU0939F1ZA",
        "tax_split": {"igst": 10.0},
    }
    findings = gv.validate_invoice_gst(invoice)
    by_field = {f["field"]: f["severity"] for f in findings}
    assert by_field == {"vendor_gstin": "HIGH", "buyer_gstin": "MEDIUM"}


def test_validator_does_not_mutate_invoice():
    invoice = {"vendor_gstin": " 29aapfu0939f1z ", "tax_split": {"igst": 1.0}}
    snapshot = repr(invoice)
    gv.validate_invoice_gst(invoice)
    assert repr(invoice) == snapshot
