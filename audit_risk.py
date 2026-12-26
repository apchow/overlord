"""One call that runs the System #4 checks on a finished reconciliation.

``assess_invoice`` runs ``gst_validator``, ``matcher_flags`` and ``risk_scorer`` on the dicts the
auditor node already holds and returns their results together. It is standard library only and
never raises on odd input, so the audit keeps working if a document is missing fields.

The score is information for the reviewer. It does not change whether an invoice is held: holds
still come only from the reconciliation and the policy engine, as on ``main``.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import gst_validator
import matcher_flags
import risk_scorer

# Re-running an audit on the same PO + invoice pair (as the demo scenarios do) is a re-audit, not
# a second copy of the invoice, so those earlier runs are left out of the duplicate check.
REAUDIT_COUNTS_AS_DUPLICATE = False


def _key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def history_from_ledger_rows(
    rows: Iterable[dict[str, Any]] | None,
    *,
    po_id: str = "",
    invoice_id: str = "",
    reaudit_counts_as_duplicate: bool | None = None,
) -> list[dict[str, Any]]:
    """Turn ``storage.get_client_ledger`` rows into earlier-invoice dicts for the duplicate check."""
    if reaudit_counts_as_duplicate is None:
        reaudit_counts_as_duplicate = REAUDIT_COUNTS_AS_DUPLICATE
    current = (_key(po_id), _key(invoice_id))
    history: list[dict[str, Any]] = []
    for row in rows or []:
        if str(row.get("audit_mode", "")).strip().lower() == "upi settlement":
            continue
        if not reaudit_counts_as_duplicate and (_key(row.get("po_id")), _key(row.get("invoice_id"))) == current:
            continue
        history.append({
            "vendor": row.get("vendor") or "",
            "vendor_gstin": row.get("vendor_gstin") or "",
            "invoice_number": row.get("invoice_id") or "",
            "invoice_date": row.get("invoice_date") or "",
            "billed_total": row.get("invoice_billed") or 0.0,
        })
    return history


def assess_invoice(
    po_data: dict[str, Any] | None,
    gr_data: dict[str, Any] | None,
    invoice_data: dict[str, Any] | None,
    reconciliation: dict[str, Any] | None = None,
    policy_violations: Iterable[dict[str, Any]] | None = None,
    history: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return ``{"gst_findings", "matcher_flags", "risk"}`` for one audited invoice."""
    invoice = invoice_data or {}
    try:
        gst = gst_validator.validate_invoice_gst(invoice)
    except Exception as exc:  # a malformed document must never stop the audit
        gst = [{"code": "GST_CHECK_ERROR", "severity": "LOW", "field": "", "detail": type(exc).__name__}]
    try:
        flags = matcher_flags.compute_matcher_flags(po_data, gr_data, invoice, history=list(history or []))
    except Exception as exc:
        flags = [{"code": "MATCHER_ERROR", "severity": "LOW", "field": "", "detail": type(exc).__name__}]
    risk = risk_scorer.score_invoice(reconciliation or {}, list(policy_violations or []), flags, gst)
    return {"gst_findings": gst, "matcher_flags": flags, "risk": risk}
