"""System #4 step 9b: source copies for the split-screen review are kept only when it is on."""
from __future__ import annotations

from pathlib import Path

import pytest

import batch_runner
import review_panel
import storage
import structured_parser

PO = (
    "PURCHASE ORDER NO.: PO #301\n"
    "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
    "01. Cloud WAF Plan (SAC 998314) ........ ₹1,000.00\n"
    "AUTHORIZED AMOUNT: ₹1,000.00\n"
)
INV = (
    "TAX INVOICE NO.: INV-301 | PO REF: PO #301\n"
    "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
    "INVOICE DATE: 2026-11-22\n"
    "01. Cloud WAF Plan (SAC 998314) ........ ₹1,000.00\n"
    "02. Setup Fee .......................... ₹400.00\n"
    "TOTAL DUE: ₹1,400.00\n"
)


@pytest.mark.parametrize("split_screen", [False, True])
def test_batch_keeps_invoice_copy_only_with_split_screen(tmp_path: Path, monkeypatch, split_screen: bool) -> None:
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    monkeypatch.setenv("OVERLORD_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(review_panel, "REVIEW_SPLIT_SCREEN", split_screen)
    structured_parser.clear_parser_cache()
    db = tmp_path / "batch.db"
    storage.init_db(db_path=db)
    storage.upsert_client("src_client", "Src Client", currency="INR", db_path=db)
    po = tmp_path / "PO_301.txt"
    inv = tmp_path / "INV_301.txt"
    po.write_text(PO, encoding="utf-8")
    inv.write_text(INV, encoding="utf-8")

    batch_runner.run_batch_audit([str(po)], [str(inv)], client_id="src_client", db_path=db)

    row = storage.get_client_ledger("src_client", db_path=db)[0]
    sources = tmp_path / "ws" / "review_sources"
    if not split_screen:
        assert row["source_file"] == "" and row["source_sha256"] == ""
        assert not sources.exists()
    else:
        kept = Path(row["source_file"])
        assert kept.parent == sources / "src_client"
        assert kept.read_text(encoding="utf-8") == INV
        assert row["source_sha256"] and kept.name.startswith(row["source_sha256"][:32])
        assert len(list((sources / "src_client").iterdir())) == 1  # the PO is not kept
