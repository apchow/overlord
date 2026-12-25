"""Matcher flags for the intake + approval queue (System #4, step 2).

Pure standard-library code. It reads the dicts Overlord already builds (``po_data``,
``gr_data``, ``invoice_data`` and, when given, the result of ``reconcile_three_way``) and
returns a list of findings with the same shape as ``gst_validator``:
``{"code", "severity", "field", "detail"}``. It never changes those dicts and never calls an
LLM or the network.

Flags:
- ``DUPLICATE_INVOICE``: same vendor and same invoice number as an earlier invoice.
- ``POSSIBLE_DUPLICATE_INVOICE``: same vendor, same total and same date, different number.
- ``MATH_MISMATCH``: the parser's own ``math_check`` says lines + tax do not add up.
- ``MISSING_GSTIN``: no vendor GSTIN on an invoice that charges GST or whose PO names one.
- ``UNMATCHED_PO``: no PO, no PO reference, a reference to another PO, or another vendor.
- ``POTENTIAL_UNBILLED_WORK``: goods were received but PO lines are not billed yet.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

TOLERANCE = 0.01

# Open question 2 in docs/system4/MERGE_PROPOSAL.md: should a different invoice number with the
# same vendor, total and date still be reported? Default: yes, as POSSIBLE_DUPLICATE_INVOICE.
POSSIBLE_DUPLICATE_ON_AMOUNT_AND_DATE = True


def _f(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _key(value: Any) -> str:
    """Case- and punctuation-insensitive key for invoice numbers, PO numbers and names."""
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _vendor_key(doc: dict[str, Any]) -> str:
    gstin = _key(doc.get("vendor_gstin") or doc.get("gstin"))
    return f"gstin:{gstin}" if gstin else (f"name:{_key(doc.get('vendor'))}" if _key(doc.get("vendor")) else "")


def _finding(code: str, severity: str, field: str, detail: str) -> dict[str, Any]:
    return {"code": code, "severity": severity, "field": field, "detail": detail}


def _line_name(desc: Any) -> str:
    core = re.sub(r"\([^)]*\)", " ", str(desc or "").lower())
    core = re.sub(r"^\s*\d+(?:\.\d+)?\s*x\s+", "", core)
    return re.sub(r"[^a-z0-9]+", " ", core).strip()


def duplicate_flags(
    invoice: dict[str, Any],
    history: Iterable[dict[str, Any]] | None,
    *,
    possible_on_amount_and_date: bool | None = None,
) -> list[dict[str, Any]]:
    """Compare one invoice with earlier invoices (same dict shape) for the same client."""
    if possible_on_amount_and_date is None:
        possible_on_amount_and_date = POSSIBLE_DUPLICATE_ON_AMOUNT_AND_DATE
    findings: list[dict[str, Any]] = []
    vendor = _vendor_key(invoice)
    number = _key(invoice.get("invoice_number"))
    total = _f(invoice.get("billed_total"))
    date = str(invoice.get("invoice_date") or "").strip()
    if not vendor:
        return findings
    possible_seen = False
    for prior in history or []:
        if _vendor_key(prior) != vendor:
            continue
        prior_number = _key(prior.get("invoice_number"))
        if number and prior_number == number:
            findings.append(_finding(
                "DUPLICATE_INVOICE", "CRITICAL", "invoice_number",
                f"Invoice {invoice.get('invoice_number')} from this vendor was already received.",
            ))
            return findings
        if (
            possible_on_amount_and_date
            and not possible_seen
            and date
            and str(prior.get("invoice_date") or "").strip() == date
            and total > 0
            and abs(_f(prior.get("billed_total")) - total) <= TOLERANCE
        ):
            possible_seen = True
            findings.append(_finding(
                "POSSIBLE_DUPLICATE_INVOICE", "MEDIUM", "invoice_number",
                f"Another invoice from this vendor on {date} has the same total "
                f"({total:,.2f}) under number {prior.get('invoice_number') or 'none'}.",
            ))
    return findings


def math_flags(invoice: dict[str, Any], po: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for label, doc, severity in (("invoice", invoice, "HIGH"), ("po", po or {}, "MEDIUM")):
        check = doc.get("math_check") or {}
        if check and check.get("consistent") is False:
            findings.append(_finding(
                "MATH_MISMATCH", severity, f"{label}.math_check",
                f"{label.upper()} lines {_f(check.get('line_sum')):,.2f} + tax {_f(check.get('tax_sum')):,.2f} "
                f"= {_f(check.get('expected_total')):,.2f}, but the document says "
                f"{_f(check.get('extracted_total')):,.2f}.",
            ))
    return findings


def gstin_presence_flags(invoice: dict[str, Any], po: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if _key(invoice.get("vendor_gstin") or invoice.get("gstin")):
        return []
    split = invoice.get("tax_split") or {}
    taxed = any(_f(split.get(k)) > TOLERANCE for k in ("cgst", "sgst", "igst", "total_tax")) or (
        _f(invoice.get("tax_amount")) > TOLERANCE
    )
    po_has_gstin = bool(_key((po or {}).get("vendor_gstin") or (po or {}).get("gstin")))
    if not (taxed or po_has_gstin):
        return []
    return [_finding(
        "MISSING_GSTIN", "HIGH", "vendor_gstin",
        "Invoice shows no vendor GSTIN" + (" though it charges GST." if taxed else " though the PO names one."),
    )]


def po_match_flags(invoice: dict[str, Any], po: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not po or not (_key(po.get("po_number")) or po.get("line_items")):
        return [_finding("UNMATCHED_PO", "HIGH", "po_ref", "No purchase order was found for this invoice.")]
    findings: list[dict[str, Any]] = []
    ref, po_number = _key(invoice.get("po_ref")), _key(po.get("po_number"))
    if not ref:
        findings.append(_finding("UNMATCHED_PO", "MEDIUM", "po_ref", "Invoice does not quote a PO number."))
    elif po_number and ref != po_number:
        findings.append(_finding(
            "UNMATCHED_PO", "HIGH", "po_ref",
            f"Invoice quotes PO {invoice.get('po_ref')}, but it was matched to PO {po.get('po_number')}.",
        ))
    inv_vendor, po_vendor = _vendor_key(invoice), _vendor_key(po)
    if inv_vendor and po_vendor and inv_vendor.split(":")[0] == po_vendor.split(":")[0] and inv_vendor != po_vendor:
        findings.append(_finding(
            "UNMATCHED_PO", "HIGH", "vendor",
            "Invoice vendor differs from the vendor on the PO.",
        ))
    return findings


def unbilled_work_flags(
    invoice: dict[str, Any],
    po: dict[str, Any] | None,
    gr: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Goods were received (GR verified) but some PO lines are not on the invoice."""
    if not po or not (gr or {}).get("verified"):
        return []
    billed = {_line_name(i.get("description")) for i in invoice.get("line_items") or []}
    missing = []
    for item in po.get("line_items") or []:
        name = _line_name(item.get("description"))
        if not name or _f(item.get("amount")) <= 0:
            continue
        if not any(name == b or (len(name) > 5 and (name in b or b in name)) for b in billed if b):
            missing.append(item)
    if not missing:
        return []
    amount = sum(_f(i.get("amount")) for i in missing)
    names = ", ".join(str(i.get("description")) for i in missing[:3]) + ("..." if len(missing) > 3 else "")
    return [_finding(
        "POTENTIAL_UNBILLED_WORK", "LOW", "line_items",
        f"{len(missing)} PO line(s) worth {amount:,.2f} were received but not billed: {names}.",
    )]


def compute_matcher_flags(
    po_data: dict[str, Any] | None,
    gr_data: dict[str, Any] | None,
    invoice_data: dict[str, Any],
    *,
    history: Iterable[dict[str, Any]] | None = None,
    possible_duplicate_on_amount_and_date: bool | None = None,
) -> list[dict[str, Any]]:
    """All matcher flags for one invoice, in a stable order."""
    invoice = invoice_data or {}
    return [
        *duplicate_flags(invoice, history, possible_on_amount_and_date=possible_duplicate_on_amount_and_date),
        *math_flags(invoice, po_data),
        *gstin_presence_flags(invoice, po_data),
        *po_match_flags(invoice, po_data),
        *unbilled_work_flags(invoice, po_data, gr_data),
    ]
