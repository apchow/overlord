"""System #4 step 8b: suggested file names (standard library only)."""
from __future__ import annotations

from pathlib import Path

import auto_rename


def test_suggest_filename_shape() -> None:
    name = auto_rename.suggest_filename(
        "acme_traders", "Shree Ganesh Steels Pvt. Ltd.", "INV/2026/0042", "03/04/2026", "scan 1.PDF"
    )
    assert name == "acme-traders_Shree-Ganesh-Steels-Pvt-Ltd_INV-2026-0042_2026-04-03.pdf"


def test_missing_fields_use_placeholders() -> None:
    assert auto_rename.suggest_filename("", None, "", "", "x.txt") == "client_vendor_invoice_nodate.txt"
    assert auto_rename.suggest_filename("c", "v", "1", "2026-04-03", "noext").endswith("_2026-04-03.pdf")


def test_non_ascii_and_long_parts() -> None:
    assert auto_rename.slug_part("Café Ölmühle", "x") == "Cafe-Olmuhle"
    assert len(auto_rename.slug_part("A" * 100, "x")) == auto_rename.MAX_PART_LEN
    assert auto_rename.slug_part("../../etc", "x") == "etc"


def test_dates_day_first_by_default_and_switchable() -> None:
    assert auto_rename.normalize_date("03/04/2026") == "2026-04-03"
    assert auto_rename.normalize_date("03/04/2026", day_first=False) == "2026-03-04"
    assert auto_rename.normalize_date("2026-04-03T10:00:00") == "2026-04-03"
    assert auto_rename.normalize_date("3 Apr 2026") == "2026-04-03"
    assert auto_rename.normalize_date("April 3, 2026") == "2026-04-03"
    assert auto_rename.normalize_date("sometime") == ""


def test_unique_path_adds_a_number(tmp_path: Path) -> None:
    first = auto_rename.unique_path(tmp_path, "a.pdf")
    first.write_text("x")
    second = auto_rename.unique_path(tmp_path, "a.pdf")
    assert second.name == "a-2.pdf"
    second.write_text("x")
    assert auto_rename.unique_path(tmp_path, "a.pdf").name == "a-3.pdf"
