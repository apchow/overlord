"""System #4 step 8b: suggested names for processed invoice files.

``suggest_filename`` builds ``<client>_<vendor>_<invoice>_<YYYY-MM-DD>.<ext>`` from an
audit's fields, using only safe ASCII characters. Nothing here moves files; the inbox
watcher uses it only when auto-rename is switched on (``OVERLORD_AUTO_RENAME=1``).
Standard library only.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path

# Indian invoices write 03/04/2026 for 3 April. True reads such dates day first;
# set False to read them month first. ISO dates (2026-04-03) are read the same either way.
AUTO_RENAME_DAY_FIRST = True

MAX_PART_LEN = 40
MAX_NAME_LEN = 150

_DAY_FIRST_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y")
_MONTH_FIRST_FORMATS = ("%m/%d/%Y", "%m-%d-%Y", "%m.%d.%Y", "%m/%d/%y", "%m-%d-%y")
_UNAMBIGUOUS_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y%m%d",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%b-%Y",
    "%d-%B-%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d %Y",
    "%B %d %Y",
)


def slug_part(raw: object, fallback: str, max_len: int = MAX_PART_LEN) -> str:
    """ASCII letters, digits and hyphens only; runs of anything else become one hyphen."""
    text = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    text = text[:max_len].rstrip("-")
    return text or fallback


def normalize_date(raw: object, *, day_first: bool | None = None) -> str:
    """Return the date as YYYY-MM-DD, or "" when it can't be read."""
    text = re.sub(r"\s+", " ", str(raw or "").strip())
    if not text:
        return ""
    text = text.split("T", 1)[0] if re.match(r"^\d{4}-\d{2}-\d{2}T", text) else text
    first = AUTO_RENAME_DAY_FIRST if day_first is None else day_first
    ordered = _DAY_FIRST_FORMATS + _MONTH_FIRST_FORMATS if first else _MONTH_FIRST_FORMATS + _DAY_FIRST_FORMATS
    for fmt in _UNAMBIGUOUS_FORMATS + ordered:
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def suggest_filename(
    client_id: object,
    vendor: object,
    invoice_number: object,
    invoice_date: object,
    original_name: str,
    *,
    day_first: bool | None = None,
) -> str:
    """``<client>_<vendor>_<invoice>_<date><ext>``, keeping the original file's extension."""
    ext = Path(original_name or "").suffix.lower()
    ext = ext if re.fullmatch(r"\.[a-z0-9]{1,5}", ext or "") else ".pdf"
    parts = [
        slug_part(client_id, "client"),
        slug_part(vendor, "vendor"),
        slug_part(invoice_number, "invoice"),
        normalize_date(invoice_date, day_first=day_first) or "nodate",
    ]
    stem = "_".join(parts)[: MAX_NAME_LEN - len(ext)].rstrip("-_")
    return stem + ext


def unique_path(folder: Path, name: str) -> Path:
    """``folder/name``, or ``name-2``, ``name-3``... if that file already exists."""
    candidate = folder / name
    if not candidate.exists():
        return candidate
    stem, ext = Path(name).stem, Path(name).suffix
    n = 2
    while (folder / f"{stem}-{n}{ext}").exists():
        n += 1
    return folder / f"{stem}-{n}{ext}"
