"""Batch Leakage Audit Engine for Project Overlord Commercial MVP (Sprint 2).

Powers the Tier-0 20-50 Invoice Leakage Audit workflow: ingests uploaded PDFs,
plain-text documents, or ZIP bundles of Purchase Orders and Vendor Invoices, pairs
them cleanly by PO reference / filename / order, executes each pair through
OVERLORD_GRAPH using client-isolated policies from storage.py, and compiles
one consolidated Executive Boardroom Brief (PDF / CSV / Markdown).
"""
from __future__ import annotations

import hashlib
import re
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import auto_rename
import review_panel
import storage
import structured_parser
from executive_brief import (
    build_batch_brief_data,
    export_batch_executive_brief,
    render_batch_brief_markdown,
)

_PO_REF_RE = re.compile(
    r"(?:PO\s*REF\s*[:#]?\s*|PURCHASE\s+ORDER\s+(?:NO\.?|NUMBER|#)\s*[:#]?\s*|\bPO\s*#\s*|\bPO[-_])([A-Za-z0-9-]+)",
    re.IGNORECASE,
)


@dataclass
class BatchDocument:
    """In-memory normalized document loaded from an uploaded file or ZIP archive."""

    filename: str
    text: str
    kind: str  # "po" | "invoice" | "unknown"
    po_key: str
    norm_stem: str
    sha256: str = ""
    source_path: str = ""  # the uploaded file; for a ZIP member, the ZIP itself
    archive_member: str = ""  # path inside the ZIP, empty for a loose file
    review_copy: str = ""  # kept copy for the split-screen review (step 9b), else ""


# System #4 step 8a: ZIP intake limits. Named so they can be changed in one place.
# A member over a limit is skipped and listed in ``batch_result["intake_skipped"]``
# instead of being extracted, so one bad file can't fill the disk or stall a batch.
ZIP_MAX_MEMBERS = 500
ZIP_MAX_MEMBER_BYTES = 25 * 1024 * 1024
ZIP_MAX_TOTAL_BYTES = 250 * 1024 * 1024
# macOS adds ``__MACOSX/`` and ``._name`` copies to ZIPs it makes; they end in .pdf but
# hold no document. True skips them (and other hidden files) with a note.
ZIP_SKIP_OS_JUNK = True


def _canonical_po_key(raw: str) -> str:
    token = re.sub(r"[^a-zA-Z0-9]+", "", (raw or "").upper())
    if token.startswith("PO"):
        token = token[2:]
    return token


def _normalized_stem(filename: str) -> str:
    stem = Path(filename).stem.lower()
    stem = re.sub(r"\b(purchase_order|purchase|order|invoice|inv|po|vendor|doc)\b", "", stem)
    return re.sub(r"[^a-z0-9]+", "", stem)


def _extract_po_key(filename: str, text: str) -> str:
    match = _PO_REF_RE.search(text or "")
    if match:
        key = _canonical_po_key(match.group(1))
        if key:
            return key
    fn_match = re.search(r"(\d{3,})", Path(filename).stem)
    return fn_match.group(1) if fn_match else ""


def _classify_text_kind(filename: str, text: str, default_kind: str = "unknown") -> str:
    upper = (text or "").upper()
    name_low = Path(filename).name.lower()
    if any(tok in upper for tok in ("INVOICE NO", "VENDOR INVOICE", "TAX INVOICE", "TOTAL DUE", "GRAND TOTAL", "AMOUNT PAYABLE")):
        if "PURCHASE ORDER NO" not in upper:
            return "invoice"
    if "PURCHASE ORDER" in upper or "MAXIMUM AUTHORIZED AMOUNT" in upper or "AUTHORIZED PO TOTAL" in upper:
        return "po"
    if any(tok in name_low for tok in ("inv", "bill", "gst")):
        return "invoice"
    if any(tok in name_low for tok in ("po_", "po-", "_po", "-po", "purchase")):
        return "po"
    return default_kind


def _coerce_file_paths(raw_files: Any) -> list[Path]:
    if not raw_files:
        return []
    items = raw_files if isinstance(raw_files, (list, tuple)) else [raw_files]
    paths: list[Path] = []
    for item in items:
        raw_path = getattr(item, "name", item)
        if not raw_path:
            continue
        p = Path(str(raw_path))
        if p.is_file():
            paths.append(p)
    return paths


_SUPPORTED_DOC_EXTS = {".pdf", ".txt", ".png", ".jpg", ".jpeg", ".webp"}


def _is_os_junk(rel: Path) -> bool:
    return "__MACOSX" in rel.parts or rel.name.startswith(".") or rel.name.lower() == "thumbs.db"


def _make_doc(
    name: str,
    data_path: Path,
    default_kind: str,
    extractor: Any,
    *,
    sha256: str,
    source_path: str,
    archive_member: str = "",
    review_client_id: str | None = None,
) -> BatchDocument:
    text = extractor(str(data_path))
    kind = (
        default_kind
        if default_kind in {"po", "invoice"}
        else _classify_text_kind(name, text, default_kind="unknown")
    )
    review_copy = ""
    if review_client_id and kind != "po":
        try:
            review_copy, _ = review_panel.keep_source_copy(
                review_client_id, data_path.read_bytes(), Path(name).suffix
            )
        except OSError:
            review_copy = ""
    return BatchDocument(
        filename=name,
        text=text,
        kind=kind,
        po_key=_extract_po_key(name, text),
        norm_stem=_normalized_stem(name),
        sha256=sha256,
        source_path=source_path,
        archive_member=archive_member,
        review_copy=review_copy,
    )


def _read_member_capped(zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int) -> bytes | None:
    """Read a ZIP member, giving up past ``cap`` bytes even if its header lied about the size."""
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                return None
            chunks.append(chunk)
    return b"".join(chunks)


def _expand_uploads_to_docs(
    raw_files: Any,
    default_kind: str,
    extractor: Any,
    temp_root: Path,
    skipped: list[dict[str, str]] | None = None,
    review_client_id: str | None = None,
) -> list[BatchDocument]:
    """Load uploaded files and ZIP bundles into documents.

    ``skipped``, when given, collects ``{"file", "reason"}`` for every file left out,
    so the caller can show the reviewer what was not audited.
    """
    notes: list[dict[str, str]] = skipped if skipped is not None else []
    docs: list[BatchDocument] = []
    for path in _coerce_file_paths(raw_files):
        ext = path.suffix.lower()
        if ext == ".zip":
            try:
                zf = zipfile.ZipFile(path, "r")
            except zipfile.BadZipFile:
                notes.append({"file": path.name, "reason": "not a readable ZIP file"})
                continue
            with zf:
                members = sorted(
                    (i for i in zf.infolist() if not i.is_dir()), key=lambda i: i.filename.lower()
                )
                total_bytes = 0
                for count, info in enumerate(members):
                    label = f"{path.name}/{info.filename}"
                    if count >= ZIP_MAX_MEMBERS:
                        notes.append({
                            "file": path.name,
                            "reason": f"{len(members) - count} more file(s) past the {ZIP_MAX_MEMBERS}-file limit",
                        })
                        break
                    rel = Path(info.filename)
                    if rel.is_absolute() or ".." in rel.parts:
                        notes.append({"file": label, "reason": "unsafe path inside the ZIP"})
                        continue
                    if ZIP_SKIP_OS_JUNK and _is_os_junk(rel):
                        continue
                    if rel.suffix.lower() == ".zip":
                        notes.append({"file": label, "reason": "ZIP inside a ZIP is not opened"})
                        continue
                    if rel.suffix.lower() not in _SUPPORTED_DOC_EXTS:
                        notes.append({"file": label, "reason": f"unsupported type {rel.suffix or '(none)'}"})
                        continue
                    if info.file_size > ZIP_MAX_MEMBER_BYTES:
                        notes.append({"file": label, "reason": "larger than the per-file limit"})
                        continue
                    if total_bytes + info.file_size > ZIP_MAX_TOTAL_BYTES:
                        notes.append({"file": label, "reason": "ZIP's total size limit reached"})
                        continue
                    data = _read_member_capped(zf, info, ZIP_MAX_MEMBER_BYTES)
                    if data is None:
                        notes.append({"file": label, "reason": "larger than the per-file limit"})
                        continue
                    total_bytes += len(data)
                    target = temp_root / f"{len(docs)}_{rel.name}"
                    target.write_bytes(data)
                    docs.append(
                        _make_doc(
                            rel.name,
                            target,
                            default_kind,
                            extractor,
                            sha256=hashlib.sha256(data).hexdigest(),
                            source_path=str(path),
                            archive_member=info.filename,
                            review_client_id=review_client_id,
                        )
                    )
        elif ext in _SUPPORTED_DOC_EXTS:
            docs.append(
                _make_doc(
                    path.name,
                    path,
                    default_kind,
                    extractor,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    source_path=str(path),
                    review_client_id=review_client_id,
                )
            )
        else:
            notes.append({"file": path.name, "reason": f"unsupported type {ext or '(none)'}"})
    return docs


def render_intake_skipped_md(batch_result: dict[str, Any] | None) -> str:
    """Markdown list of files left out of a batch, or "" when nothing was skipped."""
    notes = (batch_result or {}).get("intake_skipped") or []
    if not notes:
        return ""
    lines = [f"**Not audited ({len(notes)} file(s)):**"]
    lines += [f"- `{n.get('file', '')}`: {n.get('reason', '')}" for n in notes]
    return "\n".join(lines)


def pair_po_and_invoice_docs(
    po_docs: list[BatchDocument],
    inv_docs: list[BatchDocument],
) -> list[tuple[BatchDocument | None, BatchDocument | None]]:
    """Pair POs and Invoices by PO reference first, then normalized filename stem, then order."""
    remaining_pos = sorted(po_docs, key=lambda d: d.filename.lower())
    remaining_invs = sorted(inv_docs, key=lambda d: d.filename.lower())
    paired: list[tuple[BatchDocument | None, BatchDocument | None]] = []

    used_po: set[int] = set()
    used_inv: set[int] = set()

    # Pass 1: exact extracted PO reference match
    for pi, po in enumerate(remaining_pos):
        if not po.po_key:
            continue
        for ii, inv in enumerate(remaining_invs):
            if ii in used_inv or not inv.po_key:
                continue
            if po.po_key == inv.po_key:
                paired.append((po, inv))
                used_po.add(pi)
                used_inv.add(ii)
                break

    # Pass 2: normalized filename stem match
    for pi, po in enumerate(remaining_pos):
        if pi in used_po or not po.norm_stem:
            continue
        for ii, inv in enumerate(remaining_invs):
            if ii in used_inv or not inv.norm_stem:
                continue
            if po.norm_stem == inv.norm_stem:
                paired.append((po, inv))
                used_po.add(pi)
                used_inv.add(ii)
                break

    # Pass 3: deterministic filename order fallback
    leftover_pos = [po for pi, po in enumerate(remaining_pos) if pi not in used_po]
    leftover_invs = [inv for ii, inv in enumerate(remaining_invs) if ii not in used_inv]
    max_left = max(len(leftover_pos), len(leftover_invs))
    for idx in range(max_left):
        po_item = leftover_pos[idx] if idx < len(leftover_pos) else None
        inv_item = leftover_invs[idx] if idx < len(leftover_invs) else None
        paired.append((po_item, inv_item))

    return paired


def _invoice_source_fields(
    client_id: str,
    inv_doc: BatchDocument | None,
    vendor: str,
    invoice_id: str,
    invoice_date: str,
) -> dict[str, str]:
    """Where the invoice came from, plus the name auto-rename would give it (step 8b)."""
    if inv_doc is None:
        return {}
    return {
        "source_invoice_file": inv_doc.filename,
        "source_invoice_path": inv_doc.source_path,
        "source_invoice_member": inv_doc.archive_member,
        "source_invoice_sha256": inv_doc.sha256,
        "suggested_filename": auto_rename.suggest_filename(
            client_id, vendor, invoice_id, invoice_date, inv_doc.filename
        ),
    }


def _top_violation_summary(
    violations: list[dict[str, Any]],
    discrepancy: dict[str, Any],
    chaos_hit: bool,
    currency: str = "USD",
) -> str:
    if violations:
        v = violations[0]
        rid = str(v.get("rule_id") or v.get("id") or "POL")
        rname = str(v.get("rule_name") or v.get("name") or v.get("reason") or "Policy violation")
        extra = f" (+{len(violations) - 1} more)" if len(violations) > 1 else ""
        return f"{rid}: {rname}{extra}"
    if chaos_hit:
        return "Vision Alert / Delivery Shortage"
    if discrepancy.get("detected"):
        label = str(discrepancy.get("primary_extra_label") or "Overcharge")
        var = float(discrepancy.get("variance", 0.0) or 0.0)
        sym = structured_parser.currency_symbol(currency)
        return f"{label} (+{sym}{var:,.2f})" if var > 0 else label
    return "Cleared"


def _run_unmatched_pair(
    po_doc: BatchDocument | None,
    inv_doc: BatchDocument | None,
    client_id: str,
    audit_mode: str,
    db_path: str | Path | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    import app

    po_parsed = app.parse_po_document(po_doc.text) if po_doc else {}
    inv_parsed = app.parse_invoice_document(inv_doc.text) if inv_doc else {}
    po_id = str(po_parsed.get("po_number") or (po_doc.filename if po_doc else "MISSING PO"))
    inv_id = str(inv_parsed.get("invoice_number") or (inv_doc.filename if inv_doc else "MISSING INVOICE"))
    vendor = str(po_parsed.get("vendor") or "Unknown Vendor")
    po_amt = float(po_parsed.get("authorized_amount", 0.0) or 0.0)
    inv_amt = float(inv_parsed.get("billed_total", 0.0) or 0.0)
    missing_side = "Missing matching Invoice" if inv_doc is None else "Missing matching Purchase Order"
    blocked_amt = round(inv_amt if inv_doc is not None else po_amt, 2)

    storage.insert_audit_run(
        client_id,
        {
            "po_id": po_id,
            "invoice_id": inv_id,
            "vendor": vendor,
            "audit_mode": audit_mode,
            "po_authorized": po_amt,
            "invoice_billed": inv_amt,
            "variance": round(max(inv_amt - po_amt, 0.0), 2),
            "recovered": blocked_amt,
            "status": "FLAGGED",
            "violations": [{"rule_id": "UNMATCHED-DOC", "rule_name": missing_side, "severity": "HIGH"}],
            "source_file": inv_doc.review_copy if inv_doc else "",
            "source_sha256": inv_doc.sha256 if inv_doc and inv_doc.review_copy else "",
        },
        db_path=db_path,
    )

    row = {
        "po_id": po_id,
        "invoice_id": inv_id,
        "vendor": vendor,
        "audit_mode": audit_mode,
        "po_authorized": po_amt,
        "invoice_billed": inv_amt,
        "variance": round(max(inv_amt - po_amt, 0.0), 2),
        "recovered": blocked_amt,
        "status": "FLAGGED",
        "top_violation": missing_side,
        "line_item_count": len(po_parsed.get("line_items") or []) + len(inv_parsed.get("line_items") or []),
    }
    row.update(
        _invoice_source_fields(
            client_id,
            inv_doc,
            str(inv_parsed.get("vendor") or vendor),
            inv_id,
            str(inv_parsed.get("invoice_date") or ""),
        )
    )
    ctx = {
        "executed": True,
        "po_id": po_id,
        "inv_id": inv_id,
        "vendor": vendor,
        "audit_mode": audit_mode,
        "po_amount": po_amt,
        "inv_total": inv_amt,
        "variance": row["variance"],
        "recovered": blocked_amt,
        "po_data": po_parsed,
        "invoice_data": inv_parsed,
        "gr_data": {"vision_summary": missing_side},
        "discrepancy": {
            "detected": True,
            "po_authorized": po_amt,
            "invoice_billed": inv_amt,
            "variance": row["variance"],
            "recovered": blocked_amt,
            "flagged_items": [{"description": inv_id, "amount": blocked_amt, "reason": missing_side, "severity": "HIGH"}],
        },
        "po_text": po_doc.text if po_doc else "",
        "invoice_text": inv_doc.text if inv_doc else "",
        "policy_violations": [],
        "telemetry_logs": [f"[BATCH AUDITOR] {missing_side} for {po_id} / {inv_id}; payment held."],
    }
    return row, ctx


def run_batch_audit(
    po_files: Any,
    inv_files: Any = None,
    client_id: str = storage.DEFAULT_CLIENT_ID,
    audit_mode: str = "3-Way Match",
    apply_tax: bool = False,
    chaos_mode: bool = False,
    llm_backend: str = "Offline Deterministic",
    policies: dict[str, Any] | list[dict[str, Any]] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run batch 3-Way reconciliation across multiple PO/Invoice PDFs, TXTs, or ZIP bundles."""
    import app

    storage.init_db(db_path=db_path)
    cid = storage.normalize_client_id(client_id)
    client_profile = storage.get_client(cid, db_path=db_path) or storage.upsert_client(
        cid,
        cid if cid != storage.DEFAULT_CLIENT_ID else storage.DEFAULT_CLIENT_NAME,
        "USD",
        db_path=db_path,
    )
    active_policies = (
        policies
        if policies is not None
        else storage.get_client_policies(cid, db_path=db_path)
    )
    rules_list = (
        active_policies.get("rules", [])
        if isinstance(active_policies, dict)
        else list(active_policies)
    )

    with tempfile.TemporaryDirectory(prefix="overlord_batch_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        po_has_separate_invs = bool(_coerce_file_paths(inv_files))
        intake_skipped: list[dict[str, str]] = []
        review_cid = cid if review_panel.REVIEW_SPLIT_SCREEN else None
        po_raw_docs = _expand_uploads_to_docs(
            po_files,
            default_kind="po" if po_has_separate_invs else "unknown",
            extractor=app.extract_uploaded_document_text,
            temp_root=tmp_path,
            skipped=intake_skipped,
            review_client_id=review_cid,
        )
        inv_raw_docs = _expand_uploads_to_docs(
            inv_files,
            default_kind="invoice",
            extractor=app.extract_uploaded_document_text,
            temp_root=tmp_path,
            skipped=intake_skipped,
            review_client_id=review_cid,
        )

    if not inv_raw_docs:
        po_docs = [d for d in po_raw_docs if d.kind == "po"]
        inv_docs = [d for d in po_raw_docs if d.kind == "invoice"]
        unknown_docs = [d for d in po_raw_docs if d.kind == "unknown"]
        if not po_docs and not inv_docs and unknown_docs:
            mid = len(unknown_docs) // 2
            po_docs = unknown_docs[:mid]
            inv_docs = unknown_docs[mid:]
        elif unknown_docs:
            inv_docs.extend(unknown_docs)
    else:
        po_docs = po_raw_docs
        inv_docs = inv_raw_docs

    pairs = pair_po_and_invoice_docs(po_docs, inv_docs)
    if not pairs:
        raise ValueError("Upload at least one PO and one Vendor Invoice (.pdf, .txt, or .zip bundle).")

    summary_rows: list[dict[str, Any]] = []
    pair_contexts: list[dict[str, Any]] = []
    table_rows: list[list[Any]] = []
    curr = str(client_profile.get("currency") or "USD").strip().upper() or "USD"
    total_line_items = 0

    prev_backend = app._RUNTIME_STATE.get("llm_backend", "Auto (Gemini → Local Ollama)")
    app._RUNTIME_STATE["llm_backend"] = llm_backend or "Offline Deterministic"
    try:
        for po_doc, inv_doc in pairs:
            if po_doc is None or inv_doc is None:
                row, ctx = _run_unmatched_pair(po_doc, inv_doc, cid, audit_mode, db_path)
                summary_rows.append(row)
                pair_contexts.append(ctx)
                total_line_items += int(row["line_item_count"])
            else:
                init_state: dict[str, Any] = {
                    "po_text": po_doc.text,
                    "gr_image_path": app.DEFAULT_GR_IMAGE_PATH,
                    "invoice_text": inv_doc.text,
                    "discrepancy": {},
                    "dispute_email": "",
                    "audit_mode": audit_mode or "3-Way Match",
                    "apply_tax": bool(apply_tax),
                    "chaos_mode": bool(chaos_mode),
                    "scenario_name": f"Batch: {po_doc.filename} + {inv_doc.filename}",
                    "po_data": {},
                    "gr_data": {},
                    "invoice_data": {},
                    "status": "running",
                    "custom_rule": "",
                    "hot_swap_violation": {"violated": False, "rule": ""},
                    "policies": active_policies,
                    "policy_violations": [],
                    "audit_id": None,
                    "client_id": cid,
                    "currency": curr,
                    "db_path": str(db_path) if db_path is not None else "",
                    "persist_to_global_ledger": db_path is None,
                    "source_invoice_file": inv_doc.review_copy,
                    "source_invoice_sha256": inv_doc.sha256 if inv_doc.review_copy else "",
                    "step_logs": [],
                    "logs": [],
                }
                final_state = app.OVERLORD_GRAPH.invoke(init_state)
                po_data = final_state.get("po_data") or {}
                inv_data = final_state.get("invoice_data") or {}
                gr_data = final_state.get("gr_data") or {}
                disc = final_state.get("discrepancy") or {}
                p_violations = final_state.get("policy_violations") or disc.get("policy_violations") or []
                po_id = str(po_data.get("po_number") or po_doc.filename)
                inv_id = str(inv_data.get("invoice_number") or inv_doc.filename)
                vendor = str(inv_data.get("vendor") or po_data.get("vendor") or "Vendor Billing")
                vendor_gstin = str(inv_data.get("vendor_gstin") or po_data.get("vendor_gstin") or "")
                hsn_codes = list(
                    dict.fromkeys(
                        list(inv_data.get("hsn_codes") or []) + list(po_data.get("hsn_codes") or [])
                    )
                )
                tax_split = inv_data.get("tax_split") or {}
                po_amt = float(disc.get("po_authorized", po_data.get("authorized_amount", 0.0)) or 0.0)
                inv_amt = float(disc.get("invoice_billed", inv_data.get("billed_total", 0.0)) or 0.0)
                variance = float(disc.get("variance", round(max(inv_amt - po_amt, 0.0), 2)) or 0.0)
                recovered = float(disc.get("recovered", 0.0) or 0.0)
                status = "FLAGGED" if disc.get("detected") else "CLEARED"
                top_viol = _top_violation_summary(
                    p_violations, disc, bool(gr_data.get("chaos_triggered")), currency=curr
                )
                pair_items = len(po_data.get("line_items") or []) + len(inv_data.get("line_items") or [])
                total_line_items += pair_items

                row = {
                    "po_id": po_id,
                    "invoice_id": inv_id,
                    "vendor": vendor,
                    "vendor_gstin": vendor_gstin,
                    "hsn_codes": hsn_codes,
                    "invoice_date": str(inv_data.get("invoice_date") or po_data.get("issue_date") or ""),
                    "subtotal": round(float(inv_data.get("subtotal", inv_amt) or 0.0), 2),
                    "cgst": round(float(tax_split.get("cgst", 0.0) or 0.0), 2),
                    "sgst": round(float(tax_split.get("sgst", 0.0) or 0.0), 2),
                    "igst": round(float(tax_split.get("igst", 0.0) or 0.0), 2),
                    "tax_amount": round(float(inv_data.get("tax_amount", tax_split.get("total_tax", 0.0)) or 0.0), 2),
                    "audit_mode": audit_mode,
                    "po_authorized": round(po_amt, 2),
                    "invoice_billed": round(inv_amt, 2),
                    "variance": round(variance, 2),
                    "recovered": round(recovered, 2),
                    "status": status,
                    "top_violation": top_viol,
                    "line_item_count": pair_items,
                    "violations": p_violations,
                    "risk": disc.get("risk") if isinstance(disc.get("risk"), dict) else {},
                }
                row.update(_invoice_source_fields(cid, inv_doc, vendor, inv_id, row["invoice_date"]))
                summary_rows.append(row)
                pair_contexts.append({
                    "executed": True,
                    "audit_id": final_state.get("audit_id"),
                    "po_id": po_id,
                    "inv_id": inv_id,
                    "vendor": vendor,
                    "vendor_name": vendor,
                    "audit_mode": audit_mode,
                    "scenario_name": init_state["scenario_name"],
                    "status": final_state.get("status", "cleared"),
                    "po_amount": po_amt,
                    "inv_total": inv_amt,
                    "variance": variance,
                    "recovered": recovered,
                    "po_data": po_data,
                    "invoice_data": inv_data,
                    "gr_data": gr_data,
                    "discrepancy": disc,
                    "flagged_items": disc.get("flagged_items", []),
                    "annotated_inv_items": disc.get("annotated_inv_items", []),
                    "chaos_triggered": bool(gr_data.get("chaos_triggered")),
                    "vision_bbox_drawn": bool(gr_data.get("xai_bbox_drawn", False)),
                    "vision_summary": gr_data.get("vision_summary", ""),
                    "vision_confidence": gr_data.get("confidence", "99.4%"),
                    "rag_clause": (po_data.get("retrieved_sections") or ["Section 1.2"])[0],
                    "rag_context": po_data.get("retrieved_context", ""),
                    "po_text": po_doc.text,
                    "invoice_text": inv_doc.text,
                    "policy_violations": p_violations,
                    "policy_rule_count": len(rules_list),
                    "hot_swap_violation": final_state.get("hot_swap_violation") or {},
                    "telemetry_logs": list(final_state.get("logs") or []),
                })

            prefix = app._currency_sym(curr)
            table_rows.append([
                row["po_id"],
                row["invoice_id"],
                row["vendor"],
                f"{prefix}{row['po_authorized']:,.2f}",
                f"{prefix}{row['invoice_billed']:,.2f}",
                f"{prefix}{row['variance']:,.2f}",
                f"{prefix}{row['recovered']:,.2f}",
                row["status"],
                row["top_violation"],
            ])
    finally:
        app._RUNTIME_STATE["llm_backend"] = prev_backend

    total_pairs = len(summary_rows)
    flagged_count = sum(1 for r in summary_rows if r["status"] == "FLAGGED")
    cleared_count = total_pairs - flagged_count
    total_po = round(sum(r["po_authorized"] for r in summary_rows), 2)
    total_billed = round(sum(r["invoice_billed"] for r in summary_rows), 2)
    total_variance = round(sum(r["variance"] for r in summary_rows), 2)
    total_blocked = round(sum(r["recovered"] for r in summary_rows), 2)
    annualized_savings = round(total_blocked * 12.0, 2)

    batch_result: dict[str, Any] = {
        "executed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "client_id": cid,
        "client_name": str(client_profile.get("name") or cid),
        "currency": curr,
        "audit_mode": audit_mode,
        "summary_rows": summary_rows,
        "table_rows": table_rows,
        "intake_skipped": intake_skipped,
        "pair_contexts": pair_contexts,
        "kpis": {
            "total_pairs_audited": total_pairs,
            "flagged_count": flagged_count,
            "cleared_count": cleared_count,
            "total_po_authorized": total_po,
            "total_invoice_billed": total_billed,
            "total_variance": total_variance,
            "total_leakage_blocked": total_blocked,
            "estimated_annualized_savings": annualized_savings,
            "total_line_items_processed": total_line_items,
        },
    }
    compiled_brief = build_batch_brief_data(
        batch_result,
        client_name=batch_result["client_name"],
        currency=curr,
    )
    batch_result["top_3_exceptions"] = compiled_brief["top_3_exceptions"]
    batch_result["brief_preview_md"] = render_batch_brief_markdown(compiled_brief)
    return batch_result


def export_batch_report(
    batch_result: dict[str, Any],
    export_format: str = "PDF",
    export_dir: str | Path = "workspace/exports",
) -> tuple[str, str]:
    """Convenience wrapper around executive_brief.export_batch_executive_brief."""
    return export_batch_executive_brief(
        batch_result,
        export_format=export_format,
        export_dir=export_dir,
    )
