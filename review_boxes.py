"""System #4 step 10: red boxes on the source invoice for the split-screen review.

Pure standard library apart from the optional Pillow drawing helper. It works on word
positions in PDF points, as PyMuPDF's ``page.get_text("words")`` gives them, and on the
audit run that the review screen already loads (``storage.get_audit_run``).

``highlight_terms(run)`` decides what to box from the rules the run triggered;
``find_boxes(pages, terms)`` finds those terms among the words; ``draw_boxes`` draws them.
Nothing here changes the run, and nothing runs unless the split-screen review is on.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

BOX_COLOR = (220, 38, 38)  # red
BOX_WIDTH = 3
MAX_TERM_WORDS = 6

_AMOUNT_RE = re.compile(r"\d[\d,]*\.\d{2}")
_GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
_CURRENCY = ("₹", "$", "€", "£", "RS.", "RS", "INR", "USD")


def _amount(text: Any) -> str:
    return f"{float(text):,.2f}"


def highlight_terms(run: dict[str, Any]) -> list[dict[str, str]]:
    """What to box for each triggered rule, as ``{"term", "kind", "code"}`` (kind: amount or text)."""
    risk = run.get("risk") if isinstance(run.get("risk"), dict) else {}
    reasons = list(risk.get("reasons") or [])
    codes = {str(r.get("code") or "").upper() for r in reasons}
    terms: list[dict[str, str]] = []

    def add(term: Any, kind: str, code: str) -> None:
        text = str(term or "").strip()
        if text and not any(t["term"] == text and t["kind"] == kind for t in terms):
            terms.append({"term": text, "kind": kind, "code": code})

    for reason in reasons:
        code = str(reason.get("code") or "").upper()
        detail = str(reason.get("detail") or "")
        if code in {"DUPLICATE_INVOICE", "POSSIBLE_DUPLICATE_INVOICE"}:
            add(run.get("invoice_id"), "text", code)
        elif code == "MATH_MISMATCH":
            says = re.search(r"document says\s+(" + _AMOUNT_RE.pattern + ")", detail)
            if says:
                add(says.group(1).replace(",", ""), "amount", code)
        elif code == "GSTIN_INVALID":
            add(run.get("vendor_gstin"), "text", code)
            for g in _GSTIN_RE.findall(detail.upper()):
                add(g, "text", code)
        elif code in {"GST_SUPPLY_TYPE_MISMATCH", "GST_SPLIT_UNEQUAL"}:
            for amt in _AMOUNT_RE.findall(detail):
                add(amt.replace(",", ""), "amount", code)
        elif code == "GST_RATE_UNKNOWN":
            rate = re.search(r"rate\s+([\d.]+)%", detail)
            if rate:
                add(rate.group(1) + "%", "text", code)
    held = str(run.get("status") or "").upper() == "FLAGGED" or run.get("violations")
    if held and (not terms or "UNMATCHED_PO" in codes) and float(run.get("invoice_billed") or 0) > 0:
        # A policy or match hold names no single figure; box the billed total that is on hold.
        add(f"{float(run['invoice_billed']):.2f}", "amount", "HELD_TOTAL")
    return terms


def _norm_text(word: str) -> str:
    return re.sub(r"[^0-9A-Z%]", "", str(word).upper())


def _norm_amount(word: str) -> str | None:
    w = str(word).upper().strip(" .,:;|()[]")
    for sym in _CURRENCY:
        if w.startswith(sym):
            w = w[len(sym):]
    w = w.replace(",", "")
    if not re.fullmatch(r"\d+(\.\d+)?", w):
        return None
    return _amount(w)


def _union(rects: list[list[float]]) -> list[float]:
    return [min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)]


def find_boxes(pages: list[dict[str, Any]], terms: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Boxes ``{"page", "rect", "term", "code"}`` in PDF points for every place a term appears."""
    boxes: list[dict[str, Any]] = []
    for page_no, page in enumerate(pages):
        words = [w for w in page.get("words") or [] if len(w) >= 5]
        for t in terms:
            if t["kind"] == "amount":
                want = _amount(t["term"])
                for w in words:
                    if _norm_amount(w[4]) == want:
                        boxes.append({"page": page_no, "rect": list(map(float, w[:4])), "term": t["term"], "code": t["code"]})
                continue
            want = _norm_text(t["term"])
            if not want:
                continue
            for i in range(len(words)):
                joined = ""
                for j in range(i, min(i + MAX_TERM_WORDS, len(words))):
                    joined += _norm_text(words[j][4])
                    if joined == want:
                        boxes.append({
                            "page": page_no, "rect": _union([list(map(float, w[:4])) for w in words[i:j + 1]]),
                            "term": t["term"], "code": t["code"],
                        })
                        break
                    if not want.startswith(joined):
                        break
    return boxes


def words_sidecar(source_file: str | Path) -> Path:
    p = Path(source_file)
    return p.with_name(p.stem + ".words.json")


def load_words(source_file: str | Path) -> list[dict[str, Any]]:
    """Pages kept beside the source copy, or [] when none were kept."""
    path = words_sidecar(source_file)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(data.get("pages") or []) if isinstance(data, dict) else []


def save_words(source_file: str | Path, pages: list[dict[str, Any]]) -> Path:
    path = words_sidecar(source_file)
    path.write_text(json.dumps({"pages": pages}, ensure_ascii=False), encoding="utf-8")
    return path


def draw_boxes(png_path: str | Path, boxes: list[dict[str, Any]], scale: float, page: int = 0) -> Path:
    """Draw this page's boxes (PDF points times ``scale``) on a copy of the PNG; returns the copy."""
    from PIL import Image, ImageDraw

    src = Path(png_path)
    out = src.with_name(src.stem + ".boxes.png")
    with Image.open(src) as img:
        canvas = img.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    pad = 2
    for box in boxes:
        if box.get("page") != page:
            continue
        x0, y0, x1, y1 = (v * scale for v in box["rect"])
        draw.rectangle([x0 - pad, y0 - pad, x1 + pad, y1 + pad], outline=BOX_COLOR, width=BOX_WIDTH)
    canvas.save(out)
    return out


def mark_text_html(text: str, terms: list[dict[str, str]]) -> str:
    """Escaped text with each term wrapped in a red-outlined mark, for a text source."""
    from html import escape

    spans: list[tuple[int, int]] = []
    for t in terms:
        if t["kind"] == "amount":
            want = _amount(t["term"])
            for m in re.finditer(r"[₹$€£]?\d[\d,]*(?:\.\d+)?", text):
                if _norm_amount(m.group(0)) == want:
                    spans.append(m.span())
        else:
            for m in re.finditer(re.escape(t["term"]), text, flags=re.IGNORECASE):
                spans.append(m.span())
    spans.sort()
    merged: list[tuple[int, int]] = []
    for s, e in spans:
        if merged and s < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(e, merged[-1][1]))
        else:
            merged.append((s, e))
    out, pos = [], 0
    for s, e in merged:
        out.append(escape(text[pos:s]))
        out.append(f'<mark class="ov-review-hit">{escape(text[s:e])}</mark>')
        pos = e
    out.append(escape(text[pos:]))
    return "".join(out)
