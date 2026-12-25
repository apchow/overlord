"""System #4 step 8a: ZIP intake limits and the list of skipped files."""
from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import batch_runner


def _read_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8", errors="ignore")


PO_TEXT = "PURCHASE ORDER NO: PO-7781\nMAXIMUM AUTHORIZED AMOUNT: 1000.00\n"
INV_TEXT = "TAX INVOICE\nINVOICE NO: INV-55\nPO REF: PO-7781\nGRAND TOTAL: 1000.00\n"


def _make_zip(path: Path, members: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def test_zip_members_load_with_hash_and_source(tmp_path: Path) -> None:
    bundle = _make_zip(
        tmp_path / "bundle.zip",
        {"po_7781.txt": PO_TEXT.encode(), "inv_7781.txt": INV_TEXT.encode()},
    )
    skipped: list[dict[str, str]] = []
    docs = batch_runner._expand_uploads_to_docs(
        [str(bundle)], "unknown", _read_text, tmp_path, skipped=skipped
    )
    assert skipped == []
    by_name = {d.filename: d for d in docs}
    assert by_name["po_7781.txt"].kind == "po"
    assert by_name["inv_7781.txt"].kind == "invoice"
    assert by_name["inv_7781.txt"].sha256 == hashlib.sha256(INV_TEXT.encode()).hexdigest()
    assert by_name["inv_7781.txt"].source_path == str(bundle)
    assert by_name["inv_7781.txt"].archive_member == "inv_7781.txt"


def test_os_junk_is_skipped_quietly_and_other_files_are_listed(tmp_path: Path) -> None:
    bundle = _make_zip(
        tmp_path / "mac.zip",
        {
            "inv_1.txt": INV_TEXT.encode(),
            "__MACOSX/._inv_1.txt": b"\x00\x05\x16\x07junk",
            "._inv_1.txt": b"\x00junk",
            "notes.docx": b"not supported",
            "inner.zip": b"PK",
            "../escape.txt": b"bad",
        },
    )
    skipped: list[dict[str, str]] = []
    docs = batch_runner._expand_uploads_to_docs(
        [str(bundle)], "unknown", _read_text, tmp_path, skipped=skipped
    )
    assert [d.filename for d in docs] == ["inv_1.txt"]
    reasons = {note["file"]: note["reason"] for note in skipped}
    assert "mac.zip/notes.docx" in reasons
    assert "ZIP inside a ZIP" in reasons["mac.zip/inner.zip"]
    assert "unsafe path" in reasons["mac.zip/../escape.txt"]
    assert not any("MACOSX" in name or "/._" in name for name in reasons)


def test_member_over_size_limit_is_skipped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(batch_runner, "ZIP_MAX_MEMBER_BYTES", 64)
    bundle = _make_zip(
        tmp_path / "big.zip",
        {"inv_small.txt": b"INVOICE NO: 1", "inv_big.txt": b"X" * 500},
    )
    skipped: list[dict[str, str]] = []
    docs = batch_runner._expand_uploads_to_docs(
        [str(bundle)], "invoice", _read_text, tmp_path, skipped=skipped
    )
    assert [d.filename for d in docs] == ["inv_small.txt"]
    assert skipped == [{"file": "big.zip/inv_big.txt", "reason": "larger than the per-file limit"}]


def test_member_count_limit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(batch_runner, "ZIP_MAX_MEMBERS", 2)
    bundle = _make_zip(
        tmp_path / "many.zip",
        {f"inv_{i}.txt": f"INVOICE NO: {i}".encode() for i in range(5)},
    )
    skipped: list[dict[str, str]] = []
    docs = batch_runner._expand_uploads_to_docs(
        [str(bundle)], "invoice", _read_text, tmp_path, skipped=skipped
    )
    assert len(docs) == 2
    assert skipped and "3 more file(s)" in skipped[0]["reason"]


def test_broken_zip_and_unsupported_loose_file_are_listed(tmp_path: Path) -> None:
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"this is not a zip")
    sheet = tmp_path / "rates.xlsx"
    sheet.write_bytes(b"x")
    loose = tmp_path / "inv_9.txt"
    loose.write_text(INV_TEXT, encoding="utf-8")
    skipped: list[dict[str, str]] = []
    docs = batch_runner._expand_uploads_to_docs(
        [str(broken), str(sheet), str(loose)], "unknown", _read_text, tmp_path, skipped=skipped
    )
    assert [d.filename for d in docs] == ["inv_9.txt"]
    assert docs[0].source_path == str(loose) and docs[0].archive_member == ""
    files = {note["file"] for note in skipped}
    assert files == {"broken.zip", "rates.xlsx"}


def test_skipped_files_render_as_markdown_only_when_present() -> None:
    assert batch_runner.render_intake_skipped_md({"intake_skipped": []}) == ""
    assert batch_runner.render_intake_skipped_md(None) == ""
    md = batch_runner.render_intake_skipped_md(
        {"intake_skipped": [{"file": "a.zip/x.docx", "reason": "unsupported type .docx"}]}
    )
    assert md.startswith("**Not audited (1 file(s)):**")
    assert "`a.zip/x.docx`: unsupported type .docx" in md
