from __future__ import annotations

from pathlib import Path

import pytest

import overlord_db
import storage


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "rq.db"
    storage.init_db(path)
    return path


def _run(db: Path, client: str, po: str, inv: str, status: str, violations=None, mode="3-Way Match") -> int:
    return storage.insert_audit_run(
        client,
        {"po_id": po, "invoice_id": inv, "vendor": "V", "audit_mode": mode, "po_authorized": 500.0,
         "invoice_billed": 600.0, "variance": 100.0, "recovered": 100.0, "status": status,
         "violations": violations or []},
        db_path=db,
    )["id"]


def test_only_held_runs_are_queued_and_settlements_are_excluded(db):
    held = _run(db, "acme", "PO1", "INV1", "FLAGGED")
    _run(db, "acme", "PO2", "INV2", "CLEARED")
    policy_only = _run(db, "acme", "PO3", "INV3", "CLEARED", violations=[{"rule_id": "POL-009"}])
    _run(db, "acme", "PO1", "INV1", "UPI Settlement", mode="UPI Settlement")
    ids = {r["id"] for r in storage.list_review_queue("acme", db_path=db)}
    assert held in ids and policy_only in ids and len(ids) == 2


def test_reaudit_supersedes_older_run_for_the_same_pair(db):
    _run(db, "acme", "PO1", "INV1", "FLAGGED")
    newer = _run(db, "acme", "PO1", "INV1", "FLAGGED")
    queue = storage.list_review_queue("acme", db_path=db)
    assert [r["id"] for r in queue] == [newer]


def test_decision_removes_from_pending_but_stays_in_history(db):
    rid = _run(db, "acme", "PO1", "INV1", "FLAGGED")
    saved = storage.record_review_decision("acme", rid, "Approved", "vendor confirmed credit", "alice", db_path=db)
    assert saved["decision"] == "approved"
    assert storage.list_review_queue("acme", db_path=db) == []
    history = storage.list_review_queue("acme", include_decided=True, db_path=db)
    assert history[0]["decision"]["decision"] == "approved"
    # a later decision wins
    storage.record_review_decision("acme", rid, "rejected", db_path=db)
    assert storage.list_review_queue("acme", include_decided=True, db_path=db)[0]["decision"]["decision"] == "rejected"


def test_queue_and_decisions_are_scoped_per_client(db):
    rid = _run(db, "acme", "PO1", "INV1", "FLAGGED")
    _run(db, "globex", "PO9", "INV9", "FLAGGED")
    assert [r["po_id"] for r in storage.list_review_queue("globex", db_path=db)] == ["PO9"]
    with pytest.raises(ValueError):
        storage.record_review_decision("globex", rid, "approved", db_path=db)  # acme's run


def test_invalid_decision_is_rejected(db):
    rid = _run(db, "acme", "PO1", "INV1", "FLAGGED")
    with pytest.raises(ValueError):
        storage.record_review_decision("acme", rid, "maybe", db_path=db)


def test_decision_feeds_reviewer_feedback_loop(monkeypatch, tmp_path):
    import app

    path = tmp_path / "loop.db"
    monkeypatch.setenv("OVERLORD_DB_PATH", str(path))
    monkeypatch.setattr(storage, "DB_PATH", path)
    storage.init_db(path)
    rid = _run(path, "acme", "PO1", "INV1", "FLAGGED", violations=[{"rule_id": "POL-001"}])
    storage.link_run_audit_uid("acme", rid, "uid-123", db_path=path)
    seen: list[tuple] = []
    monkeypatch.setattr(overlord_db, "record_audit_feedback", lambda *a: seen.append(a) or {})

    _, msg = app.submit_review_decision("acme", rid, "Approved", "fine", False)
    assert "approved for payment" in msg
    assert seen == [("uid-123", "POL-001", "false_positive", "fine")]

    rid2 = _run(path, "acme", "PO2", "INV2", "FLAGGED", violations=[{"rule_id": "POL-002"}])
    storage.link_run_audit_uid("acme", rid2, "uid-456", db_path=path)
    app.submit_review_decision("acme", rid2, "Rejected", "", False)
    assert seen[-1][2] == "confirmed"


def test_submit_with_bad_run_number_is_a_message_not_a_crash(monkeypatch, tmp_path):
    import app

    path = tmp_path / "bad.db"
    monkeypatch.setenv("OVERLORD_DB_PATH", str(path))
    monkeypatch.setattr(storage, "DB_PATH", path)
    storage.init_db(path)
    _, msg = app.submit_review_decision("acme", None, "Approved", "", False)
    assert "Run" in msg
    _, msg = app.submit_review_decision("acme", 99999, "Approved", "", False)
    assert "does not exist" in msg
