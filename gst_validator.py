"""Offline GST checks for parsed invoices (System #4, step 1).

Pure standard-library code: no network, no LLM. It works on the dicts that
``structured_parser`` already returns (``vendor_gstin``, ``buyer_gstin``, ``tax_split``,
``line_items``), and returns a list of findings. It does not change those dicts.

Checks:
- GSTIN shape, state code and the 15th-character checksum.
- Tax split matches the supply type: same state -> CGST + SGST (equal), different states
  -> IGST only.
- Line tax rates are in the set of known GST rates.
"""
from __future__ import annotations

import re
from typing import Any

GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_SHAPE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

# State / UT codes used in the first two GSTIN digits (01-38), plus 97 (other territory)
# and 99 (centre jurisdiction).
VALID_STATE_CODES: frozenset[str] = frozenset({f"{n:02d}" for n in range(1, 39)} | {"97", "99"})

# Rates seen on Indian GST invoices, old and current slabs. Callers can pass their own set.
KNOWN_GST_RATES: frozenset[float] = frozenset({0.0, 0.1, 0.25, 1.5, 3.0, 5.0, 12.0, 18.0, 28.0, 40.0})

TOLERANCE = 0.01


def normalize_gstin(raw: Any) -> str:
    return re.sub(r"\s+", "", str(raw or "")).upper()


def gstin_check_char(first14: str) -> str:
    """Return the checksum character for the first 14 characters of a GSTIN."""
    total = 0
    for idx, ch in enumerate(first14):
        value = GSTIN_CHARSET.index(ch)
        product = value * (2 if idx % 2 else 1)
        total += product // 36 + product % 36
    return GSTIN_CHARSET[(36 - total % 36) % 36]


def validate_gstin(raw: Any) -> dict[str, Any]:
    """Validate one GSTIN. Returns ``{"gstin", "valid", "errors", "state_code"}``."""
    gstin = normalize_gstin(raw)
    errors: list[str] = []
    if not gstin:
        return {"gstin": "", "valid": False, "errors": ["missing"], "state_code": ""}
    if not GSTIN_SHAPE.match(gstin):
        errors.append("bad_format")
        return {"gstin": gstin, "valid": False, "errors": errors, "state_code": gstin[:2]}
    state = gstin[:2]
    if state not in VALID_STATE_CODES:
        errors.append("bad_state_code")
    if gstin_check_char(gstin[:14]) != gstin[14]:
        errors.append("bad_checksum")
    return {"gstin": gstin, "valid": not errors, "errors": errors, "state_code": state}


def _place_of_supply_code(place: Any) -> str:
    """Pull a two-digit state code out of a place-of-supply string such as '29-Karnataka'."""
    m = re.match(r"\s*(\d{2})\b", str(place or ""))
    return m.group(1) if m else ""


def _f(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _finding(code: str, severity: str, field: str, detail: str) -> dict[str, Any]:
    return {"code": code, "severity": severity, "field": field, "detail": detail}


def validate_invoice_gst(
    invoice: dict[str, Any],
    *,
    known_rates: frozenset[float] | set[float] | None = None,
) -> list[dict[str, Any]]:
    """Run every GST check on one parsed invoice dict and return the findings (may be empty)."""
    findings: list[dict[str, Any]] = []
    inv = invoice or {}
    split = inv.get("tax_split") or {}
    cgst, sgst, igst = _f(split.get("cgst")), _f(split.get("sgst")), _f(split.get("igst"))
    has_tax = (cgst + sgst + igst) > TOLERANCE or _f(split.get("total_tax")) > TOLERANCE

    vendor_raw = inv.get("vendor_gstin") or inv.get("gstin") or ""
    vendor = validate_gstin(vendor_raw)
    if not vendor["gstin"]:
        if has_tax:
            findings.append(_finding(
                "MISSING_GSTIN", "HIGH", "vendor_gstin",
                "Invoice charges GST but shows no vendor GSTIN.",
            ))
    elif not vendor["valid"]:
        findings.append(_finding(
            "GSTIN_INVALID", "HIGH", "vendor_gstin",
            f"Vendor GSTIN {vendor['gstin']} failed: {', '.join(vendor['errors'])}.",
        ))

    buyer = validate_gstin(inv.get("buyer_gstin") or "")
    if buyer["gstin"] and not buyer["valid"]:
        findings.append(_finding(
            "GSTIN_INVALID", "MEDIUM", "buyer_gstin",
            f"Buyer GSTIN {buyer['gstin']} failed: {', '.join(buyer['errors'])}.",
        ))

    supplier_state = vendor["state_code"] if vendor["valid"] else ""
    supply_state = _place_of_supply_code(split.get("place_of_supply")) or (
        buyer["state_code"] if buyer["valid"] else ""
    )
    if has_tax and supplier_state and supply_state:
        if supplier_state == supply_state:
            if igst > TOLERANCE:
                findings.append(_finding(
                    "GST_SUPPLY_TYPE_MISMATCH", "HIGH", "tax_split.igst",
                    f"Supplier and place of supply are both state {supplier_state}, so CGST + SGST "
                    f"are due, but the invoice charges IGST {igst:,.2f}.",
                ))
            if abs(cgst - sgst) > TOLERANCE:
                findings.append(_finding(
                    "GST_SPLIT_UNEQUAL", "MEDIUM", "tax_split",
                    f"CGST {cgst:,.2f} and SGST {sgst:,.2f} should be equal.",
                ))
        else:
            if cgst > TOLERANCE or sgst > TOLERANCE:
                findings.append(_finding(
                    "GST_SUPPLY_TYPE_MISMATCH", "HIGH", "tax_split",
                    f"Supplier state {supplier_state} differs from place of supply {supply_state}, so "
                    f"IGST is due, but the invoice charges CGST/SGST.",
                ))

    rates = frozenset(known_rates) if known_rates is not None else KNOWN_GST_RATES
    seen_rates: set[float] = set()
    for item in inv.get("line_items") or []:
        rate = item.get("tax_rate")
        if rate in (None, ""):
            continue
        rate_f = round(_f(rate), 2)
        if rate_f and rate_f not in rates and rate_f not in seen_rates:
            seen_rates.add(rate_f)
            findings.append(_finding(
                "GST_RATE_UNKNOWN", "MEDIUM", "line_items.tax_rate",
                f"Line tax rate {rate_f:g}% is not a known GST rate.",
            ))
    return findings
