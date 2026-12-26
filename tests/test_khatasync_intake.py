"""System #4 step 11: KhataSync reconciliation export -> review queue (standard library only)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import khatasync_intake
import storage


def _rec(**over):
    base = {
        "referenceKey": "INV-501", "vendorName": "Shree Steel", "severity": "DISCREPANCY",
        "discrepancies": [{"field": "quantity", "expected": "100", "actual": "120", "impactInr": 2360.0}],
        "invoiceTotalInr": 14160.0, "daysElapsed": 50, "daysRemainingMsmed": -5,
        "estimatedStatutoryInterestInr": 120.5, "direction": "PURCHASE", "invoiceDateIso": "2026-11-01",
        "payByIso": "2026-12-20", "isPaid": False, "statuteApplies": True,
        "payableInr": 11800.0, "disputedInr": 2360.0,
    }
    base.update(over)
    return base


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "ks.db"
    storage.init_db(path)
    return path


def test_setting_is_off_by_default():
    assert khatasync_intake.KHATASYNC_INTAKE is False


def test_discrepancy_and_overdue_become_a_held_run(db):
    result = khatasync_intake.import_export(json.dumps([_rec()]).encode(), "acme", db_path=db)
    assert (result["imported"], result["held"], result["cleared"]) == (1, 1, 0)
    queue = storage.list_review_queue("acme", db_path=db)
    assert len(queue) == 1
    run = queue[0]
    assert run["audit_mode"] == "KhataSync import" and run["status"] == "FLAGGED"
    assert run["invoice_billed"] == 14160.0 and run["po_authorized"] == 11800.0 and run["variance"] == 2360.0
    codes = {v["rule_id"] for v in run["violations"]}
    assert codes == {"KHATASYNC_DISCREPANCY", "MSMED_OVERDUE"}
    assert run["risk_band"] in {"HIGH", "CRITICAL"} and run["risk_score"] >= 50
    assert storage.list_review_queue("other", db_path=db) == []


def test_clean_matched_bill_is_cleared_and_stays_out_of_the_queue(db):
    rec = _rec(severity="MATCHED", discrepancies=[], daysRemainingMsmed=10, payableInr=14160.0, disputedInr=0.0)
    result = khatasync_intake.import_export(json.dumps([rec]).encode(), "acme", db_path=db)
    assert (result["held"], result["cleared"]) == (0, 1)
    assert storage.list_review_queue("acme", db_path=db) == []
    run = storage.get_client_ledger("acme", db_path=db)[0]
    assert run["status"] == "CLEARED" and run["risk_band"] == "LOW"


def test_paid_or_exempt_bills_are_not_overdue():
    assert khatasync_intake.findings_for(_rec(discrepancies=[], isPaid=True)) == []
    assert khatasync_intake.findings_for(_rec(discrepancies=[], statuteApplies=False)) == []


def test_warning_without_discrepancy_still_holds():
    run = khatasync_intake.record_to_run(_rec(severity="WARNING", discrepancies=[], daysRemainingMsmed=3))
    assert run["status"] == "FLAGGED" and run["violations"][0]["rule_id"] == "KHATASYNC_WARNING"


def test_bad_records_are_skipped_and_named(db):
    payload = [_rec(), {"vendorName": "x"}, _rec(referenceKey="INV-9", severity="ODD"), "junk",
               _rec(referenceKey="INV-10", invoiceTotalInr="abc")]
    result = khatasync_intake.import_export(json.dumps(payload).encode(), "acme", db_path=db)
    assert result["imported"] == 1
    reasons = {s["file"]: s["reason"] for s in result["skipped"]}
    assert reasons["record 2"].startswith("missing") and reasons["record 4"] == "not an object"
    assert "unknown severity" in reasons["INV-9"] and "not a number" in reasons["INV-10"]


@pytest.mark.parametrize("data", [b"not json", b'{"a": 1}', b"[]"])
def test_not_an_export_raises_before_storing(db, data):
    with pytest.raises(ValueError):
        khatasync_intake.import_export(data, "acme", db_path=db)
    assert storage.get_client_ledger("acme", db_path=db) == []


def test_reads_a_file_written_by_the_companion(db, tmp_path):
    path = tmp_path / "khatasync_20261225_101500.json"
    path.write_text(json.dumps([_rec(), _rec(referenceKey="INV-502")], indent=2), encoding="utf-8")
    result = khatasync_intake.import_export(path, "acme", db_path=db)
    assert result["imported"] == 2 and len(result["run_ids"]) == 2


def test_size_limit(db, monkeypatch):
    monkeypatch.setattr(khatasync_intake, "MAX_EXPORT_BYTES", 10)
    with pytest.raises(ValueError, match="limit"):
        khatasync_intake.import_export(json.dumps([_rec()]).encode(), "acme", db_path=db)
