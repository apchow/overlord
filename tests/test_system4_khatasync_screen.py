"""System #4 step 11: the KhataSync import box in the Review Queue tab."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import app
import storage


@pytest.fixture()
def db(monkeypatch, tmp_path: Path) -> Path:
    path = tmp_path / "ks_screen.db"
    monkeypatch.setenv("OVERLORD_DB_PATH", str(path))
    monkeypatch.setattr(storage, "DB_PATH", path)
    storage.init_db(path)
    return path


def test_import_handler_fills_the_queue(db, tmp_path):
    export = tmp_path / "khatasync_20261225_101500.json"
    export.write_text(json.dumps([{
        "referenceKey": "INV-77", "vendorName": "Shree Steel", "severity": "DISCREPANCY",
        "discrepancies": [{"field": "rate", "expected": "50", "actual": "55", "impactInr": 590.0}],
        "invoiceTotalInr": 6490.0, "daysRemainingMsmed": 4, "payableInr": 5900.0, "disputedInr": 590.0,
    }]), encoding="utf-8")
    rows, note = app.import_khatasync_export("acme", str(export), False)
    assert "Imported 1" in note and "1 held" in note and "in INR" in note
    assert any("INV-77" in " ".join(str(c) for c in row) for row in rows)


def test_import_handler_reports_a_bad_file(db, tmp_path):
    bad = tmp_path / "x.json"
    bad.write_text("{}", encoding="utf-8")
    _, note = app.import_khatasync_export("acme", str(bad), False)
    assert note.startswith("❌")
    _, note = app.import_khatasync_export("acme", None, False)
    assert note.startswith("⚠️")


def test_import_box_is_built_only_with_its_setting(tmp_path):
    probe = (
        "import app, json\n"
        "labels = [getattr(b, 'value', None) for b in app.demo.blocks.values()]\n"
        "print(json.dumps('Import KhataSync export' in labels))\n"
    )
    root = Path(__file__).resolve().parents[1]
    results = {}
    for flag in ("0", "1"):
        env = {**os.environ, "OVERLORD_KHATASYNC_INTAKE": flag, "OVERLORD_LIVE_LLM": "0",
               "OVERLORD_DB_PATH": str(tmp_path / f"b{flag}.db"), "OVERLORD_WORKSPACE_DIR": str(tmp_path / "ws")}
        out = subprocess.run([sys.executable, "-c", probe], cwd=root, env=env, capture_output=True, text=True,
                             timeout=240)
        assert out.returncode == 0, out.stderr[-2000:]
        results[flag] = json.loads(out.stdout.strip().splitlines()[-1])
    assert results == {"0": False, "1": True}
