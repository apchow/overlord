"""Multi-client SQLite persistence for Project Overlord Commercial MVP (Sprint 1).

Stores client profiles, per-client policy rulesets, and isolated per-client audit
histories in ``workspace/overlord.db`` using Python's built-in ``sqlite3`` module.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from policy_engine import load_policies, validate_policy_config

DEFAULT_CLIENT_ID = "default_demo"
DEFAULT_CLIENT_NAME = "Default Demo Workspace"
DB_PATH = Path(
    os.environ.get(
        "OVERLORD_DB_PATH",
        Path(os.environ.get("OVERLORD_WORKSPACE_DIR") or Path(__file__).resolve().parent / "workspace")
        / "overlord.db",
    )
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None and str(db_path).strip():
        return Path(db_path)
    env_override = os.environ.get("OVERLORD_DB_PATH", "").strip()
    if env_override:
        return Path(env_override)
    return Path(DB_PATH)


def normalize_client_id(raw_value: str) -> str:
    """Normalize a client identifier or display name into a safe slug."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (raw_value or "").strip().lower()).strip("_-")
    return cleaned or DEFAULT_CLIENT_ID


def _connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    target = _resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _seed_rules_from_disk() -> dict[str, Any]:
    """Read baseline policy config from policies.json without circular imports."""
    loaded = load_policies()
    if isinstance(loaded, dict) and loaded.get("rules"):
        return validate_policy_config(loaded)
    return validate_policy_config({"version": 1, "rules": []})


def init_db(db_path: str | Path | None = None) -> Path:
    """Create multi-client tables and ensure the default demo workspace exists."""
    target = _resolve_db_path(db_path)
    with _connect(target) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS clients (
                client_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                currency TEXT DEFAULT 'USD',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS client_policies (
                client_id TEXT PRIMARY KEY,
                policies_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                po_id TEXT,
                invoice_id TEXT,
                vendor TEXT,
                audit_mode TEXT,
                po_authorized REAL DEFAULT 0.0,
                invoice_billed REAL DEFAULT 0.0,
                variance REAL DEFAULT 0.0,
                recovered REAL DEFAULT 0.0,
                status TEXT,
                violations_json TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_audit_runs_client_id
                ON audit_runs(client_id, id DESC);

            CREATE TABLE IF NOT EXISTS watcher_configs (
                client_id TEXT PRIMARY KEY,
                source_type TEXT DEFAULT 'folder',
                watch_path TEXT DEFAULT '',
                drive_folder_id TEXT DEFAULT '',
                gmail_subject_filter TEXT DEFAULT 'INVOICE OR PO',
                poll_interval_s INTEGER DEFAULT 30,
                enabled INTEGER DEFAULT 0,
                last_run_at TEXT DEFAULT '',
                last_status TEXT DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS review_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id TEXT NOT NULL,
                audit_run_id INTEGER NOT NULL,
                decision TEXT NOT NULL,
                note TEXT DEFAULT '',
                reviewer TEXT DEFAULT '',
                decided_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_review_decisions_run
                ON review_decisions(client_id, audit_run_id, id DESC);

            CREATE TABLE IF NOT EXISTS watcher_seen_items (
                client_id TEXT NOT NULL,
                source_type TEXT NOT NULL,
                external_id TEXT NOT NULL,
                filename TEXT DEFAULT '',
                seen_at TEXT NOT NULL,
                PRIMARY KEY (client_id, source_type, external_id)
            );
            """
        )
        # Safe additive schema migration for existing Sprint 1/2 SQLite databases
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(audit_runs)").fetchall()
        }
        for col_name, col_def in (
            ("vendor_gstin", "TEXT DEFAULT ''"),
            ("hsn_codes", "TEXT DEFAULT ''"),
            ("cgst", "REAL DEFAULT 0.0"),
            ("sgst", "REAL DEFAULT 0.0"),
            ("igst", "REAL DEFAULT 0.0"),
            ("audit_uid", "TEXT DEFAULT ''"),
            # System #4: invoice date for the duplicate check, and the reviewer-facing risk score.
            ("invoice_date", "TEXT DEFAULT ''"),
            ("risk_score", "INTEGER"),
            ("risk_band", "TEXT DEFAULT ''"),
            ("risk_json", "TEXT DEFAULT ''"),
            # System #4 step 9b: the kept copy of the invoice the reviewer sees (split screen only).
            ("source_file", "TEXT DEFAULT ''"),
            ("source_sha256", "TEXT DEFAULT ''"),
        ):
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE audit_runs ADD COLUMN {col_name} {col_def}")
        # System #4 step 9a: fields a reviewer corrected with Edit & Approve, as JSON.
        decision_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(review_decisions)").fetchall()
        }
        if "edits_json" not in decision_cols:
            conn.execute("ALTER TABLE review_decisions ADD COLUMN edits_json TEXT DEFAULT ''")
        now = _utc_now()
        conn.execute(
            """
            INSERT OR IGNORE INTO clients (client_id, name, currency, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (DEFAULT_CLIENT_ID, DEFAULT_CLIENT_NAME, "USD", now),
        )
        existing_pol = conn.execute(
            "SELECT 1 FROM client_policies WHERE client_id = ?",
            (DEFAULT_CLIENT_ID,),
        ).fetchone()
        if existing_pol is None:
            baseline = _seed_rules_from_disk()
            conn.execute(
                """
                INSERT INTO client_policies (client_id, policies_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (DEFAULT_CLIENT_ID, json.dumps(baseline, ensure_ascii=False), now),
            )
    return target


def list_clients(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return registered client workspaces with default_demo listed first."""
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT client_id, name, currency, created_at
            FROM clients
            ORDER BY CASE WHEN client_id = ? THEN 0 ELSE 1 END, LOWER(name), client_id
            """,
            (DEFAULT_CLIENT_ID,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_client(client_id: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT client_id, name, currency, created_at FROM clients WHERE client_id = ?",
            (cid,),
        ).fetchone()
    return dict(row) if row is not None else None


def upsert_client(
    client_id: str,
    name: str,
    currency: str = "USD",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create or update a client profile and seed baseline policies if absent."""
    init_db(db_path)
    cid = normalize_client_id(client_id or name)
    clean_name = (name or cid).strip() or cid
    clean_currency = (currency or "USD").strip().upper() or "USD"
    now = _utc_now()
    with _connect(db_path) as conn:
        existing = conn.execute(
            "SELECT created_at FROM clients WHERE client_id = ?",
            (cid,),
        ).fetchone()
        created_at = existing["created_at"] if existing is not None else now
        conn.execute(
            """
            INSERT INTO clients (client_id, name, currency, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(client_id) DO UPDATE SET
                name = excluded.name,
                currency = excluded.currency
            """,
            (cid, clean_name, clean_currency, created_at),
        )
        has_pol = conn.execute(
            "SELECT 1 FROM client_policies WHERE client_id = ?",
            (cid,),
        ).fetchone()
        if has_pol is None:
            baseline = _seed_rules_from_disk()
            conn.execute(
                """
                INSERT INTO client_policies (client_id, policies_json, updated_at)
                VALUES (?, ?, ?)
                """,
                (cid, json.dumps(baseline, ensure_ascii=False), now),
            )
    return {
        "client_id": cid,
        "name": clean_name,
        "currency": clean_currency,
        "created_at": created_at,
    }


def get_client_policies(
    client_id: str = DEFAULT_CLIENT_ID,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load and validate the policy config scoped to client_id (seeding from policies.json if empty)."""
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT policies_json FROM client_policies WHERE client_id = ?",
            (cid,),
        ).fetchone()
        if row is not None:
            try:
                parsed = json.loads(row["policies_json"])
                return validate_policy_config(parsed)
            except Exception:
                pass
        baseline = _seed_rules_from_disk()
        now = _utc_now()
        conn.execute(
            """
            INSERT OR IGNORE INTO clients (client_id, name, currency, created_at)
            VALUES (?, ?, 'USD', ?)
            """,
            (cid, cid if cid != DEFAULT_CLIENT_ID else DEFAULT_CLIENT_NAME, now),
        )
        conn.execute(
            """
            INSERT INTO client_policies (client_id, policies_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(client_id) DO UPDATE SET
                policies_json = excluded.policies_json,
                updated_at = excluded.updated_at
            """,
            (cid, json.dumps(baseline, ensure_ascii=False), now),
        )
        return baseline


def save_client_policies(
    client_id: str,
    policies: dict[str, Any] | list[dict[str, Any]],
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and persist a client-scoped policy config without touching other clients."""
    init_db(db_path)
    cid = normalize_client_id(client_id)
    valid = validate_policy_config(policies)
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO clients (client_id, name, currency, created_at)
            VALUES (?, ?, 'USD', ?)
            """,
            (cid, cid if cid != DEFAULT_CLIENT_ID else DEFAULT_CLIENT_NAME, now),
        )
        conn.execute(
            """
            INSERT INTO client_policies (client_id, policies_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(client_id) DO UPDATE SET
                policies_json = excluded.policies_json,
                updated_at = excluded.updated_at
            """,
            (cid, json.dumps(valid, ensure_ascii=False), now),
        )
    return valid


def insert_audit_run(
    client_id: str,
    record: dict[str, Any],
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Insert a completed single or batch audit run under a specific client_id."""
    init_db(db_path)
    cid = normalize_client_id(client_id)
    timestamp = str(record.get("timestamp") or _utc_now())
    po_id = str(record.get("po_id") or "")
    invoice_id = str(record.get("invoice_id") or "")
    vendor = str(record.get("vendor") or "")
    audit_mode = str(record.get("audit_mode") or "3-Way Match")
    po_authorized = float(record.get("po_authorized", 0.0) or 0.0)
    invoice_billed = float(record.get("invoice_billed", 0.0) or 0.0)
    variance = float(record.get("variance", 0.0) or 0.0)
    recovered = float(record.get("recovered", 0.0) or 0.0)
    status = str(record.get("status") or "UNKNOWN")
    violations = record.get("violations")
    if violations is None:
        violations = record.get("policy_violations") or []
    violations_json = json.dumps(violations, ensure_ascii=False, default=str)
    vendor_gstin = str(record.get("vendor_gstin") or record.get("gstin") or "").strip().upper()
    raw_hsn = record.get("hsn_codes") or []
    hsn_codes = "; ".join(str(x) for x in raw_hsn) if isinstance(raw_hsn, (list, tuple)) else str(raw_hsn)
    cgst = float(record.get("cgst", 0.0) or 0.0)
    sgst = float(record.get("sgst", 0.0) or 0.0)
    igst = float(record.get("igst", 0.0) or 0.0)
    invoice_date = str(record.get("invoice_date") or "")
    risk = record.get("risk") if isinstance(record.get("risk"), dict) else {}
    risk_score = int(risk["score"]) if isinstance(risk.get("score"), (int, float)) else None
    risk_band = str(risk.get("band") or "")
    risk_json = json.dumps(risk, ensure_ascii=False, default=str) if risk else ""
    source_file = str(record.get("source_file") or "")
    source_sha256 = str(record.get("source_sha256") or "")

    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO clients (client_id, name, currency, created_at)
            VALUES (?, ?, 'USD', ?)
            """,
            (cid, cid if cid != DEFAULT_CLIENT_ID else DEFAULT_CLIENT_NAME, timestamp),
        )
        cur = conn.execute(
            """
            INSERT INTO audit_runs (
                client_id, timestamp, po_id, invoice_id, vendor, audit_mode,
                po_authorized, invoice_billed, variance, recovered, status, violations_json,
                vendor_gstin, hsn_codes, cgst, sgst, igst,
                invoice_date, risk_score, risk_band, risk_json, source_file, source_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid,
                timestamp,
                po_id,
                invoice_id,
                vendor,
                audit_mode,
                po_authorized,
                invoice_billed,
                variance,
                recovered,
                status,
                violations_json,
                vendor_gstin,
                hsn_codes,
                cgst,
                sgst,
                igst,
                invoice_date,
                risk_score,
                risk_band,
                risk_json,
                source_file,
                source_sha256,
            ),
        )
        run_id = cur.lastrowid

    return {
        "id": run_id,
        "client_id": cid,
        "timestamp": timestamp,
        "po_id": po_id,
        "invoice_id": invoice_id,
        "vendor": vendor,
        "audit_mode": audit_mode,
        "po_authorized": po_authorized,
        "invoice_billed": invoice_billed,
        "variance": variance,
        "recovered": recovered,
        "status": status,
        "violations": violations,
        "vendor_gstin": vendor_gstin,
        "hsn_codes": hsn_codes,
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
        "invoice_date": invoice_date,
        "risk_score": risk_score,
        "risk_band": risk_band,
        "risk": risk,
        "source_file": source_file,
        "source_sha256": source_sha256,
    }


def get_client_ledger(
    client_id: str = DEFAULT_CLIENT_ID,
    limit: int = 100,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return recent audit runs scoped strictly to client_id."""
    init_db(db_path)
    cid = normalize_client_id(client_id)
    capped_limit = max(1, min(int(limit), 500))
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, client_id, timestamp, po_id, invoice_id, vendor, audit_mode,
                   po_authorized, invoice_billed, variance, recovered, status, violations_json,
                   vendor_gstin, hsn_codes, cgst, sgst, igst,
                   invoice_date, risk_score, risk_band, risk_json, audit_uid,
                   source_file, source_sha256
            FROM audit_runs
            WHERE client_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (cid, capped_limit),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["violations"] = json.loads(item.pop("violations_json") or "[]")
        except Exception:
            item["violations"] = []
        try:
            item["risk"] = json.loads(item.pop("risk_json") or "{}")
        except Exception:
            item["risk"] = {}
        results.append(item)
    return results


def upsert_watcher_config(
    client_id: str,
    *,
    source_type: str = "folder",
    watch_path: str = "",
    drive_folder_id: str = "",
    gmail_subject_filter: str = "INVOICE OR PO",
    poll_interval_s: int = 30,
    enabled: bool = False,
    last_run_at: str | None = None,
    last_status: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create or update automated inbox/Drive watch settings for a client workspace."""
    init_db(db_path)
    cid = normalize_client_id(client_id)
    now = _utc_now()
    existing = get_watcher_config(cid, db_path=db_path) or {}
    run_at = last_run_at if last_run_at is not None else str(existing.get("last_run_at") or "")
    status_str = last_status if last_status is not None else str(existing.get("last_status") or "")
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO watcher_configs (
                client_id, source_type, watch_path, drive_folder_id,
                gmail_subject_filter, poll_interval_s, enabled,
                last_run_at, last_status, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(client_id) DO UPDATE SET
                source_type = excluded.source_type,
                watch_path = excluded.watch_path,
                drive_folder_id = excluded.drive_folder_id,
                gmail_subject_filter = excluded.gmail_subject_filter,
                poll_interval_s = excluded.poll_interval_s,
                enabled = excluded.enabled,
                last_run_at = excluded.last_run_at,
                last_status = excluded.last_status,
                updated_at = excluded.updated_at
            """,
            (
                cid,
                (source_type or "folder").strip().lower(),
                str(watch_path or "").strip(),
                str(drive_folder_id or "").strip(),
                str(gmail_subject_filter or "INVOICE OR PO").strip(),
                max(5, int(poll_interval_s or 30)),
                1 if enabled else 0,
                run_at,
                status_str,
                now,
            ),
        )
    return get_watcher_config(cid, db_path=db_path) or {}


def get_watcher_config(
    client_id: str,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM watcher_configs WHERE client_id = ?",
            (cid,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["enabled"] = bool(item.get("enabled"))
    return item


def list_watcher_configs(
    *,
    enabled_only: bool = False,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    init_db(db_path)
    query = "SELECT * FROM watcher_configs"
    if enabled_only:
        query += " WHERE enabled = 1"
    query += " ORDER BY client_id"
    with _connect(db_path) as conn:
        rows = conn.execute(query).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["enabled"] = bool(item.get("enabled"))
        out.append(item)
    return out


def has_watcher_seen_item(
    client_id: str,
    source_type: str,
    external_id: str,
    db_path: str | Path | None = None,
) -> bool:
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM watcher_seen_items WHERE client_id = ? AND source_type = ? AND external_id = ?",
            (cid, source_type, str(external_id)),
        ).fetchone()
    return row is not None


def mark_watcher_seen_item(
    client_id: str,
    source_type: str,
    external_id: str,
    filename: str = "",
    db_path: str | Path | None = None,
) -> None:
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO watcher_seen_items (client_id, source_type, external_id, filename, seen_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (cid, source_type, str(external_id), str(filename), _utc_now()),
        )


# ---------------------------------------------------------------------------
# Review queue: held invoices awaiting a human approve / reject decision
# ---------------------------------------------------------------------------

REVIEW_DECISIONS = ("approved", "rejected")


def link_run_audit_uid(client_id: str, run_id: int, audit_uid: str, db_path: str | Path | None = None) -> None:
    """Remember the global (hash-chained ledger) audit id for a client-scoped run."""
    if not audit_uid:
        return
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE audit_runs SET audit_uid = ? WHERE id = ? AND client_id = ?",
            (str(audit_uid), int(run_id), normalize_client_id(client_id)),
        )


def _is_held(run: dict[str, Any]) -> bool:
    if str(run.get("audit_mode", "")).strip().lower() == "upi settlement":
        return False
    return str(run.get("status", "")).strip().upper() == "FLAGGED" or bool(run.get("violations"))


def list_review_queue(
    client_id: str = DEFAULT_CLIENT_ID,
    include_decided: bool = False,
    limit: int = 200,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Held invoices for one client, newest first.

    Re-auditing the same PO/invoice pair supersedes the older run, so only the latest run per
    pair is listed. Each row carries its latest decision (or None while still pending).
    """
    cid = normalize_client_id(client_id)
    runs = get_client_ledger(cid, limit=500, db_path=db_path)
    with _connect(db_path) as conn:
        decided = {
            row["audit_run_id"]: dict(row)
            for row in conn.execute(
                """
                SELECT d.* FROM review_decisions d
                JOIN (SELECT audit_run_id, MAX(id) AS mid FROM review_decisions
                      WHERE client_id = ? GROUP BY audit_run_id) latest ON latest.mid = d.id
                """,
                (cid,),
            ).fetchall()
        }
    queue: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for run in runs:  # newest first
        if str(run.get("audit_mode", "")).strip().lower() == "upi settlement":
            continue  # a settlement record never supersedes or hides the audit it belongs to
        key = (str(run.get("po_id", "")).strip().upper(), str(run.get("invoice_id", "")).strip().upper())
        if key in seen:
            continue
        seen.add(key)
        if not _is_held(run):
            continue
        decision = decided.get(run["id"])
        if decision and not include_decided:
            continue
        queue.append({**run, "decision": decision})
        if len(queue) >= max(1, min(int(limit), 500)):
            break
    return queue


def record_review_decision(
    client_id: str,
    run_id: int,
    decision: str,
    note: str = "",
    reviewer: str = "",
    db_path: str | Path | None = None,
    edits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Approve (release payment) or reject (keep the hold) a held run of this client.

    ``edits`` (System #4 Edit & Approve) is ``{field: {"from": old, "to": new}}`` for the
    fields the reviewer corrected. It is stored with the decision; the audit run itself is
    left as it was recorded.
    """
    verdict = str(decision or "").strip().lower()
    if verdict not in REVIEW_DECISIONS:
        raise ValueError(f"decision must be one of: {', '.join(REVIEW_DECISIONS)}")
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        run = conn.execute(
            "SELECT id, audit_uid, violations_json, risk_score, risk_band FROM audit_runs WHERE id = ? AND client_id = ?",
            (int(run_id), cid),
        ).fetchone()
        if run is None:
            raise ValueError(f"Run {run_id} does not exist for client {cid!r}.")
        decided_at = _utc_now()
        clean_edits = edits if isinstance(edits, dict) and edits else {}
        edits_json = json.dumps(clean_edits, ensure_ascii=False, default=str) if clean_edits else ""
        cur = conn.execute(
            "INSERT INTO review_decisions "
            "(client_id, audit_run_id, decision, note, reviewer, decided_at, edits_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cid, int(run_id), verdict, str(note or "")[:1000], str(reviewer or "")[:120], decided_at, edits_json),
        )
    try:
        violations = json.loads(run["violations_json"] or "[]")
    except Exception:
        violations = []
    return {
        "id": cur.lastrowid,
        "client_id": cid,
        "audit_run_id": int(run_id),
        "decision": verdict,
        "note": str(note or "")[:1000],
        "reviewer": str(reviewer or "")[:120],
        "decided_at": decided_at,
        "audit_uid": run["audit_uid"] or "",
        "violations": violations,
        "risk_score": run["risk_score"],
        "risk_band": run["risk_band"] or "",
        "edits": clean_edits,
    }


def get_audit_run(
    client_id: str,
    run_id: int,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """One audit run of this client, shaped like a ``get_client_ledger`` row, or None."""
    init_db(db_path)
    cid = normalize_client_id(client_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, client_id, timestamp, po_id, invoice_id, vendor, audit_mode,
                   po_authorized, invoice_billed, variance, recovered, status, violations_json,
                   vendor_gstin, hsn_codes, cgst, sgst, igst,
                   invoice_date, risk_score, risk_band, risk_json, audit_uid,
                   source_file, source_sha256
            FROM audit_runs WHERE client_id = ? AND id = ?
            """,
            (cid, int(run_id)),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    try:
        item["violations"] = json.loads(item.pop("violations_json") or "[]")
    except Exception:
        item["violations"] = []
    try:
        item["risk"] = json.loads(item.pop("risk_json") or "{}")
    except Exception:
        item["risk"] = {}
    return item
