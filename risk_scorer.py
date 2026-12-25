"""Deterministic 0-100 risk score for the review queue (System #4, step 3).

Pure standard-library code: the same inputs always give the same score, and every point
is listed in ``reasons`` so a reviewer can see why. No LLM is involved.

Inputs are what Overlord already has after an audit:
- ``reconciliation``: the dict from ``reconcile_three_way`` (``variance``, ``po_authorized``,
  ``chaos_triggered``, ``flagged_items``).
- ``policy_violations``: the list from ``policy_engine.evaluate_policies``.
- ``matcher_flags``: the list from ``matcher_flags.compute_matcher_flags``.
- ``gst_findings``: the list from ``gst_validator.validate_invoice_gst``.

Weights (a first guess, see docs/system4/MERGE_PROPOSAL.md, open question 1):

| Source | Points |
|---|---|
| Finding or policy, by severity | CRITICAL 60, HIGH 30, MEDIUM 15, LOW 5 |
| Invoice over PO | 10 + 30 x (variance / PO amount), at most 40; 25 if the PO amount is 0 |
| Goods-receipt evidence mismatch (``chaos_triggered``) | 25 |
| Flagged invoice lines | 8 each, at most 24 |

The total is capped at 100. Bands: LOW < 25 <= MEDIUM < 50 <= HIGH < 75 <= CRITICAL.
Any CRITICAL finding or CRITICAL policy forces the CRITICAL band while
``CRITICAL_FORCES_CRITICAL_BAND`` is True (the default). Only LOW is bulk-approvable.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

SEVERITY_POINTS: dict[str, int] = {"CRITICAL": 60, "HIGH": 30, "MEDIUM": 15, "LOW": 5}
BANDS: tuple[tuple[int, str], ...] = ((75, "CRITICAL"), (50, "HIGH"), (25, "MEDIUM"), (0, "LOW"))
GR_MISMATCH_POINTS = 25
FLAGGED_LINE_POINTS = 8
FLAGGED_LINE_CAP = 24
VARIANCE_BASE = 10
VARIANCE_SCALE = 30
VARIANCE_CAP = 40
VARIANCE_NO_PO_POINTS = 25

# Open question 1 in docs/system4/MERGE_PROPOSAL.md: does one CRITICAL finding or CRITICAL policy
# (for example DUPLICATE_INVOICE) force the CRITICAL band on its own? Default: yes.
CRITICAL_FORCES_CRITICAL_BAND = True


def _f(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def band_for(score: int) -> str:
    for floor, name in BANDS:
        if score >= floor:
            return name
    return "LOW"


def _reason(source: str, code: str, points: int, detail: str) -> dict[str, Any]:
    return {"source": source, "code": code, "points": points, "detail": detail}


def score_invoice(
    reconciliation: dict[str, Any] | None = None,
    policy_violations: Iterable[dict[str, Any]] | None = None,
    matcher_flags: Iterable[dict[str, Any]] | None = None,
    gst_findings: Iterable[dict[str, Any]] | None = None,
    *,
    force_critical: bool | None = None,
) -> dict[str, Any]:
    """Return ``{"score", "band", "bulk_approvable", "forced_critical", "reasons"}``."""
    if force_critical is None:
        force_critical = CRITICAL_FORCES_CRITICAL_BAND
    reasons: list[dict[str, Any]] = []
    critical_seen = False
    recon = reconciliation or {}

    variance = _f(recon.get("variance"))
    if variance > 0:
        authorized = _f(recon.get("po_authorized"))
        if authorized > 0:
            points = min(VARIANCE_CAP, round(VARIANCE_BASE + VARIANCE_SCALE * variance / authorized))
        else:
            points = VARIANCE_NO_PO_POINTS
        reasons.append(_reason("reconciliation", "OVER_PO", points, f"Invoice is {variance:,.2f} over the PO."))
    if recon.get("chaos_triggered"):
        reasons.append(_reason(
            "reconciliation", "GR_MISMATCH", GR_MISMATCH_POINTS,
            "Goods-receipt evidence does not match what was billed.",
        ))
    flagged = len(recon.get("flagged_items") or [])
    if flagged:
        reasons.append(_reason(
            "reconciliation", "FLAGGED_LINES", min(FLAGGED_LINE_CAP, FLAGGED_LINE_POINTS * flagged),
            f"{flagged} invoice line(s) flagged against the PO.",
        ))

    for v in policy_violations or []:
        severity = str(v.get("severity") or "MEDIUM").upper()
        critical_seen = critical_seen or severity == "CRITICAL"
        reasons.append(_reason(
            "policy", str(v.get("rule_id") or v.get("id") or "POLICY"), SEVERITY_POINTS.get(severity, 15),
            str(v.get("rule_name") or v.get("reason") or "Policy rule matched."),
        ))

    seen: set[tuple[str, str]] = set()
    for source, items in (("matcher", matcher_flags), ("gst", gst_findings)):
        for f in items or []:
            key = (str(f.get("code")), str(f.get("field")))
            if key in seen:
                continue
            seen.add(key)
            severity = str(f.get("severity") or "MEDIUM").upper()
            critical_seen = critical_seen or severity == "CRITICAL"
            reasons.append(_reason(source, key[0], SEVERITY_POINTS.get(severity, 15), str(f.get("detail") or "")))

    score = min(100, sum(r["points"] for r in reasons))
    band = band_for(score)
    forced = bool(force_critical and critical_seen)
    if forced and band != "CRITICAL":
        band = "CRITICAL"
        score = max(score, BANDS[0][0])
    return {
        "score": score,
        "band": band,
        "bulk_approvable": band == "LOW",
        "forced_critical": forced,
        "reasons": reasons,
    }
