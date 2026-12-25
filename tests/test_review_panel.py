"""System #4 step 9a: review screen logic and Edit & Approve storage (standard library only)."""
from __future__ import annotations

from pathlib import Path

import review_panel
import storage

VALID_GSTIN = "27AAPFU0939F1ZV"


def _run(**over):
    run = {
        "id": 7,
        "po_id": "PO-1",
        "invoice_id": "INV-1",
        "vendor": "Deccan SaaS Labs",
        "invoice_billed": 1180.0,
        "vendor_gstin": "27aaacd1111f1z3",
        "invoice_date": "2026-11-22",
        "hsn_codes": "998314",
        "cgst": 0.0,
        "sgst": 0.0,
        "igst": 180.0,
        "risk_score": 55,
        "risk_band": "HIGH",
        "risk": {
            "score": 55,
            "band": "HIGH",
            "reasons": [
                {"source": "gst", "code": "GSTIN_CHECKSUM", "points": 30, "detail": "Vendor GSTIN fails checksum"},
                {"source": "policy", "code": "RULE-9", "points": 25, "detail": "Over PO"},
            ],
        },
        "violations": [{"rule_id": "RULE-9", "rule_name": "Over PO"}, {"rule_id": "RULE-2", "rule_name": "Late"}],
    }
    run.update(over)
    return run


def test_review_detail_fields_rules_and_badge() -> None:
    detail = review_panel.review_detail(_run())
    assert detail["fields"]["vendor_gstin"] == "27AAACD1111F1Z3"
    assert detail["fields"]["igst"] == 180.0
    codes = [r["code"] for r in detail["rules"]]
    assert codes == ["GSTIN_CHECKSUM", "RULE-9", "RULE-2"]  # RULE-9 not listed twice
    assert "ov-sev-high" in detail["badge_html"] and "55/100" in detail["badge_html"]
    md = review_panel.rules_markdown(detail["rules"])
    assert "**GSTIN_CHECKSUM** (+30)" in md and "**RULE-2**: Late" in md


def test_unscored_badge_and_empty_rules() -> None:
    assert "UNSCORED" in review_panel.severity_badge_html("", None)
    assert review_panel.rules_markdown([]) == "No rules triggered."


def test_clean_edits_keeps_only_real_changes() -> None:
    original = review_panel.current_fields(_run())
    changes, errors = review_panel.clean_edits(
        original,
        {
            "vendor_gstin": VALID_GSTIN.lower(),
            "invoice_date": "22/11/2026",  # same date, other format: not a change
            "hsn_codes": "998314, 998315",
            "igst": "180",  # unchanged
            "cgst": "0",
        },
    )
    assert errors == []
    assert changes == {
        "vendor_gstin": {"from": "27AAACD1111F1Z3", "to": VALID_GSTIN},
        "hsn_codes": {"from": "998314", "to": "998314; 998315"},
    }


def test_clean_edits_rejects_bad_values() -> None:
    original = review_panel.current_fields(_run())
    changes, errors = review_panel.clean_edits(
        original,
        {"vendor_gstin": "27AAACD1111F1Z4", "invoice_date": "soon", "hsn_codes": "12", "igst": "-5", "sgst": "x"},
    )
    assert changes == {}
    assert len(errors) == 5


def test_bulk_approve_only_pending_low() -> None:
    queue = [
        {"id": 1, "risk_band": "LOW", "decision": None},
        {"id": 2, "risk_band": "LOW", "decision": {"decision": "approved"}},
        {"id": 3, "risk_band": "MEDIUM", "decision": None},
        {"id": 4, "risk_band": "", "risk": {"band": "LOW"}, "decision": None},
        {"id": 5, "risk_band": "", "decision": None},
    ]
    assert review_panel.bulk_approvable_ids(queue) == [1, 4]


def test_edit_and_approve_is_stored_with_the_decision(tmp_path: Path) -> None:
    db = tmp_path / "review.db"
    storage.init_db(db_path=db)
    run = storage.insert_audit_run(
        "acme",
        {
            "po_id": "PO-1", "invoice_id": "INV-1", "vendor": "V", "status": "FLAGGED",
            "vendor_gstin": "27AAACD1111F1Z3", "igst": 180.0, "invoice_date": "2026-11-22",
            "risk": {"score": 55, "band": "HIGH", "reasons": []},
        },
        db_path=db,
    )
    run_id = int(run["id"])
    fetched = storage.get_audit_run("acme", run_id, db_path=db)
    assert fetched is not None and fetched["risk_band"] == "HIGH"
    assert storage.get_audit_run("other_client", run_id, db_path=db) is None

    edits = {"vendor_gstin": {"from": "27AAACD1111F1Z3", "to": VALID_GSTIN}}
    saved = storage.record_review_decision("acme", run_id, "approved", "fixed GSTIN", reviewer="t", db_path=db, edits=edits)
    assert saved["edits"] == edits
    plain = storage.record_review_decision("acme", run_id, "rejected", db_path=db)
    assert plain["edits"] == {}
    # The audit run itself keeps what the audit recorded.
    assert storage.get_audit_run("acme", run_id, db_path=db)["vendor_gstin"] == "27AAACD1111F1Z3"


def test_keep_source_copy_is_named_by_hash_and_stored_once(tmp_path: Path) -> None:
    path1, sha1 = review_panel.keep_source_copy("acme", b"%PDF-1.4 demo", ".PDF", root=tmp_path)
    path2, sha2 = review_panel.keep_source_copy("acme", b"%PDF-1.4 demo", ".pdf", root=tmp_path)
    assert path1 == path2 and sha1 == sha2
    assert Path(path1).parent == tmp_path / "acme"
    assert Path(path1).name == f"{sha1[:32]}.pdf"
    odd, _ = review_panel.keep_source_copy("../x y", b"data", ".exe", root=tmp_path)
    assert Path(odd).parent.parent == tmp_path and Path(odd).suffix == ".bin"


def test_source_file_round_trips_through_storage(tmp_path: Path) -> None:
    db = tmp_path / "src.db"
    run = storage.insert_audit_run(
        "acme",
        {"po_id": "P", "invoice_id": "I", "status": "FLAGGED", "source_file": "/x/a.pdf", "source_sha256": "ab"},
        db_path=db,
    )
    row = storage.get_audit_run("acme", int(run["id"]), db_path=db)
    assert row["source_file"] == "/x/a.pdf" and row["source_sha256"] == "ab"
    assert storage.get_client_ledger("acme", db_path=db)[0]["source_file"] == "/x/a.pdf"
