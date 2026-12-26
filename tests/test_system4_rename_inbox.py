"""System #4 step 8b: auto-rename in the inbox watcher is off by default."""
from __future__ import annotations

from pathlib import Path

import pytest

import inbox_watcher
import storage
import structured_parser

PO = (
    "PURCHASE ORDER NO.: PO #101\n"
    "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
    "ISSUE DATE: 2026-11-15\n"
    "01. Cloud WAF Plan (SAC 998314) ........ ₹1,000.00\n"
    "IGST @ 18%: ₹180.00\n"
    "AUTHORIZED AMOUNT: ₹1,180.00\n"
)
INV = (
    "TAX INVOICE NO.: INV-101 | PO REF: PO #101\n"
    "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
    "INVOICE DATE: 2026-11-22\n"
    "01. Cloud WAF Plan (SAC 998314) ........ ₹1,000.00\n"
    "IGST @ 18%: ₹180.00\n"
    "TOTAL DUE: ₹1,180.00\n"
)


def _scan(tmp_path: Path, monkeypatch, **kwargs):
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    structured_parser.clear_parser_cache()
    db_path = tmp_path / "rename.db"
    storage.init_db(db_path=db_path)
    storage.upsert_client("bharat_fintech", "Bharat FinTech Pvt Ltd", currency="INR", db_path=db_path)
    inbox = inbox_watcher.client_inbox_dir("bharat_fintech", watch_root=tmp_path / "inbox")
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "PO_101.txt").write_text(PO, encoding="utf-8")
    (inbox / "INV_101.txt").write_text(INV, encoding="utf-8")
    scan = inbox_watcher.scan_client_inbox_once(
        "bharat_fintech",
        source_type="folder",
        watch_dir=inbox,
        export_dir=tmp_path / "exports",
        db_path=db_path,
        **kwargs,
    )
    return scan, inbox / "processed"


def test_default_keeps_stamped_names(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(inbox_watcher, "AUTO_RENAME_PROCESSED", False)
    scan, processed = _scan(tmp_path, monkeypatch)
    assert scan["renamed"] == []
    names = sorted(p.name for p in processed.iterdir())
    assert len(names) == 2
    assert names[0].endswith("_INV_101.txt") and names[1].endswith("_PO_101.txt")
    row = scan["batch_result"]["summary_rows"][0]
    assert row["source_invoice_file"] == "INV_101.txt"
    assert row["suggested_filename"].startswith("bharat-fintech_")


@pytest.mark.parametrize("via_env", [False, True])
def test_rename_on_moves_the_invoice_to_its_suggested_name(tmp_path: Path, monkeypatch, via_env: bool) -> None:
    if via_env:
        monkeypatch.setattr(inbox_watcher, "AUTO_RENAME_PROCESSED", True)
        scan, processed = _scan(tmp_path, monkeypatch)
    else:
        monkeypatch.setattr(inbox_watcher, "AUTO_RENAME_PROCESSED", False)
        scan, processed = _scan(tmp_path, monkeypatch, auto_rename_files=True)
    row = scan["batch_result"]["summary_rows"][0]
    assert scan["renamed"] == [{"from": "INV_101.txt", "to": row["suggested_filename"]}]
    assert row["suggested_filename"].endswith(".txt")
    names = {p.name for p in processed.iterdir()}
    assert row["suggested_filename"] in names
    assert any(n.endswith("_PO_101.txt") for n in names)
    assert (processed / row["suggested_filename"]).read_text(encoding="utf-8") == INV
