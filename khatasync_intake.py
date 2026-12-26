"""Read a KhataSync export into Overlord's review queue (System #4, step 11).

Off by default. With ``OVERLORD_KHATASYNC_INTAKE=1`` the Review Queue tab gets an
"Import KhataSync export" box. Nothing else changes, and with the setting off this module
is never called.

Which file: KhataSync has no ``intake_batch_v1.json``. What it actually exports is a JSON
array of ``ReconciliationResult`` records, written by the Office Kit Companion as
``exports/khatasync_<stamp>.json`` (``OfficeKitExporter.pushToLocalCompanion`` ->
``office-kit-companion/sync_server.py``). This module reads that array.

Each record is already reconciled on the phone (PO vs challan vs invoice), so it is not
audited again here. It becomes one audit run with:
- ``po_authorized`` = ``payableInr`` (what KhataSync says is owed) and
  ``invoice_billed`` = ``invoiceTotalInr``; ``variance`` = ``disputedInr``.
- one matcher finding per KhataSync discrepancy (HIGH for DISCREPANCY, MEDIUM for WARNING),
  plus ``MSMED_OVERDUE`` (HIGH) when an unpaid bill under the MSMED Act is past its pay-by date.
- the usual 0-100 risk score from ``risk_scorer.score_invoice``.
Records that are MATCHED, unpaid-but-not-overdue and have no discrepancy are stored as
``CLEARED`` and stay out of the queue; everything else is ``FLAGGED`` and waits for a decision.

Pure standard library apart from Overlord's own ``storage`` and ``risk_scorer``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import risk_scorer
import storage

KHATASYNC_INTAKE = os.getenv("OVERLORD_KHATASYNC_INTAKE", "0").strip() == "1"

AUDIT_MODE = "KhataSync import"
MAX_EXPORT_BYTES = 10 * 1024 * 1024
MAX_RECORDS = 5000
SEVERITIES = {"MATCHED", "WARNING", "DISCREPANCY"}
DISCREPANCY_FINDING_SEVERITY = {"DISCREPANCY": "HIGH", "WARNING": "MEDIUM", "MATCHED": "LOW"}


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_export(data: bytes | str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Return ``(records, skipped)``. Raises ValueError when the file is not a KhataSync export."""
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    if len(raw) > MAX_EXPORT_BYTES:
        raise ValueError(f"File is larger than the {MAX_EXPORT_BYTES // (1024 * 1024)} MB limit.")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Not a JSON file.") from exc
    if not isinstance(payload, list):
        raise ValueError("Expected a JSON array of KhataSync reconciliation results.")

    records: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for index, item in enumerate(payload):
        label = f"record {index + 1}"
        if index >= MAX_RECORDS:
            skipped.append({"file": label, "reason": f"{len(payload) - index} more past the {MAX_RECORDS}-record limit"})
            break
        if not isinstance(item, dict):
            skipped.append({"file": label, "reason": "not an object"})
            continue
        ref = str(item.get("referenceKey") or "").strip()
        vendor = str(item.get("vendorName") or "").strip()
        severity = str(item.get("severity") or "").strip().upper()
        total = _num(item.get("invoiceTotalInr"))
        if ref:
            label = ref
        if not ref or not vendor:
            skipped.append({"file": label, "reason": "missing referenceKey or vendorName"})
            continue
        if severity not in SEVERITIES:
            skipped.append({"file": label, "reason": f"unknown severity {severity or '(none)'}"})
            continue
        if total is None or total < 0:
            skipped.append({"file": label, "reason": "invoiceTotalInr is missing or not a number"})
            continue
        records.append(item)
    if not records and not skipped:
        raise ValueError("The export has no records.")
    return records, skipped


def findings_for(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Matcher-style findings (``code``, ``severity``, ``field``, ``detail``) for one record."""
    severity = str(record.get("severity") or "").upper()
    finding_sev = DISCREPANCY_FINDING_SEVERITY.get(severity, "MEDIUM")
    out: list[dict[str, Any]] = []
    for d in record.get("discrepancies") or []:
        if not isinstance(d, dict):
            continue
        field = str(d.get("field") or "unknown")
        detail = f"KhataSync: {field} expected {d.get('expected', '')}, invoice says {d.get('actual', '')}"
        impact = _num(d.get("impactInr"))
        if impact:
            detail += f" (impact INR {impact:,.2f})"
        out.append({"code": "KHATASYNC_DISCREPANCY", "severity": finding_sev, "field": field, "detail": detail})
    days_left = _num(record.get("daysRemainingMsmed"))
    if (
        record.get("statuteApplies", True) is not False
        and not record.get("isPaid")
        and days_left is not None
        and days_left < 0
    ):
        pay_by = str(record.get("payByIso") or "").strip()
        when = f" (pay-by {pay_by})" if pay_by else ""
        out.append({
            "code": "MSMED_OVERDUE",
            "severity": "HIGH",
            "field": "payByIso",
            "detail": f"KhataSync: unpaid {int(-days_left)} day(s) past the MSMED pay-by date{when}.",
        })
    return out


def record_to_run(record: dict[str, Any]) -> dict[str, Any]:
    """The ``storage.insert_audit_run`` record for one KhataSync result."""
    ref = str(record.get("referenceKey") or "").strip()
    total = _num(record.get("invoiceTotalInr")) or 0.0
    payable = _num(record.get("payableInr"))
    payable = total if payable is None else payable
    disputed = _num(record.get("disputedInr"))
    disputed = max(total - payable, 0.0) if disputed is None else max(disputed, 0.0)
    findings = findings_for(record)
    severity = str(record.get("severity") or "").upper()
    held = severity != "MATCHED" or bool(findings)
    risk = risk_scorer.score_invoice(
        reconciliation={"variance": round(disputed, 2), "po_authorized": payable},
        matcher_flags=findings,
    )
    violations = [
        {"rule_id": f["code"], "rule_name": f["detail"], "severity": f["severity"]} for f in findings
    ]
    if held and not violations:
        violations = [{
            "rule_id": "KHATASYNC_" + severity,
            "rule_name": f"KhataSync marked this bill {severity}.",
            "severity": DISCREPANCY_FINDING_SEVERITY.get(severity, "MEDIUM"),
        }]
    return {
        "po_id": ref,
        "invoice_id": ref,
        "vendor": str(record.get("counterpartyName") or record.get("vendorName") or "").strip(),
        "audit_mode": AUDIT_MODE,
        "po_authorized": round(payable, 2),
        "invoice_billed": round(total, 2),
        "variance": round(disputed, 2),
        "recovered": round(disputed, 2),
        "status": "FLAGGED" if held else "CLEARED",
        "violations": violations if held else [],
        "invoice_date": str(record.get("invoiceDateIso") or ""),
        "risk": risk,
    }


def import_export(
    path_or_bytes: str | Path | bytes,
    client_id: str = storage.DEFAULT_CLIENT_ID,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Store every valid record as an audit run for ``client_id``.

    Returns ``{"imported", "held", "cleared", "skipped", "run_ids"}``. Raises ValueError for a
    file that is not a KhataSync export, before anything is stored.
    """
    if isinstance(path_or_bytes, (bytes, bytearray)):
        data = bytes(path_or_bytes)
    else:
        p = Path(path_or_bytes)
        if p.stat().st_size > MAX_EXPORT_BYTES:
            raise ValueError(f"File is larger than the {MAX_EXPORT_BYTES // (1024 * 1024)} MB limit.")
        data = p.read_bytes()
    records, skipped = parse_export(data)
    storage.init_db(db_path=db_path)
    cid = storage.normalize_client_id(client_id)
    run_ids: list[int] = []
    held = 0
    for rec in records:
        run = record_to_run(rec)
        saved = storage.insert_audit_run(cid, run, db_path=db_path)
        if isinstance(saved, dict) and saved.get("id") is not None:
            run_ids.append(int(saved["id"]))
        held += run["status"] == "FLAGGED"
    return {
        "imported": len(records),
        "held": held,
        "cleared": len(records) - held,
        "skipped": skipped,
        "run_ids": run_ids,
    }
