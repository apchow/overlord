"""System #4 step 9c: split-screen review handlers (Edit & Approve, bulk LOW, source view)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import app
import overlord_db
import review_boxes
import review_panel
import storage


@pytest.fixture()
def db(monkeypatch, tmp_path: Path) -> Path:
    path = tmp_path / "screen.db"
    monkeypatch.setenv("OVERLORD_DB_PATH", str(path))
    monkeypatch.setenv("OVERLORD_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(storage, "DB_PATH", path)
    monkeypatch.setattr(overlord_db, "record_review_decision_event", lambda *a, **k: {})
    monkeypatch.setattr(overlord_db, "record_audit_feedback", lambda *a: {})
    storage.init_db(path)
    return path


def _run(db: Path, band: str = "HIGH", score: int = 70, source_file: str = "", **extra) -> int:
    record = {
        "po_id": "PO1", "invoice_id": f"INV-{band}-{score}", "vendor": "Deccan", "status": "FLAGGED",
        "invoice_billed": 1180.0, "vendor_gstin": "27AAPFU0939F1ZV", "invoice_date": "2026-11-22",
        "hsn_codes": "998314", "cgst": 90.0, "sgst": 90.0, "igst": 0.0,
        "risk": {"score": score, "band": band, "reasons": [{"code": "MATH_MISMATCH", "points": 30, "detail": "x"}]},
        "source_file": source_file, **extra,
    }
    return int(storage.insert_audit_run("acme", record, db_path=db)["id"])


def test_panel_loads_fields_rules_badge_and_text_source(db, tmp_path):
    src, _ = review_panel.keep_source_copy("acme", b"TAX INVOICE NO.: INV-1", ".txt")
    rid = _run(db, source_file=src)
    out = app.load_review_panel("acme", rid)
    assert len(out) == app.REVIEW_PANEL_OUTPUT_COUNT
    image, html, badge, rules, gstin, date, hsn, cgst, sgst, igst, title = out
    assert image is None and "INV-1" in html
    assert "ov-sev-high" in badge and "70/100" in badge
    assert "MATH_MISMATCH" in rules
    assert (gstin, date, hsn, cgst, sgst, igst) == ("27AAPFU0939F1ZV", "2026-11-22", "998314", 90.0, 90.0, 0.0)
    assert f"Run {rid}" in title


def test_panel_refuses_a_source_outside_the_review_folder(db, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("do not show", encoding="utf-8")
    rid = _run(db, source_file=str(outside))
    image, html, *_ = app.load_review_panel("acme", rid)
    assert image is None and "do not show" not in html and "outside" in html


def test_edit_and_approve_stores_only_real_changes(db):
    rid = _run(db)
    _, msg = app.submit_edit_and_approve("acme", rid, "fixed tax", "27AAPFU0939F1ZV", "22/11/2026", "998314",
                                         80, 80, 0, False)
    assert "approved with corrections" in msg and "CGST" in msg
    decision = storage.list_review_queue("acme", include_decided=True, db_path=db)[0]["decision"]
    assert decision["decision"] == "approved"
    with sqlite3.connect(db) as conn:
        edits = json.loads(conn.execute("SELECT edits_json FROM review_decisions").fetchone()[0])
    assert set(edits) == {"cgst", "sgst"} and edits["cgst"] == {"from": 90.0, "to": 80.0}


def test_edit_and_approve_rejects_bad_input_and_no_change(db):
    rid = _run(db)
    _, msg = app.submit_edit_and_approve("acme", rid, "", "27AAACD1111F1Z3", "", "", 90, 90, 0, False)
    assert msg.startswith("❌ Not saved")
    _, msg = app.submit_edit_and_approve("acme", rid, "", "27AAPFU0939F1ZV", "2026-11-22", "998314", 90, 90, 0, False)
    assert "No field was changed" in msg
    assert storage.list_review_queue("acme", db_path=db)[0]["decision"] is None


def test_bulk_approve_takes_low_band_only(db):
    low = _run(db, band="LOW", score=10)
    high = _run(db, band="HIGH", score=75)
    _, msg = app.bulk_approve_low_risk("acme", False)
    assert f"{low}" in msg and "1 LOW-risk" in msg
    pending = [r["id"] for r in storage.list_review_queue("acme", db_path=db)]
    assert pending == [high]


def test_app_builds_the_split_screen_only_with_its_setting(tmp_path):
    import os
    import subprocess
    import sys

    probe = (
        "import app, json\n"
        "labels = [getattr(b, 'value', None) for b in app.demo.blocks.values()]\n"
        "print(json.dumps(['Edit & Approve' in labels, 'Approve all LOW risk' in labels]))\n"
    )
    root = Path(__file__).resolve().parents[1]
    results = {}
    for flag in ("0", "1"):
        env = {**os.environ, "OVERLORD_REVIEW_SPLIT_SCREEN": flag, "OVERLORD_LIVE_LLM": "0",
               "OVERLORD_DB_PATH": str(tmp_path / f"build{flag}.db"), "OVERLORD_WORKSPACE_DIR": str(tmp_path / "ws")}
        out = subprocess.run([sys.executable, "-c", probe], cwd=root, env=env, capture_output=True, text=True,
                             timeout=240)
        assert out.returncode == 0, out.stderr[-2000:]
        results[flag] = json.loads(out.stdout.strip().splitlines()[-1])
    assert results == {"0": [False, False], "1": [True, True]}


def test_pdf_source_gets_red_boxes_where_the_rule_points(db, tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    from PIL import Image

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "TAX INVOICE NO.: INV-777", fontsize=12)
    page.insert_text((72, 300), "TOTAL DUE: 1,400.00", fontsize=12)
    data = doc.tobytes()
    doc.close()
    src, _ = review_panel.keep_source_copy("acme", data, ".pdf")
    assert review_boxes.load_words(src), "word positions were not kept beside the PDF"
    rid = _run(db, source_file=src, invoice_id="INV-777")
    with sqlite3.connect(db) as conn:  # point the risk reason at the billed total
        conn.execute("UPDATE audit_runs SET risk_json = ? WHERE id = ?", (json.dumps({
            "score": 70, "band": "HIGH",
            "reasons": [{"code": "MATH_MISMATCH", "points": 30, "detail": "but the document says 1,400.00."}],
        }), rid))
    image, html, *_ = app.load_review_panel("acme", rid)
    assert image and image.endswith(".boxes.png") and "1 place(s) boxed" in html
    with Image.open(image) as img:
        reds = sum(1 for px in img.convert("RGB").getdata() if px == review_boxes.BOX_COLOR)
    assert reds > 100
