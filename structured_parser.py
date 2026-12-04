"""Messy PDF, Scanned Bill & Indian GST Structured Parser (Sprint 3).

Upgrades Purchase Order and Vendor Invoice extraction from regex-only to
Gemini Structured JSON (via ``google.genai.types.GenerateContentConfig`` with
``response_mime_type="application/json"`` and ``response_json_schema``),
with multimodal support for scanned PDFs/images and a rich deterministic
regex + GST math safety net as offline fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

# Valid 15-character Indian GSTIN format: 2 state digits + 10 PAN + 1 entity + Z + checksum
GSTIN_RE = re.compile(r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z])\b")
HSN_LABELED_RE = re.compile(r"\b(?:HSN|SAC)(?:\s*/\s*(?:HSN|SAC))?\s*[:#\-]?\s*(\d{4,8})\b", re.IGNORECASE)

_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_MONEY_TOKEN = r"(?:USD|INR|EUR|GBP|Rs\.?|₹|\$|€|£)\s*([0-9,]+(?:\.[0-9]{1,2})?)"

_LINE_DOT_RE = re.compile(
    rf"^\s*(?:\d{{1,3}}[\.\)]\s*)?(.+?)(?:\s*\.{{2,}}|\s+\.)\s*(?:{_MONEY_TOKEN}|([0-9][0-9,]*\.[0-9]{{1,2}}))\s*$",
    re.IGNORECASE,
)
_LINE_COLON_RE = re.compile(
    rf"^\s*(?:\d{{1,3}}[\.\)]\s*)?(?!TOTAL|SUBTOTAL|GRAND|MAXIMUM|AUTHORIZED|NET\s+PAYABLE|AMOUNT\s+PAYABLE|TAXABLE|CGST|SGST|IGST|UTGST|GSTIN|INVOICE|PO\s|BUYER|VENDOR|SUPPLIER|SKU|DATE|TERMS)(.+?)\s*[:\-=]\s*{_MONEY_TOKEN}\s*$",
    re.IGNORECASE,
)

# "12 pcs steel bracket SB-20 @ $18.50 = $222.00" (bullet / dash prefixed rows allowed)
_QTY_AT_RATE_RE = re.compile(
    rf"^\s*(?:[-*•]\s*|\d{{1,3}}[\.\)]\s+)?(\d+(?:\.\d+)?)\s*(?:pcs|nos|units?|hrs?|ea|x)?\s+(.+?)\s*@\s*(?:{_MONEY_TOKEN}|([0-9,]+(?:\.[0-9]{{1,2}})?))\s*(?:=|->|:)\s*(?:{_MONEY_TOKEN}|([0-9,]+(?:\.[0-9]{{1,2}})?))\s*$",
    re.IGNORECASE,
)

# Single-space-collapsed table row: "<desc> <qty> <rate> <amount>"; only accepted when qty*rate ~= amount.
_QTY_RATE_AMT_RE = re.compile(
    r"^\s*(?:\d{1,3}(?:[\.\)]|\s)\s*)?([A-Za-z][^|]*?)\s+(\d+(?:\.\d+)?)\s+"
    r"(?:(?:Rs\.?|INR|USD|₹|\$|€|£)\s*)?([0-9][0-9,]*\.[0-9]{1,2})\s+"
    r"(?:(?:Rs\.?|INR|USD|₹|\$|€|£)\s*)?([0-9][0-9,]*\.[0-9]{1,2})\s*$",
    re.IGNORECASE,
)

# Multi-column table row: "<desc>  [HSN]  <qty>  <rate>  [tax%]  <amount>"
_MULTI_COL_SPACE_RE = re.compile(
    r"^\s*(?:\d{1,3}(?:[\.\)]\s*|\s{2,}|\t+))?"
    r"([A-Za-z][A-Za-z0-9\s,&/\-()+]{2,}?)"
    r"(?:\s{2,}|\t+)"
    r"(?:(?:HSN|SAC)?\s*[:#]?\s*(\d{4,8})(?:\s{2,}|\t+))?"
    r"(\d+(?:\.\d+)?)\s*(?:pcs|nos|units|hrs|ea)?(?:\s{2,}|\t+)"
    r"(?:(?:Rs\.?|INR|USD|₹|\$|€|£)\s*)?([0-9,]+\.[0-9]{1,2}|[0-9,]+)"
    r"(?:(?:\s{2,}|\t+)\d{1,2}(?:\.\d+)?%)?"
    r"(?:\s{2,}|\t+)"
    r"(?:(?:Rs\.?|INR|USD|₹|\$|€|£)\s*)?([0-9,]+\.[0-9]{1,2}|[0-9,]+)\s*$",
    re.IGNORECASE,
)

_SKIP_ROW_PREFIXES = (
    "AMOUNT DUE",
    "BALANCE DUE",
    "TOTAL",
    "SUBTOTAL",
    "SUB-TOTAL",
    "GRAND TOTAL",
    "MAXIMUM AUTHORIZED",
    "AUTHORIZED AMOUNT",
    "AUTHORIZED PO TOTAL",
    "NET PAYABLE",
    "AMOUNT PAYABLE",
    "INVOICE TOTAL",
    "TAXABLE VALUE",
    "CGST",
    "SGST",
    "IGST",
    "UTGST",
    "SALES TAX",
    "GST TOTAL",
    "TOTAL GST",
    "TOTAL TAX",
    "ROUND OFF",
    "DESCRIPTION",
    "ITEM ",
    "SR NO",
    "SL NO",
)


class LineItemSchema(BaseModel):
    """Structured schema for a single PO or Invoice line item."""

    description: str = Field(description="Clean item or service description")
    hsn_sac: str = Field(default="", description="HSN or SAC numeric code if shown, else empty string")
    qty: float = Field(default=1.0, description="Line quantity")
    unit_price: float = Field(default=0.0, description="Per-unit pre-tax price")
    tax_rate: float = Field(default=0.0, description="GST/tax percentage for this line (e.g. 18.0)")
    cgst: float = Field(default=0.0, description="CGST amount if itemized")
    sgst: float = Field(default=0.0, description="SGST amount if itemized")
    igst: float = Field(default=0.0, description="IGST amount if itemized")
    amount: float = Field(default=0.0, description="Extended pre-tax line amount (qty * unit_price)")


class TaxSplitSchema(BaseModel):
    """Structured Indian GST / tax split totals."""

    cgst: float = Field(default=0.0)
    sgst: float = Field(default=0.0)
    igst: float = Field(default=0.0)
    total_tax: float = Field(default=0.0)
    place_of_supply: str = Field(default="")


class ParsedPOSchema(BaseModel):
    """Structured Gemini extraction output for Purchase Orders."""

    po_number: str = Field(default="")
    vendor: str = Field(default="")
    vendor_gstin: str = Field(default="")
    buyer_gstin: str = Field(default="")
    issue_date: str = Field(default="")
    currency: str = Field(default="USD")
    line_items: list[LineItemSchema] = Field(default_factory=list)
    subtotal: float = Field(default=0.0)
    tax_split: TaxSplitSchema = Field(default_factory=TaxSplitSchema)
    authorized_amount: float = Field(default=0.0)


class ParsedInvoiceSchema(BaseModel):
    """Structured Gemini extraction output for Vendor Invoices / Bills."""

    invoice_number: str = Field(default="")
    po_ref: str = Field(default="")
    vendor: str = Field(default="")
    vendor_gstin: str = Field(default="")
    buyer_gstin: str = Field(default="")
    invoice_date: str = Field(default="")
    due_date: str = Field(default="")
    currency: str = Field(default="USD")
    line_items: list[LineItemSchema] = Field(default_factory=list)
    subtotal: float = Field(default=0.0)
    tax_split: TaxSplitSchema = Field(default_factory=TaxSplitSchema)
    billed_total: float = Field(default=0.0)


class ScannedDocumentOCRSchema(BaseModel):
    """Structured OCR transcription for scanned PDFs and bill photos."""

    doc_type: str = Field(default="invoice", description="One of: po, invoice")
    document_number: str = Field(default="")
    po_ref: str = Field(default="")
    vendor: str = Field(default="")
    vendor_gstin: str = Field(default="")
    invoice_date: str = Field(default="")
    currency: str = Field(default="USD")
    canonical_text: str = Field(default="", description="Clean multi-line transcription preserving all lines & totals")
    line_items: list[LineItemSchema] = Field(default_factory=list)
    tax_split: TaxSplitSchema = Field(default_factory=TaxSplitSchema)
    total_amount: float = Field(default=0.0)


_STRUCTURED_CACHE: dict[str, dict[str, Any]] = {}


def normalize_decimal_commas(text: str) -> str:
    """Rewrite European-style amounts ("1.234,56", "€ 600,00") to "1234.56" / "600.00".

    Without this, "600,00" is read as 60000 by the thousands-separator logic: a 100x error.
    Only applied when the document uses decimal commas consistently, i.e. it contains
    "nn,dd" amounts and no "nn.dd" ones, so ordinary US-formatted text is untouched.
    """
    if not text:
        return text
    has_decimal_comma = re.search(r"\d,\d{2}(?!\d)", text)
    has_decimal_point = re.search(r"\d\.\d{2}(?!\d)", text)
    if not has_decimal_comma or has_decimal_point:
        return text
    return re.sub(
        r"(?<![\d,.])(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})(?!\d)",
        lambda m: m.group(1).replace(".", "") + "." + m.group(2),
        text,
    )


def clear_parser_cache() -> None:
    """Clear the in-memory structured extraction cache."""
    _STRUCTURED_CACHE.clear()


def _to_num(raw: Any, default: float = 0.0) -> float:
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val == val else default
    cleaned = re.sub(r"[^\d.\-]", "", str(raw).replace(",", ""))
    if not cleaned:
        return default
    try:
        return float(cleaned)
    except ValueError:
        return default


SUPPORTED_CURRENCIES = ("USD", "INR", "EUR", "GBP")

_CURRENCY_SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£"}


def normalize_currency(code: Any, default: str = "USD") -> str:
    """Return a supported ISO currency code, falling back to `default` then USD."""
    clean = str(code or "").strip().upper()
    if clean in SUPPORTED_CURRENCIES:
        return clean
    fallback = str(default or "USD").strip().upper()
    return fallback if fallback in SUPPORTED_CURRENCIES else "USD"


def currency_symbol(code: Any, default: str = "USD") -> str:
    """Display prefix for a currency: a glyph for the majors, the ISO code otherwise."""
    clean = str(code or "").strip().upper()
    if clean in _CURRENCY_SYMBOLS:
        return _CURRENCY_SYMBOLS[clean]
    if clean:
        return f"{clean} "
    return _CURRENCY_SYMBOLS[normalize_currency(default)]


def detect_currency(text: str, explicit: str | None = None, default: str = "USD") -> str:
    """Detect the document currency, falling back to the workspace currency `default`."""
    if explicit and str(explicit).strip().upper() in SUPPORTED_CURRENCIES:
        cand = str(explicit).strip().upper()
        # Keep INR/USD accurate when text strongly signals currency
        if cand != "USD" or "$" in (text or ""):
            return cand
    src = text or ""
    if any(tok in src for tok in ("₹", "Rs.", "Rs ", "CGST", "SGST", "IGST", "GSTIN")) or re.search(r"\bINR\b", src, re.IGNORECASE):
        if "$" not in src:
            return "INR"
    if "€" in src or re.search(r"\bEUR\b", src, re.IGNORECASE):
        return "EUR"
    if "£" in src or re.search(r"\bGBP\b", src, re.IGNORECASE):
        return "GBP"
    return normalize_currency(default)


def extract_gstin_pair(text: str) -> tuple[str, str]:
    """Extract (vendor_gstin, buyer_gstin) from invoice/PO text with labeled preference."""
    src = text or ""
    vendor_gstin = ""
    buyer_gstin = ""

    for line in src.splitlines():
        matches = GSTIN_RE.findall(line.upper())
        if not matches:
            continue
        low = line.lower()
        if any(k in low for k in ("buyer", "bill to", "billed to", "recipient", "customer", "ship to")):
            if not buyer_gstin:
                buyer_gstin = matches[0]
        elif any(k in low for k in ("vendor", "supplier", "seller", "from", "gstin", "gst no", "gstin/uin")):
            if not vendor_gstin:
                vendor_gstin = matches[0]
            elif not buyer_gstin and matches[0] != vendor_gstin:
                buyer_gstin = matches[0]

    all_gstins = list(dict.fromkeys(GSTIN_RE.findall(src.upper())))
    if not vendor_gstin and all_gstins:
        vendor_gstin = all_gstins[0]
    if not buyer_gstin and len(all_gstins) > 1:
        for candidate in all_gstins:
            if candidate != vendor_gstin:
                buyer_gstin = candidate
                break
    return vendor_gstin, buyer_gstin


def extract_tax_split(text: str) -> dict[str, Any]:
    """Extract Indian GST (CGST / SGST / IGST) components deterministically from text."""
    src = text or ""

    def _find_tax_component(label: str) -> tuple[float, float]:
        # Matches "CGST @ 9%: Rs. 900.00", "CGST (9.0%) ... ₹900", or "| IGST (18%) | 1,800.00 |"
        pat = re.compile(
            rf"\b{label}\b(?:\s*(?:@|\(|at)?\s*(\d{{1,2}}(?:\.\d{{1,2}})?)\s*%?\)?)?\s*[:\-=\.\s|]*"
            rf"(?:(?:Rs\.?|INR|USD|₹|\$|€|£)\s*)?([0-9,]+\.[0-9]{{1,2}}|[0-9,]+)",
            re.IGNORECASE,
        )
        total_val = 0.0
        rate_val = 0.0
        for m in pat.finditer(src):
            rate_str, amt_str = m.group(1), m.group(2)
            # Guard against picking percentage digits as amount when no separator/currency existed
            amt = _to_num(amt_str, 0.0)
            if rate_str and abs(amt - _to_num(rate_str, -1.0)) < 1e-6 and "%" in m.group(0) and ":" not in m.group(0) and "." not in amt_str:
                continue
            total_val += amt
            if rate_str and not rate_val:
                rate_val = _to_num(rate_str, 0.0)
        return round(total_val, 2), round(rate_val, 2)

    cgst, cgst_rate = _find_tax_component("CGST")
    sgst, sgst_rate = _find_tax_component("SGST")
    igst, igst_rate = _find_tax_component("IGST")
    total_tax = round(cgst + sgst + igst, 2)
    if total_tax == 0.0:
        gst_m = re.search(
            r"(?:TOTAL\s+(?:GST|TAX)|OUTPUT\s+GST|SALES\s+TAX)\s*[:\-]?\s*(?:(?:Rs\.?|INR|USD|₹|\$|€|£)\s*)?([0-9,]+(?:\.[0-9]{1,2})?)",
            src,
            re.IGNORECASE,
        )
        if gst_m:
            total_tax = round(_to_num(gst_m.group(1)), 2)

    pos_m = re.search(r"PLACE\s+OF\s+SUPPLY\s*[:\-]\s*([^\n|]+)", src, re.IGNORECASE)
    place = pos_m.group(1).strip() if pos_m else ""
    return {
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
        "total_tax": total_tax,
        "cgst_rate": cgst_rate,
        "sgst_rate": sgst_rate,
        "igst_rate": igst_rate,
        "place_of_supply": place,
    }


def extract_dates(text: str) -> tuple[str, str]:
    """Return (invoice_or_issue_date, due_date) strings if found."""
    src = text or ""
    date_tok = r"(\d{4}-\d{2}-\d{2}|\d{2}[-/]\d{2}[-/]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"
    inv_m = re.search(rf"(?:INVOICE\s+DATE|ISSUE\s+DATE|BILL\s+DATE|DATED?)\s*[:\-]?\s*{date_tok}", src, re.IGNORECASE)
    due_m = re.search(rf"(?:DUE\s+DATE|PAYMENT\s+DUE)\s*[:\-]?\s*{date_tok}", src, re.IGNORECASE)
    return (
        inv_m.group(1).strip() if inv_m else "",
        due_m.group(1).strip() if due_m else "",
    )


def _clean_desc_and_hsn(raw_desc: str) -> tuple[str, str, float]:
    desc = (raw_desc or "").strip(" .-•|\t")
    hsn = ""
    hsn_m = HSN_LABELED_RE.search(desc)
    if hsn_m:
        hsn = hsn_m.group(1)
        desc = (desc[: hsn_m.start()] + desc[hsn_m.end() :]).strip(" ()[]|,-")
    qty = 1.0
    qty_m = re.match(r"^(\d+(?:\.\d+)?)\s*x\s+(.+)$", desc, re.IGNORECASE)
    if qty_m:
        qty = _to_num(qty_m.group(1), 1.0)
    desc = re.sub(r"\s{2,}", " ", desc).strip(" .-•|")
    return desc, hsn, qty


def _is_summary_or_header_row(upper_line: str) -> bool:
    """True for totals, tax summaries and table headers that are not line items.

    A numbered row ("01.", "2)") is always treated as a line item, so a genuine
    item whose description happens to contain a word such as "TOTAL" or "ITEM"
    (e.g. "01. Total Care Support Plan") is still parsed. Un-numbered rows keep
    the broad summary/header detection.
    """
    stripped = upper_line.strip()
    if re.match(r"^\d{1,3}[\.\)]\s+\S", stripped):
        return False
    soft = {"DESCRIPTION", "ITEM ", "SR NO", "SL NO"}
    for tok in _SKIP_ROW_PREFIXES:
        if tok not in stripped:
            continue
        if tok in soft:
            # "Item A ..... 400.00" is a line item; a header row has column titles and no amount.
            is_header = bool(re.search(r"\b(QTY|QUANTITY|RATE|AMOUNT|PRICE|HSN|SAC|UNIT)\b", stripped)) or not re.search(
                r"\d+\.\d{1,2}\b", stripped
            )
            if not is_header:
                continue
        return True
    return stripped.startswith("SUB TOTAL")


def extract_line_items_regex(text: str) -> list[dict[str, Any]]:
    """Parse dot-leader, colon-delimited, pipe-delimited, and multi-column tables."""
    items: list[dict[str, Any]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or len(line) < 4:
            continue
        upper = line.upper()
        if _is_summary_or_header_row(upper):
            continue

        # 1. Pipe-delimited table row: "01 | Cloud Server | 998314 | 2 | 5000.00 | 18% | 10000.00"
        if "|" in line and line.count("|") >= 2:
            cells = [c.strip() for c in line.split("|") if c.strip()]
            # Drop leading index cell if numeric "1" or "01"
            if cells and re.fullmatch(r"\d{1,3}\.?", cells[0]):
                cells = cells[1:]
            if cells and not any(tok in " ".join(cells).upper() for tok in ("DESCRIPTION", "QTY", "AMOUNT", "RATE")):
                money_cells = [
                    (idx, _to_num(cell, -1.0))
                    for idx, cell in enumerate(cells)
                    if re.search(r"\d+(?:\.\d+)?", cell)
                ]
                if len(cells) >= 2 and money_cells:
                    raw_desc = cells[0]
                    hsn = ""
                    qty = 1.0
                    unit_price = 0.0
                    tax_rate = 0.0
                    amt = money_cells[-1][1]
                    for cell in cells[1:-1]:
                        hsn_m = HSN_LABELED_RE.search(cell)
                        if hsn_m:
                            hsn = hsn_m.group(1)
                        elif re.fullmatch(r"\d{4,8}", cell) and not hsn:
                            hsn = cell
                        elif "%" in cell:
                            tax_rate = _to_num(cell, 0.0)
                        elif re.fullmatch(r"\d+(?:\.\d+)?(?:\s*(?:pcs|nos|units|hrs|ea))?", cell, re.IGNORECASE):
                            cand_q = _to_num(re.sub(r"[a-zA-Z\s]+", "", cell), 1.0)
                            if cand_q > 0 and cand_q <= 10000:
                                qty = cand_q
                        else:
                            cand_p = _to_num(cell, 0.0)
                            if cand_p > 0:
                                unit_price = cand_p
                    desc, desc_hsn, prefix_qty = _clean_desc_and_hsn(raw_desc)
                    hsn = hsn or desc_hsn
                    if qty == 1.0 and prefix_qty != 1.0:
                        qty = prefix_qty
                    if desc and amt >= 0:
                        if unit_price == 0.0 and qty > 0:
                            unit_price = round(amt / qty, 2)
                        q_val: int | float = int(qty) if float(qty).is_integer() else round(qty, 2)
                        items.append({
                            "description": desc,
                            "hsn_sac": hsn,
                            "qty": q_val,
                            "unit_price": round(unit_price, 2),
                            "tax_rate": round(tax_rate, 2),
                            "amount": round(amt, 2),
                        })
                        continue

        # 2. Multi-column space/tab table row
        mc = _MULTI_COL_SPACE_RE.match(line)
        if mc:
            raw_desc, hsn_grp, qty_str, rate_str, amt_str = mc.groups()
            desc, desc_hsn, _ = _clean_desc_and_hsn(raw_desc)
            hsn = hsn_grp or desc_hsn
            qty = _to_num(qty_str, 1.0)
            unit_price = _to_num(rate_str, 0.0)
            amt = _to_num(amt_str, 0.0)
            pct_m = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", line)
            tax_rate = _to_num(pct_m.group(1), 0.0) if pct_m else 0.0
            q_val = int(qty) if float(qty).is_integer() else round(qty, 2)
            if desc and amt > 0:
                items.append({
                    "description": desc,
                    "hsn_sac": hsn,
                    "qty": q_val,
                    "unit_price": round(unit_price, 2),
                    "tax_rate": round(tax_rate, 2),
                    "amount": round(amt, 2),
                })
                continue

        # 2b. "<qty> <desc> @ <rate> = <amount>"
        qa = _QTY_AT_RATE_RE.match(line)
        if qa:
            g = qa.groups()
            qty = _to_num(g[0], 1.0)
            raw_desc = g[1]
            rate = _to_num(g[2] or g[3], 0.0)
            amt = _to_num(g[4] or g[5], 0.0)
            desc, hsn, _ = _clean_desc_and_hsn(raw_desc)
            if desc and amt > 0 and qty > 0:
                items.append({
                    "description": desc,
                    "hsn_sac": hsn,
                    "qty": int(qty) if float(qty).is_integer() else round(qty, 2),
                    "unit_price": round(rate, 2),
                    "tax_rate": 0.0,
                    "amount": round(amt, 2),
                })
                continue

        # 2c. Whitespace-collapsed "<desc> <qty> <rate> <amount>" rows, trusted only if the math agrees
        qr = _QTY_RATE_AMT_RE.match(line)
        if qr:
            raw_desc, qty_s, rate_s, amt_s = qr.groups()
            qty, rate, amt = _to_num(qty_s, 1.0), _to_num(rate_s, 0.0), _to_num(amt_s, 0.0)
            desc, hsn, _ = _clean_desc_and_hsn(raw_desc)
            if desc and qty > 0 and amt > 0 and abs(qty * rate - amt) <= max(0.05, 0.005 * amt):
                items.append({
                    "description": desc,
                    "hsn_sac": hsn,
                    "qty": int(qty) if float(qty).is_integer() else round(qty, 2),
                    "unit_price": round(rate, 2),
                    "tax_rate": 0.0,
                    "amount": round(amt, 2),
                })
                continue

        # 3. Dot-leader or colon-delimited line (handles $, ₹, Rs., INR, EUR, GBP)
        m = _LINE_DOT_RE.match(line) or _LINE_COLON_RE.match(line)
        if m:
            raw_desc = m.group(1)
            amt = float((m.group(2) or m.group(3) or "0").replace(",", ""))
            desc, hsn, qty = _clean_desc_and_hsn(raw_desc)
            if desc:
                q_val = int(qty) if float(qty).is_integer() else round(qty, 2)
                items.append({
                    "description": desc,
                    "hsn_sac": hsn,
                    "qty": q_val,
                    "unit_price": round(amt / qty, 2) if qty > 0 else round(amt, 2),
                    "tax_rate": 0.0,
                    "amount": round(amt, 2),
                })
    return items


def _empty_po_structure() -> dict[str, Any]:
    """Neutral, honestly-empty PO used when no document text was supplied at all.

    Never substitutes placeholder company/amount data for a blank document — that
    would silently present demo content as if it were the user's own evidence.
    """
    return {
        "po_number": "",
        "vendor": "",
        "vendor_gstin": "",
        "gstin": "",
        "buyer_gstin": "",
        "issue_date": "",
        "currency": "USD",
        "hsn_codes": [],
        "line_items": [],
        "subtotal": 0.0,
        "tax_split": {"cgst": 0.0, "sgst": 0.0, "igst": 0.0, "total_tax": 0.0},
        "authorized_amount": 0.0,
        "parser_mode": "No Document Provided",
        "math_check": {"consistent": True, "note": "No document text supplied"},
    }


def parse_po_regex(po_text: str, default_text: str = "", default_currency: str = "USD") -> dict[str, Any]:
    """Deterministic regex + GST parser for Purchase Orders."""
    text = normalize_decimal_commas((po_text or "").strip() or default_text)
    if not text:
        return _empty_po_structure()
    po_m = re.search(r"(PO\s*#[A-Za-z0-9\-]+|PO-[A-Za-z0-9\-]+)", text, re.IGNORECASE)
    if not po_m:
        po_m = re.search(r"PURCHASE\s+ORDER\s*(?:NO\.?|NUMBER|#)?\s*[:#]\s*([A-Za-z0-9\-]+)", text, re.IGNORECASE)
    if not po_m:
        po_m = re.search(
            r"\bP\.?O\.?\s*(?:NO\.?|NUMBER|NUM|#)\s*[:#.\-]*\s*([A-Za-z0-9][A-Za-z0-9\-/]*\d[A-Za-z0-9\-/]*)",
            text,
            re.IGNORECASE,
        )
    po_id = po_m.group(1).upper() if po_m else "PO-UNSPECIFIED"

    vendor_m = re.search(r"(?:VENDOR|SUPPLIER)\s*(?::|->|=>|-)\s*([^\n(|]+?)(?:\s{2,}|\s*\||\s*\(|$)", text, re.IGNORECASE | re.MULTILINE)
    vendor = vendor_m.group(1).strip() if vendor_m else "(Vendor Not Specified)"

    vendor_gstin, buyer_gstin = extract_gstin_pair(text)
    currency = detect_currency(text, default=default_currency)
    tax_split = extract_tax_split(text)
    issue_date, _ = extract_dates(text)
    items = extract_line_items_regex(text)

    cap_m = re.search(
        r"(?:MAXIMUM\s+AUTHORIZED\s+AMOUNT|AUTHORIZED\s+PO\s+TOTAL|AUTHORIZED\s+AMOUNT|FLAT\s+FEE|TOTAL\s+AUTHORIZED|GRAND\s+TOTAL|PO\s+TOTAL)\s*[:\-]?\s*(?:Rs\.?|INR|USD|EUR|GBP|₹|\$|€|£)?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if cap_m:
        authorized_amount = round(_to_num(cap_m.group(1)), 2)
    elif items:
        subtotal_items = round(sum(float(i["amount"]) for i in items), 2)
        authorized_amount = round(subtotal_items + float(tax_split.get("total_tax", 0.0)), 2)
    else:
        all_money = re.findall(r"(?:Rs\.?|INR|USD|₹|\$|€|£)\s*([0-9,]+(?:\.[0-9]{1,2})?)", text, re.IGNORECASE)
        authorized_amount = round(_to_num(all_money[-1]), 2) if all_money else 0.00

    subtotal = round(sum(float(i["amount"]) for i in items), 2) if items else authorized_amount
    hsn_codes = list(
        dict.fromkeys(
            [str(i.get("hsn_sac") or "").strip() for i in items if str(i.get("hsn_sac") or "").strip()]
            + HSN_LABELED_RE.findall(text)
        )
    )
    return {
        "po_number": po_id,
        "vendor": vendor,
        "vendor_gstin": vendor_gstin,
        "gstin": vendor_gstin,
        "buyer_gstin": buyer_gstin,
        "issue_date": issue_date,
        "currency": currency,
        "hsn_codes": hsn_codes,
        "line_items": items or [{"description": "Authorized Contracted Scope", "hsn_sac": hsn_codes[0] if hsn_codes else "", "qty": 1, "unit_price": authorized_amount, "tax_rate": 0.0, "amount": authorized_amount}],
        "subtotal": subtotal,
        "tax_split": tax_split,
        "authorized_amount": authorized_amount,
        "parser_mode": "Deterministic Regex+GST",
        "math_check": {"consistent": True, "note": "Deterministic regex extraction"},
    }


def _empty_invoice_structure() -> dict[str, Any]:
    """Neutral, honestly-empty invoice used when no document text was supplied at all."""
    return {
        "invoice_number": "",
        "po_ref": "",
        "vendor": "",
        "vendor_gstin": "",
        "gstin": "",
        "buyer_gstin": "",
        "invoice_date": "",
        "due_date": "",
        "currency": "USD",
        "hsn_codes": [],
        "line_items": [],
        "subtotal": 0.0,
        "tax_rate": 0.0,
        "tax_amount": 0.0,
        "tax_split": {"cgst": 0.0, "sgst": 0.0, "igst": 0.0, "total_tax": 0.0},
        "billed_total": 0.0,
        "parser_mode": "No Document Provided",
        "math_check": {"consistent": True, "note": "No document text supplied"},
    }


def parse_invoice_regex(
    inv_text: str,
    apply_tax: bool = False,
    default_text: str = "",
    default_currency: str = "USD",
) -> dict[str, Any]:
    """Deterministic regex + GST parser for Vendor Invoices."""
    text = normalize_decimal_commas((inv_text or "").strip() or default_text)
    if not text:
        return _empty_invoice_structure()
    inv_m = re.search(r"\b(INV-[A-Za-z0-9\-]+)\b", text, re.IGNORECASE)
    if not inv_m:
        inv_m = re.search(
            r"INVOICE\s*(?:NO\.?|NUMBER|#)?\s*[:#]\s*([A-Za-z0-9\-/]+)",
            text,
            re.IGNORECASE,
        )
    if not inv_m:
        inv_m = re.search(
            r"\bINVOICE\s*(?:NO\.?|NUMBER|NUM|#)?\s*[:#.\-]?\s*([A-Za-z0-9][A-Za-z0-9\-/]*\d[A-Za-z0-9\-/]*)",
            text,
            re.IGNORECASE,
        )
    invoice_id = inv_m.group(1).upper() if inv_m else "INV-UNSPECIFIED"

    po_ref_m = re.search(
        r"(?:PO\s*REF(?:ERENCE)?|AGAINST\s+PO|ORDER\s+NO\.?)\s*[:#]?\s*(PO\s*#?[A-Za-z0-9\-]+)",
        text,
        re.IGNORECASE,
    )
    po_ref = po_ref_m.group(1).upper() if po_ref_m else ""

    vendor_m = re.search(r"(?:VENDOR|SUPPLIER|SELLER|FROM)\s*:\s*([^\n(|]+)", text, re.IGNORECASE)
    vendor = vendor_m.group(1).strip() if vendor_m else ""
    if not vendor:
        # Typical GST invoice header: "<Seller name>   GSTIN: 29AAA..."
        head_m = re.search(r"^\s*([A-Za-z][A-Za-z0-9 .,&'\-]{2,60}?)\s{2,}\|?\s*GSTIN\b", text, re.IGNORECASE | re.MULTILINE)
        if head_m:
            vendor = head_m.group(1).strip()

    vendor_gstin, buyer_gstin = extract_gstin_pair(text)
    currency = detect_currency(text, default=default_currency)
    tax_split = extract_tax_split(text)
    inv_date, due_date = extract_dates(text)
    items = extract_line_items_regex(text)

    total_m = re.search(
        r"(?:GRAND\s+TOTAL|INVOICE\s+TOTAL|TOTAL\s+INVOICE\s+VALUE|TOTAL\s+AMOUNT\s+DUE|TOTAL\s+DUE|TOTAL\s+PAYABLE|AMOUNT\s+DUE|BALANCE\s+DUE|NET\s+PAYABLE|AMOUNT\s+PAYABLE)\s*[:\-]?\s*(?:Rs\.?|INR|USD|EUR|GBP|₹|\$|€|£)?\s*([0-9,]+(?:\.[0-9]{1,2})?)",
        text,
        re.IGNORECASE,
    )
    if not total_m:
        total_m = re.search(
            r"^\s*TOTAL\s*[:\-]?\s*(?:Rs\.?|INR|USD|EUR|GBP|₹|\$|€|£)?\s*([0-9,]+(?:\.[0-9]{1,2})?)\s*(?:USD|INR|EUR|GBP)?\s*$",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
    extracted_gst_tax = float(tax_split.get("total_tax", 0.0))

    if items:
        subtotal = round(sum(float(i["amount"]) for i in items), 2)
        if total_m:
            billed_total = round(_to_num(total_m.group(1)), 2)
        else:
            billed_total = round(subtotal + extracted_gst_tax, 2)
    elif total_m:
        billed_total = round(_to_num(total_m.group(1)), 2)
        subtotal = round(max(billed_total - extracted_gst_tax, 0.0), 2)
    else:
        all_money = re.findall(r"(?:Rs\.?|INR|USD|₹|\$|€|£)\s*([0-9,]+(?:\.[0-9]{1,2})?)", text, re.IGNORECASE)
        billed_total = round(_to_num(all_money[-1]), 2) if all_money else 0.00
        subtotal = round(max(billed_total - extracted_gst_tax, 0.0), 2)

    # Preserve explicit GST tax split from bill; keep +10% toggle for tax-exclusive scenarios
    if extracted_gst_tax > 0:
        tax_amount = round(extracted_gst_tax, 2)
        tax_rate = round((tax_amount / subtotal), 4) if subtotal > 0 else 0.0
        total_with_tax = billed_total
    elif apply_tax:
        tax_amount = round(billed_total * 0.10, 2)
        tax_rate = 0.10
        total_with_tax = round(billed_total + tax_amount, 2)
    else:
        tax_amount = 0.0
        tax_rate = 0.0
        total_with_tax = billed_total

    hsn_codes = list(
        dict.fromkeys(
            [str(i.get("hsn_sac") or "").strip() for i in items if str(i.get("hsn_sac") or "").strip()]
            + HSN_LABELED_RE.findall(text)
        )
    )
    expected_sum = round(subtotal + extracted_gst_tax, 2) if extracted_gst_tax > 0 else subtotal
    math_consistent = abs(billed_total - expected_sum) <= 0.05 or (not items)
    return {
        "invoice_number": invoice_id,
        "po_ref": po_ref,
        "vendor": vendor,
        "vendor_gstin": vendor_gstin,
        "gstin": vendor_gstin,
        "buyer_gstin": buyer_gstin,
        "invoice_date": inv_date,
        "due_date": due_date,
        "currency": currency,
        "hsn_codes": hsn_codes,
        "line_items": items or [{"description": "Invoiced Total", "hsn_sac": hsn_codes[0] if hsn_codes else "", "qty": 1, "unit_price": billed_total, "tax_rate": 0.0, "amount": billed_total}],
        "subtotal": subtotal,
        "tax_rate": tax_rate,
        "tax_amount": tax_amount,
        "tax_split": tax_split,
        "billed_total": total_with_tax,
        "parser_mode": "Deterministic Regex+GST",
        "math_check": {
            "consistent": math_consistent,
            "line_sum": subtotal,
            "tax_sum": extracted_gst_tax,
            "expected_total": expected_sum,
            "extracted_total": billed_total,
        },
    }


def _strip_json_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def _call_gemini_structured(
    prompt: str,
    schema_cls: type[BaseModel],
    *,
    media_bytes: bytes | None = None,
    mime_type: str | None = None,
    llm_backend: str = "Auto (Gemini → Local Ollama)",
    client: Any = None,
    max_wait_s: float = 8.0,
) -> dict[str, Any] | None:
    """Invoke Gemini structured JSON output (response_json_schema) with strict safety caps."""
    if llm_backend in {"Offline Deterministic"} or str(llm_backend).startswith("Local Only"):
        return None
    if os.getenv("OVERLORD_LIVE_LLM", "1") != "1" and client is None:
        return None

    active_client = client
    if active_client is None:
        api_key = (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
        if not api_key:
            return None
        try:
            active_client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=12000))
        except Exception:
            return None

    primary = os.getenv("GEMINI_PRO_MODEL", "gemini-3.5-flash").strip()
    fallback = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite").strip()

    contents: Any = prompt
    if media_bytes and mime_type:
        contents = [
            prompt,
            types.Part.from_bytes(data=media_bytes, mime_type=mime_type),
        ]

    config = types.GenerateContentConfig(
        temperature=0.0,
        response_mime_type="application/json",
        response_json_schema=schema_cls.model_json_schema(),
    )

    def _invoke() -> dict[str, Any] | None:
        for candidate in (primary, fallback):
            if not candidate:
                continue
            try:
                resp = active_client.models.generate_content(
                    model=candidate,
                    contents=contents,
                    config=config,
                )
                raw_text = _strip_json_fences(getattr(resp, "text", None) or "")
                if not raw_text:
                    continue
                parsed_json = json.loads(raw_text)
                if isinstance(parsed_json, dict):
                    return schema_cls.model_validate(parsed_json).model_dump()
            except Exception:
                continue
        return None

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(_invoke)
    try:
        return future.result(timeout=max_wait_s)
    except Exception:
        return None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _normalize_line_items(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        desc = str(item.get("description") or "").strip()
        if not desc:
            continue
        qty = max(_to_num(item.get("qty"), 1.0), 0.01)
        amt = round(max(_to_num(item.get("amount"), 0.0), 0.0), 2)
        unit_price = round(max(_to_num(item.get("unit_price"), 0.0), 0.0), 2)
        if amt == 0.0 and unit_price > 0:
            amt = round(qty * unit_price, 2)
        elif unit_price == 0.0 and qty > 0 and amt > 0:
            unit_price = round(amt / qty, 2)
        q_val: int | float = int(qty) if float(qty).is_integer() else round(qty, 2)
        normalized.append({
            "description": desc,
            "hsn_sac": re.sub(r"\D+", "", str(item.get("hsn_sac") or ""))[:8],
            "qty": q_val,
            "unit_price": unit_price,
            "tax_rate": round(max(_to_num(item.get("tax_rate"), 0.0), 0.0), 2),
            "cgst": round(max(_to_num(item.get("cgst"), 0.0), 0.0), 2),
            "sgst": round(max(_to_num(item.get("sgst"), 0.0), 0.0), 2),
            "igst": round(max(_to_num(item.get("igst"), 0.0), 0.0), 2),
            "amount": amt,
        })
    return normalized


def _verify_tax_split(raw_split: dict[str, Any] | None, items: list[dict[str, Any]], regex_split: dict[str, Any]) -> dict[str, Any]:
    raw = raw_split if isinstance(raw_split, dict) else {}
    cgst = round(_to_num(raw.get("cgst"), regex_split.get("cgst", 0.0)), 2)
    sgst = round(_to_num(raw.get("sgst"), regex_split.get("sgst", 0.0)), 2)
    igst = round(_to_num(raw.get("igst"), regex_split.get("igst", 0.0)), 2)
    if cgst == 0.0 and sgst == 0.0 and igst == 0.0:
        cgst = round(sum(float(i.get("cgst", 0.0)) for i in items), 2) or float(regex_split.get("cgst", 0.0))
        sgst = round(sum(float(i.get("sgst", 0.0)) for i in items), 2) or float(regex_split.get("sgst", 0.0))
        igst = round(sum(float(i.get("igst", 0.0)) for i in items), 2) or float(regex_split.get("igst", 0.0))
    split_sum = round(cgst + sgst + igst, 2)
    total_tax = split_sum if split_sum > 0 else round(_to_num(raw.get("total_tax"), regex_split.get("total_tax", 0.0)), 2)
    return {
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
        "total_tax": total_tax,
        "cgst_rate": float(regex_split.get("cgst_rate", 0.0)),
        "sgst_rate": float(regex_split.get("sgst_rate", 0.0)),
        "igst_rate": float(regex_split.get("igst_rate", 0.0)),
        "place_of_supply": str(raw.get("place_of_supply") or regex_split.get("place_of_supply") or "").strip(),
    }


def extract_po_structured(
    po_text: str,
    *,
    default_text: str = "",
    use_llm: bool | None = None,
    llm_backend: str = "Auto (Gemini → Local Ollama)",
    media_bytes: bytes | None = None,
    mime_type: str | None = None,
    genai_client: Any = None,
    default_currency: str = "USD",
) -> dict[str, Any]:
    """Extract PO structure using Gemini Structured JSON with deterministic regex safety net."""
    workspace_ccy = normalize_currency(default_currency)
    regex_po = parse_po_regex(po_text, default_text=default_text, default_currency=workspace_ccy)
    if not (po_text or "").strip() and not (default_text or "").strip():
        # Nothing was supplied at all; never let the LLM invent a document from thin air.
        return regex_po
    should_llm = use_llm if use_llm is not None else (
        llm_backend not in {"Offline Deterministic"}
        and not str(llm_backend).startswith("Local Only")
        and (os.getenv("OVERLORD_LIVE_LLM", "1") == "1" or genai_client is not None)
    )
    if not should_llm:
        return regex_po

    src = (po_text or "").strip() or default_text
    cache_key = ""
    if media_bytes is None and genai_client is None:
        cache_key = f"po:{workspace_ccy}:" + hashlib.sha256(src.encode("utf-8", errors="ignore")).hexdigest()
        if cache_key in _STRUCTURED_CACHE:
            return dict(_STRUCTURED_CACHE[cache_key])

    prompt = (
        "Extract structured Purchase Order data from the procurement document below. "
        "Capture exact PO number, supplier/vendor name, Indian 15-char GSTINs if present, "
        "line items with HSN/SAC codes, quantity, unit_price, tax_rate, pre-tax line amount, "
        "CGST/SGST/IGST tax split, currency code, and total authorized amount. "
        "Leave unknown fields empty or 0.\n\nDOCUMENT:\n" + src[:6000]
    )
    llm_data = _call_gemini_structured(
        prompt,
        ParsedPOSchema,
        media_bytes=media_bytes,
        mime_type=mime_type,
        llm_backend=llm_backend,
        client=genai_client,
    )
    if not llm_data:
        return regex_po

    items = _normalize_line_items(llm_data.get("line_items") or []) or regex_po["line_items"]
    tax_split = _verify_tax_split(llm_data.get("tax_split"), items, regex_po["tax_split"])
    computed_sub = round(sum(float(i["amount"]) for i in items), 2)
    llm_auth = round(_to_num(llm_data.get("authorized_amount"), 0.0), 2)
    authorized_amount = llm_auth if llm_auth > 0 else (
        round(computed_sub + float(tax_split["total_tax"]), 2) if computed_sub > 0 else regex_po["authorized_amount"]
    )
    expected_total = round(computed_sub + float(tax_split["total_tax"]), 2)
    vendor_gstin = str(llm_data.get("vendor_gstin") or regex_po["vendor_gstin"]).strip().upper()
    buyer_gstin = str(llm_data.get("buyer_gstin") or regex_po["buyer_gstin"]).strip().upper()
    hsn_codes = list(
        dict.fromkeys(
            [str(i.get("hsn_sac") or "").strip() for i in items if str(i.get("hsn_sac") or "").strip()]
            + list(regex_po.get("hsn_codes") or [])
        )
    )
    merged = {
        **regex_po,
        "po_number": str(llm_data.get("po_number") or "").strip() or regex_po["po_number"],
        "vendor": str(llm_data.get("vendor") or "").strip() or regex_po["vendor"],
        "vendor_gstin": vendor_gstin,
        "gstin": vendor_gstin,
        "buyer_gstin": buyer_gstin,
        "issue_date": str(llm_data.get("issue_date") or "").strip() or regex_po["issue_date"],
        "currency": detect_currency(src, explicit=llm_data.get("currency"), default=workspace_ccy),
        "hsn_codes": hsn_codes,
        "line_items": items,
        "subtotal": computed_sub,
        "tax_split": tax_split,
        "authorized_amount": authorized_amount,
        "parser_mode": "Gemini Structured JSON",
        "math_check": {
            "consistent": abs(authorized_amount - expected_total) <= 0.05,
            "line_sum": computed_sub,
            "tax_sum": float(tax_split["total_tax"]),
            "expected_total": expected_total,
            "extracted_total": authorized_amount,
        },
    }
    if cache_key:
        _STRUCTURED_CACHE[cache_key] = dict(merged)
    return merged


def extract_invoice_structured(
    inv_text: str,
    apply_tax: bool = False,
    *,
    default_text: str = "",
    use_llm: bool | None = None,
    llm_backend: str = "Auto (Gemini → Local Ollama)",
    media_bytes: bytes | None = None,
    mime_type: str | None = None,
    genai_client: Any = None,
    default_currency: str = "USD",
) -> dict[str, Any]:
    """Extract messy Invoice/GST data via Gemini Structured JSON with deterministic math verification."""
    workspace_ccy = normalize_currency(default_currency)
    regex_inv = parse_invoice_regex(
        inv_text, apply_tax=apply_tax, default_text=default_text, default_currency=workspace_ccy
    )
    if not (inv_text or "").strip() and not (default_text or "").strip():
        # Nothing was supplied at all; never let the LLM invent a document from thin air.
        return regex_inv
    should_llm = use_llm if use_llm is not None else (
        llm_backend not in {"Offline Deterministic"}
        and not str(llm_backend).startswith("Local Only")
        and (os.getenv("OVERLORD_LIVE_LLM", "1") == "1" or genai_client is not None)
    )
    if not should_llm:
        return regex_inv

    src = (inv_text or "").strip() or default_text
    cache_key = ""
    if media_bytes is None and genai_client is None:
        cache_key = f"inv:{int(bool(apply_tax))}:{workspace_ccy}:" + hashlib.sha256(src.encode("utf-8", errors="ignore")).hexdigest()
        if cache_key in _STRUCTURED_CACHE:
            return dict(_STRUCTURED_CACHE[cache_key])

    prompt = (
        "Extract structured Vendor Invoice data from the billing document below. "
        "Handle multi-column tables cleanly: capture exact invoice_number, referenced po_ref, "
        "vendor name, 15-char Indian vendor_gstin and buyer_gstin if present, invoice_date, "
        "currency code, every line item (description, hsn_sac code, qty, unit_price, tax_rate, pre-tax amount), "
        "subtotal, GST tax_split (cgst, sgst, igst, total_tax, place_of_supply), and grand billed_total.\n\n"
        "DOCUMENT:\n" + src[:6000]
    )
    llm_data = _call_gemini_structured(
        prompt,
        ParsedInvoiceSchema,
        media_bytes=media_bytes,
        mime_type=mime_type,
        llm_backend=llm_backend,
        client=genai_client,
    )
    if not llm_data:
        return regex_inv

    items = _normalize_line_items(llm_data.get("line_items") or []) or regex_inv["line_items"]
    tax_split = _verify_tax_split(llm_data.get("tax_split"), items, regex_inv["tax_split"])
    computed_sub = round(sum(float(i["amount"]) for i in items), 2)
    extracted_gst_tax = float(tax_split["total_tax"])
    expected_sum = round(computed_sub + extracted_gst_tax, 2)
    llm_total = round(_to_num(llm_data.get("billed_total"), 0.0), 2)
    regex_total = float(regex_inv.get("billed_total", 0.0) or 0.0)
    if llm_total > 0:
        # Safety net: if LLM hallucinated total while deterministic regex matches line_sum + tax_sum, trust deterministic sum
        if expected_sum > 0 and regex_total > 0 and abs(regex_total - expected_sum) <= 0.05 and abs(llm_total - expected_sum) > 0.05:
            billed_total = regex_total
        else:
            billed_total = llm_total
    elif expected_sum > 0:
        billed_total = expected_sum
    else:
        billed_total = regex_total

    if extracted_gst_tax > 0:
        tax_amount = round(extracted_gst_tax, 2)
        tax_rate = round(tax_amount / computed_sub, 4) if computed_sub > 0 else 0.0
        total_with_tax = billed_total
    elif apply_tax:
        tax_amount = round(billed_total * 0.10, 2)
        tax_rate = 0.10
        total_with_tax = round(billed_total + tax_amount, 2)
    else:
        tax_amount = 0.0
        tax_rate = 0.0
        total_with_tax = billed_total

    vendor_gstin = str(llm_data.get("vendor_gstin") or regex_inv["vendor_gstin"]).strip().upper()
    buyer_gstin = str(llm_data.get("buyer_gstin") or regex_inv["buyer_gstin"]).strip().upper()
    hsn_codes = list(
        dict.fromkeys(
            [str(i.get("hsn_sac") or "").strip() for i in items if str(i.get("hsn_sac") or "").strip()]
            + list(regex_inv.get("hsn_codes") or [])
        )
    )
    merged = {
        **regex_inv,
        "invoice_number": str(llm_data.get("invoice_number") or "").strip() or regex_inv["invoice_number"],
        "po_ref": str(llm_data.get("po_ref") or "").strip() or regex_inv["po_ref"],
        "vendor": str(llm_data.get("vendor") or "").strip() or regex_inv["vendor"],
        "vendor_gstin": vendor_gstin,
        "gstin": vendor_gstin,
        "buyer_gstin": buyer_gstin,
        "invoice_date": str(llm_data.get("invoice_date") or "").strip() or regex_inv["invoice_date"],
        "due_date": str(llm_data.get("due_date") or "").strip() or regex_inv["due_date"],
        "currency": detect_currency(src, explicit=llm_data.get("currency"), default=workspace_ccy),
        "hsn_codes": hsn_codes,
        "line_items": items,
        "subtotal": computed_sub,
        "tax_rate": tax_rate,
        "tax_amount": tax_amount,
        "tax_split": tax_split,
        "billed_total": total_with_tax,
        "parser_mode": "Gemini Structured JSON",
        "math_check": {
            "consistent": abs(billed_total - expected_sum) <= 0.05,
            "line_sum": computed_sub,
            "tax_sum": extracted_gst_tax,
            "expected_total": expected_sum,
            "extracted_total": billed_total,
        },
    }
    if cache_key:
        _STRUCTURED_CACHE[cache_key] = dict(merged)
    return merged


def extract_scanned_document_text(
    file_path: str | Path,
    *,
    llm_backend: str = "Auto (Gemini → Local Ollama)",
    genai_client: Any = None,
) -> str:
    """Use Gemini multimodal structured OCR for scanned PDFs or bill photos."""
    path = Path(str(file_path))
    if not path.is_file():
        return ""
    ext = path.suffix.lower()
    media_bytes: bytes | None = None
    mime_type: str | None = None

    if ext in _IMAGE_MIME_TYPES:
        media_bytes = path.read_bytes()
        mime_type = _IMAGE_MIME_TYPES[ext]
    elif ext == ".pdf":
        media_bytes = path.read_bytes()
        mime_type = "application/pdf"
    else:
        return ""

    ocr = _call_gemini_structured(
        "Transcribe and extract all fields, GSTINs, HSN/SAC codes, table line items, CGST/SGST/IGST "
        "splits, and grand totals from this scanned procurement document.",
        ScannedDocumentOCRSchema,
        media_bytes=media_bytes,
        mime_type=mime_type,
        llm_backend=llm_backend,
        client=genai_client,
        max_wait_s=12.0,
    )
    if not ocr:
        return ""

    canonical = str(ocr.get("canonical_text") or "").strip()
    if canonical:
        return canonical

    doc_type = str(ocr.get("doc_type") or "invoice").lower()
    header = f"PURCHASE ORDER NO.: {ocr.get('document_number') or 'PO-SCANNED'}" if doc_type == "po" else f"INVOICE NO.: {ocr.get('document_number') or 'INV-SCANNED'}"
    curr = detect_currency("", explicit=ocr.get("currency"))
    sym = currency_symbol(curr)
    lines = [header]
    if ocr.get("po_ref"):
        lines.append(f"PO REF: {ocr['po_ref']}")
    if ocr.get("vendor"):
        lines.append(f"VENDOR: {ocr['vendor']}")
    if ocr.get("vendor_gstin"):
        lines.append(f"GSTIN: {ocr['vendor_gstin']}")
    if ocr.get("invoice_date"):
        lines.append(f"INVOICE DATE: {ocr['invoice_date']}")
    for idx, item in enumerate(ocr.get("line_items") or [], start=1):
        hsn = f" (HSN {item['hsn_sac']})" if item.get("hsn_sac") else ""
        lines.append(f"{idx:02d}. {item.get('description', 'Line Item')}{hsn} ........ {sym}{float(item.get('amount', 0.0)):,.2f}")
    split = ocr.get("tax_split") or {}
    for tax_k in ("cgst", "sgst", "igst"):
        if float(split.get(tax_k, 0.0) or 0.0) > 0:
            lines.append(f"{tax_k.upper()}: {sym}{float(split[tax_k]):,.2f}")
    total_lbl = "MAXIMUM AUTHORIZED AMOUNT" if doc_type == "po" else "TOTAL DUE"
    lines.append(f"{total_lbl}: {sym}{float(ocr.get('total_amount', 0.0)):,.2f}")
    return "\n".join(lines)
