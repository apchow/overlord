"""System #4 step 9a: logic behind the split-screen review screen.

Standard library only, so it can be tested without Gradio. ``app.py`` builds the screen
from these functions only when ``OVERLORD_REVIEW_SPLIT_SCREEN=1``.

- ``review_detail`` turns one held audit run into editable GST fields, the rules it
  triggered, and a severity badge.
- ``clean_edits`` checks a reviewer's corrections and returns only real changes.
- ``bulk_approvable_ids`` picks the pending runs that "Approve all LOW" may approve.
"""
from __future__ import annotations

import hashlib
import os
import re
from html import escape
from pathlib import Path
from typing import Any

import auto_rename
import gst_validator
import review_boxes

# Off by default: the Review Queue tab stays as it is on main, and no source copies are kept.
REVIEW_SPLIT_SCREEN = os.getenv("OVERLORD_REVIEW_SPLIT_SCREEN", "0").strip() == "1"

_SOURCE_EXTS = {".pdf", ".txt", ".png", ".jpg", ".jpeg", ".webp"}

EDITABLE_FIELDS: tuple[str, ...] = ("vendor_gstin", "invoice_date", "hsn_codes", "cgst", "sgst", "igst")
FIELD_LABELS: dict[str, str] = {
    "vendor_gstin": "Vendor GSTIN",
    "invoice_date": "Invoice date",
    "hsn_codes": "HSN / SAC codes",
    "cgst": "CGST",
    "sgst": "SGST",
    "igst": "IGST",
}
_TAX_FIELDS = ("cgst", "sgst", "igst")

# Only these risk bands may be approved in bulk. Everything else is approved one by one.
BULK_APPROVE_BANDS: tuple[str, ...] = ("LOW",)

_BAND_TONE = {"LOW": "low", "MEDIUM": "medium", "HIGH": "high", "CRITICAL": "critical"}


def _hsn_list(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = re.split(r"[;,\s]+", str(raw or ""))
    return [x.strip() for x in items if x and x.strip()]


def _num(raw: Any) -> float:
    try:
        return round(float(str(raw).replace(",", "").strip() or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def current_fields(run: dict[str, Any]) -> dict[str, Any]:
    """The editable GST fields of a run, as the audit recorded them."""
    return {
        "vendor_gstin": str(run.get("vendor_gstin") or "").strip().upper(),
        "invoice_date": str(run.get("invoice_date") or "").strip(),
        "hsn_codes": "; ".join(_hsn_list(run.get("hsn_codes"))),
        "cgst": _num(run.get("cgst")),
        "sgst": _num(run.get("sgst")),
        "igst": _num(run.get("igst")),
    }


def triggered_rules(run: dict[str, Any]) -> list[dict[str, Any]]:
    """Risk reasons first (they carry points), then policy violations not already listed."""
    risk = run.get("risk") if isinstance(run.get("risk"), dict) else {}
    rules: list[dict[str, Any]] = []
    seen: set[str] = set()
    for reason in risk.get("reasons") or []:
        code = str(reason.get("code") or "")
        seen.add(code.upper())
        rules.append({
            "source": str(reason.get("source") or ""),
            "code": code,
            "points": reason.get("points"),
            "detail": str(reason.get("detail") or ""),
        })
    for v in run.get("violations") or []:
        code = str(v.get("rule_id") or v.get("id") or "POLICY")
        if code.upper() in seen:
            continue
        seen.add(code.upper())
        rules.append({
            "source": "policy",
            "code": code,
            "points": None,
            "detail": str(v.get("rule_name") or v.get("description") or v.get("severity") or ""),
        })
    return rules


def severity_badge_html(band: Any, score: Any) -> str:
    label = str(band or "").strip().upper() or "UNSCORED"
    tone = _BAND_TONE.get(label, "unscored")
    score_txt = f" {int(score)}/100" if isinstance(score, (int, float)) else ""
    return f'<span class="ov-sev-badge ov-sev-{tone}">{escape(label)}{escape(score_txt)}</span>'


def review_detail(run: dict[str, Any]) -> dict[str, Any]:
    risk = run.get("risk") if isinstance(run.get("risk"), dict) else {}
    score = run.get("risk_score") if run.get("risk_score") is not None else risk.get("score")
    band = run.get("risk_band") or risk.get("band") or ""
    return {
        "run_id": run.get("id"),
        "po_id": run.get("po_id", ""),
        "invoice_id": run.get("invoice_id", ""),
        "vendor": run.get("vendor", ""),
        "invoice_billed": _num(run.get("invoice_billed")),
        "fields": current_fields(run),
        "rules": triggered_rules(run),
        "score": score,
        "band": str(band).upper(),
        "badge_html": severity_badge_html(band, score),
    }


def rules_markdown(rules: list[dict[str, Any]]) -> str:
    if not rules:
        return "No rules triggered."
    lines = []
    for r in rules:
        pts = f" (+{r['points']})" if isinstance(r.get("points"), (int, float)) else ""
        detail = f": {r['detail']}" if r.get("detail") else ""
        lines.append(f"- **{r['code']}**{pts}{detail}")
    return "\n".join(lines)


def clean_edits(
    original: dict[str, Any], submitted: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Return ``(changes, errors)``. ``changes`` holds only fields that really changed."""
    changes: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for field in EDITABLE_FIELDS:
        if field not in submitted or submitted[field] is None:
            continue
        old = original.get(field)
        raw = submitted[field]
        label = FIELD_LABELS[field]
        if field == "vendor_gstin":
            new: Any = gst_validator.normalize_gstin(raw)
            if new and not gst_validator.validate_gstin(new).get("valid"):
                errors.append(f"{label} {new} fails the GSTIN check.")
                continue
        elif field == "invoice_date":
            text = str(raw).strip()
            new = auto_rename.normalize_date(text) if text else ""
            if text and not new:
                errors.append(f"{label} {text!r} is not a date I can read.")
                continue
            if new and new == auto_rename.normalize_date(old):
                continue
        elif field == "hsn_codes":
            codes = _hsn_list(raw)
            bad = [c for c in codes if not re.fullmatch(r"\d{4,8}", c)]
            if bad:
                errors.append(f"{label} must be 4 to 8 digits each: {', '.join(bad)}.")
                continue
            new = "; ".join(codes)
        else:
            try:
                new = round(float(str(raw).replace(",", "").strip() or 0), 2)
            except (TypeError, ValueError):
                errors.append(f"{label} must be a number.")
                continue
            if new < 0:
                errors.append(f"{label} can't be negative.")
                continue
        if new != old:
            changes[field] = {"from": old, "to": new}
    return changes, errors


def bulk_approvable_ids(queue_items: list[dict[str, Any]]) -> list[int]:
    """Pending runs whose risk band allows bulk approval. Unscored runs are never included."""
    ids: list[int] = []
    for item in queue_items:
        if item.get("decision"):
            continue
        band = str(item.get("risk_band") or (item.get("risk") or {}).get("band") or "").upper()
        if band in BULK_APPROVE_BANDS:
            ids.append(int(item["id"]))
    return ids


def review_sources_root() -> Path:
    base = os.environ.get("OVERLORD_WORKSPACE_DIR") or str(Path(__file__).resolve().parent / "workspace")
    return Path(base) / "review_sources"


def keep_source_copy(
    client_id: str,
    data: bytes,
    ext: str,
    root: str | Path | None = None,
) -> tuple[str, str]:
    """Save the document a reviewer will look at, named by its SHA-256. Returns ``(path, sha256)``.

    The same bytes are stored once per client. ``client_id`` should already be normalized.
    """
    sha = hashlib.sha256(data).hexdigest()
    suffix = ext.lower() if ext.lower() in _SOURCE_EXTS else ".bin"
    safe_cid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(client_id or "default")) or "default"
    folder = (Path(root) if root else review_sources_root()) / safe_cid
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{sha[:32]}{suffix}"
    if not target.exists():
        target.write_bytes(data)
    if suffix == ".pdf" and not review_boxes.words_sidecar(target).exists():
        pages = pdf_word_positions(target)
        if pages:
            review_boxes.save_words(target, pages)
    return str(target), sha


def pdf_word_positions(path: str | Path, max_pages: int = 20) -> list[dict[str, Any]]:
    """Word positions (PDF points) per page from a text PDF, or [] when there are none to read.

    Scanned PDFs and images have no text layer, so they get no boxes; the OCR path returns
    text only, without positions.
    """
    try:
        import pymupdf  # type: ignore
    except Exception:
        return []
    pages: list[dict[str, Any]] = []
    try:
        with pymupdf.open(str(path)) as doc:
            for page in list(doc)[:max_pages]:
                words = [[round(w[0], 2), round(w[1], 2), round(w[2], 2), round(w[3], 2), w[4]]
                         for w in page.get_text("words")]
                pages.append({"width": page.rect.width, "height": page.rect.height, "words": words})
    except Exception:
        return []
    return pages if any(p["words"] for p in pages) else []
