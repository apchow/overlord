"""Lightweight Synced Drive Folder & Gmail IMAP Inbox Watcher (Sprint 4).

Automates recurring retainer AP ingestion without manual UI uploads:
  1. Watch Folder Mode: polls ``workspace/inbox/<client_id>/`` (compatible with
     Google Drive for Desktop, OneDrive, rclone mounts, or dropped bills).
  2. Google Drive API Mode: polls a Drive folder via stdlib ``urllib.request``
     using ``GOOGLE_DRIVE_ACCESS_TOKEN`` or ``GOOGLE_DRIVE_API_KEY``.
  3. Gmail IMAP Mode: polls an IMAP mailbox via stdlib ``imaplib`` + ``email``
     using ``GMAIL_ADDRESS`` / ``GMAIL_IMAP_USER`` and ``GMAIL_APP_PASSWORD``.

Processed documents trigger ``batch_runner.run_batch_audit()``, export both a
Consolidated Client Brief PDF and a TallyPrime / Zoho Books import CSV, and move
ingested files into ``<watch_dir>/processed/`` for idempotent operation.
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import json
import os
import re
import shutil
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import auto_rename
import batch_runner
import storage
from executive_brief import export_batch_executive_brief

BASE_DIR = Path(__file__).resolve().parent
WORKSPACE_DIR = Path(os.environ.get("OVERLORD_WORKSPACE_DIR") or BASE_DIR / "workspace")
DEFAULT_WATCH_ROOT = WORKSPACE_DIR / "inbox"
DEFAULT_EXPORT_ROOT = WORKSPACE_DIR / "exports"
# System #4 step 8b: off by default, so processed files keep their "<stamp>_<name>" names.
# OVERLORD_AUTO_RENAME=1 moves each loose invoice file to
# processed/<client>_<vendor>_<invoice>_<date>.<ext> instead. ZIPs and POs keep the old naming.
AUTO_RENAME_PROCESSED = os.getenv("OVERLORD_AUTO_RENAME", "0").strip() == "1"
SUPPORTED_WATCH_EXTS: set[str] = {".pdf", ".txt", ".zip", ".png", ".jpg", ".jpeg", ".webp"}


def _safe_filename(raw_name: str, fallback: str = "attachment.bin") -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_name or fallback).name).strip("._")
    return clean or fallback


def client_inbox_dir(client_id: str, watch_root: str | Path | None = None) -> Path:
    """Return the watch folder path scoped to ``client_id``."""
    cid = storage.normalize_client_id(client_id)
    base = Path(watch_root) if watch_root else DEFAULT_WATCH_ROOT
    return base / cid


def _ensure_inbox_dirs(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "processed").mkdir(parents=True, exist_ok=True)
    return folder


def _collect_local_inbox_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    found: list[Path] = []
    for item in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_file():
            continue
        if item.name.startswith(".") or item.suffix.lower() in {".tmp", ".part", ".crdownload"}:
            continue
        if item.suffix.lower() in SUPPORTED_WATCH_EXTS:
            found.append(item)
    return found


def fetch_drive_folder_files(
    client_id: str,
    folder_id: str,
    dest_dir: str | Path,
    *,
    api_key: str | None = None,
    access_token: str | None = None,
    db_path: str | Path | None = None,
    opener: Any = None,
) -> tuple[list[Path], str]:
    """Download unseen files from a Google Drive folder using the Drive v3 REST API."""
    clean_folder_id = (folder_id or os.getenv("OVERLORD_DRIVE_FOLDER_ID", "")).strip()
    if not clean_folder_id:
        return [], "Google Drive folder ID is not configured."

    token = (access_token or os.getenv("GOOGLE_DRIVE_ACCESS_TOKEN", "")).strip()
    key = (api_key or os.getenv("GOOGLE_DRIVE_API_KEY", "")).strip()
    if not token and not key:
        return [], "Set GOOGLE_DRIVE_ACCESS_TOKEN or GOOGLE_DRIVE_API_KEY to poll Drive API (or use Synced Drive Folder mode)."

    cid = storage.normalize_client_id(client_id)
    target_dir = Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    fetch_fn = opener or urllib.request.urlopen

    query = urllib.parse.quote(f"'{clean_folder_id}' in parents and trashed = false", safe="")
    url = f"https://www.googleapis.com/drive/v3/files?q={query}&fields=files(id,name,mimeType)&pageSize=50"
    if key and not token:
        url += f"&key={urllib.parse.quote(key, safe='')}"

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(url, headers=headers, method="GET")
    with fetch_fn(req, timeout=15) as resp:
        listing = json.loads(resp.read().decode("utf-8", errors="replace"))

    downloaded: list[Path] = []
    for meta in listing.get("files") or []:
        file_id = str(meta.get("id") or "").strip()
        raw_name = str(meta.get("name") or "").strip()
        mime = str(meta.get("mimeType") or "")
        if not file_id or not raw_name:
            continue
        if storage.has_watcher_seen_item(cid, "drive", file_id, db_path=db_path):
            continue

        is_gdoc = mime == "application/vnd.google-apps.document"
        if is_gdoc:
            dl_url = f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(file_id, safe='')}/export?mimeType=text/plain"
            out_name = _safe_filename(Path(raw_name).stem + ".txt")
        else:
            ext = Path(raw_name).suffix.lower()
            if ext not in SUPPORTED_WATCH_EXTS:
                continue
            dl_url = f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(file_id, safe='')}/?alt=media"
            out_name = _safe_filename(raw_name)
        if key and not token:
            sep = "&" if "?" in dl_url else "?"
            dl_url += f"{sep}key={urllib.parse.quote(key, safe='')}"

        dl_req = urllib.request.Request(dl_url, headers=headers, method="GET")
        with fetch_fn(dl_req, timeout=20) as dl_resp:
            data = dl_resp.read()

        out_path = target_dir / f"drive_{file_id[:8]}_{out_name}"
        out_path.write_bytes(data)
        storage.mark_watcher_seen_item(cid, "drive", file_id, filename=out_name, db_path=db_path)
        downloaded.append(out_path)

    return downloaded, f"Fetched {len(downloaded)} new file(s) from Google Drive folder `{clean_folder_id}`."


def fetch_gmail_attachments(
    client_id: str,
    dest_dir: str | Path,
    *,
    subject_filter: str = "INVOICE",
    imap_host: str | None = None,
    username: str | None = None,
    app_password: str | None = None,
    mailbox: str = "INBOX",
    db_path: str | Path | None = None,
    imap_factory: Any = imaplib.IMAP4_SSL,
) -> tuple[list[Path], str]:
    """Fetch unseen PO/Invoice email attachments or inline text via Gmail IMAP."""
    host = (imap_host or os.getenv("GMAIL_IMAP_HOST", "imap.gmail.com")).strip()
    user = (username or os.getenv("GMAIL_ADDRESS") or os.getenv("GMAIL_IMAP_USER") or "").strip()
    pwd = (app_password or os.getenv("GMAIL_APP_PASSWORD") or os.getenv("GMAIL_IMAP_PASSWORD") or "").strip()
    if not user or not pwd:
        return [], "Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD to poll Gmail IMAP automatically."

    cid = storage.normalize_client_id(client_id)
    target_dir = Path(dest_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    terms = [t.strip().lower() for t in re.split(r"\s+OR\s+|,", subject_filter or "") if t.strip()]
    saved_files: list[Path] = []

    conn = imap_factory(host)
    try:
        conn.login(user, pwd)
        conn.select(mailbox)
        status, msg_nums = conn.search(None, "UNSEEN")
        if status != "OK" or not msg_nums or not msg_nums[0]:
            return [], "Gmail IMAP connected: 0 unread emails waiting."

        for raw_num in msg_nums[0].split():
            uid_str = raw_num.decode("ascii", errors="ignore")
            fetch_status, msg_data = conn.fetch(raw_num, "(RFC822)")
            if fetch_status != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                    raw_bytes = bytes(part[1])
                    break
            if not raw_bytes:
                continue

            msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
            msg_key = str(msg.get("Message-ID") or f"uid-{uid_str}").strip()
            if storage.has_watcher_seen_item(cid, "gmail", msg_key, db_path=db_path):
                continue

            subject = str(msg.get("Subject") or "").strip()
            if terms and not any(t in subject.lower() for t in terms):
                continue

            msg_saved: list[Path] = []
            for idx, part in enumerate(msg.walk(), start=1):
                if part.is_multipart():
                    continue
                fname = part.get_filename()
                if not fname:
                    continue
                ext = Path(fname).suffix.lower()
                if ext not in SUPPORTED_WATCH_EXTS:
                    continue
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                safe_name = _safe_filename(fname, f"email_{uid_str}_{idx}{ext}")
                out_path = target_dir / f"gmail_{uid_str}_{safe_name}"
                out_path.write_bytes(payload)
                msg_saved.append(out_path)

            if not msg_saved:
                body_text = ""
                for part in msg.walk():
                    if part.get_content_type() == "text/plain" and not part.get_filename():
                        try:
                            body_text = str(part.get_content() or "").strip()
                        except Exception:
                            payload = part.get_payload(decode=True) or b""
                            body_text = payload.decode("utf-8", errors="replace").strip()
                        if body_text:
                            break
                if body_text:
                    subj_slug = _safe_filename(subject or f"mail_{uid_str}", f"mail_{uid_str}")
                    out_path = target_dir / f"gmail_{uid_str}_{subj_slug}.txt"
                    out_path.write_text(body_text, encoding="utf-8")
                    msg_saved.append(out_path)

            if msg_saved:
                saved_files.extend(msg_saved)
                storage.mark_watcher_seen_item(cid, "gmail", msg_key, filename=msg_saved[0].name, db_path=db_path)
    finally:
        try:
            conn.logout()
        except Exception:
            pass

    return saved_files, f"Fetched {len(saved_files)} attachment/bill file(s) from Gmail IMAP."


def _suggested_names_for_loose_invoices(batch_result: dict[str, Any]) -> dict[str, str]:
    """Map each loose invoice file's path to its suggested name. ZIP members are left out."""
    names: dict[str, str] = {}
    for row in batch_result.get("summary_rows") or []:
        path = str(row.get("source_invoice_path") or "")
        name = str(row.get("suggested_filename") or "")
        if path and name and not row.get("source_invoice_member") and path not in names:
            names[path] = name
    return names


def scan_client_inbox_once(
    client_id: str = storage.DEFAULT_CLIENT_ID,
    *,
    source_type: str = "folder",
    watch_dir: str | Path | None = None,
    watch_root: str | Path | None = None,
    export_dir: str | Path | None = None,
    drive_folder_id: str = "",
    gmail_subject_filter: str = "INVOICE OR PO",
    audit_mode: str = "3-Way Match",
    apply_tax: bool = False,
    chaos_mode: bool = False,
    llm_backend: str = "Auto (Gemini → Local Ollama)",
    db_path: str | Path | None = None,
    drive_opener: Any = None,
    imap_factory: Any = imaplib.IMAP4_SSL,
    auto_rename_files: bool | None = None,
) -> dict[str, Any]:
    """Run one non-blocking poll-and-audit cycle for ``client_id`` across Folder/Drive/Gmail.

    ``auto_rename_files`` (default: ``AUTO_RENAME_PROCESSED``) renames processed loose
    invoice files to their suggested names; the result's ``renamed`` lists each move.
    """
    storage.init_db(db_path=db_path)
    cid = storage.normalize_client_id(client_id)
    folder = Path(watch_dir) if watch_dir else client_inbox_dir(cid, watch_root=watch_root)
    _ensure_inbox_dirs(folder)

    src = (source_type or "folder").strip().lower()
    source_note = ""
    if "drive" in src and drive_folder_id:
        _dl, source_note = fetch_drive_folder_files(
            cid,
            drive_folder_id,
            folder,
            db_path=db_path,
            opener=drive_opener,
        )
    elif "gmail" in src or "imap" in src:
        _dl, source_note = fetch_gmail_attachments(
            cid,
            folder,
            subject_filter=gmail_subject_filter,
            db_path=db_path,
            imap_factory=imap_factory,
        )

    incoming = _collect_local_inbox_files(folder)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not incoming:
        msg = source_note or f"Inbox `{folder}` is empty — drop PO/Invoice PDFs, images, or ZIPs to auto-audit."
        storage.upsert_watcher_config(
            cid,
            source_type=src,
            watch_path=str(folder),
            drive_folder_id=drive_folder_id,
            gmail_subject_filter=gmail_subject_filter,
            last_run_at=now_iso,
            last_status=msg,
            db_path=db_path,
        )
        return {
            "client_id": cid,
            "source_type": src,
            "watch_dir": str(folder),
            "files_ingested": 0,
            "processed_paths": [],
            "renamed": [],
            "pairs_audited": 0,
            "flagged_count": 0,
            "cleared_count": 0,
            "total_leakage_blocked": 0.0,
            "pdf_path": None,
            "csv_path": None,
            "batch_result": None,
            "status_message": msg,
        }

    batch_result = batch_runner.run_batch_audit(
        po_files=[str(p) for p in incoming],
        inv_files=None,
        client_id=cid,
        audit_mode=audit_mode,
        apply_tax=apply_tax,
        chaos_mode=chaos_mode,
        llm_backend=llm_backend,
        db_path=db_path,
    )

    out_dir = Path(export_dir) if export_dir else (DEFAULT_EXPORT_ROOT / cid)
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path, _ = export_batch_executive_brief(batch_result, export_format="PDF", export_dir=out_dir)
    csv_path, _ = export_batch_executive_brief(batch_result, export_format="Tally / Zoho CSV", export_dir=out_dir)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    processed_paths: list[str] = []
    processed_dir = folder / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)
    rename_on = AUTO_RENAME_PROCESSED if auto_rename_files is None else bool(auto_rename_files)
    suggested_by_path = _suggested_names_for_loose_invoices(batch_result) if rename_on else {}
    renamed: list[dict[str, str]] = []
    for src_file in incoming:
        suggested = suggested_by_path.get(str(src_file))
        if suggested:
            dest = auto_rename.unique_path(processed_dir, suggested)
            renamed.append({"from": src_file.name, "to": dest.name})
        else:
            dest = processed_dir / f"{stamp}_{src_file.name}"
        shutil.move(str(src_file), str(dest))
        processed_paths.append(str(dest))

    kpis = batch_result["kpis"]
    summary_msg = (
        f"Ingested {len(incoming)} file(s) ({kpis['total_pairs_audited']} pair(s): "
        f"{kpis['flagged_count']} flagged, {kpis['cleared_count']} cleared). "
        f"Exported PDF & Tally/Zoho CSV."
    )
    if source_note:
        summary_msg = f"{source_note} {summary_msg}"

    storage.upsert_watcher_config(
        cid,
        source_type=src,
        watch_path=str(folder),
        drive_folder_id=drive_folder_id,
        gmail_subject_filter=gmail_subject_filter,
        last_run_at=now_iso,
        last_status=summary_msg,
        db_path=db_path,
    )
    return {
        "client_id": cid,
        "source_type": src,
        "watch_dir": str(folder),
        "files_ingested": len(incoming),
        "processed_paths": processed_paths,
        "renamed": renamed,
        "pairs_audited": kpis["total_pairs_audited"],
        "flagged_count": kpis["flagged_count"],
        "cleared_count": kpis["cleared_count"],
        "total_leakage_blocked": kpis["total_leakage_blocked"],
        "pdf_path": pdf_path,
        "csv_path": csv_path,
        "batch_result": batch_result,
        "status_message": summary_msg,
    }


class InboxWatcherService:
    """Thread-safe periodic watcher polling configured client inboxes in the background."""

    def __init__(self, *, db_path: str | Path | None = None) -> None:
        self._db_path = db_path
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_results: dict[str, dict[str, Any]] = {}

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def poll_once(self, client_id: str | None = None) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if client_id:
            cfg = storage.get_watcher_config(client_id, db_path=self._db_path) or {}
            configs = [{"client_id": storage.normalize_client_id(client_id), **cfg}]
        else:
            configs = storage.list_watcher_configs(enabled_only=True, db_path=self._db_path)

        for cfg in configs:
            cid = cfg["client_id"]
            try:
                res = scan_client_inbox_once(
                    cid,
                    source_type=str(cfg.get("source_type") or "folder"),
                    watch_dir=cfg.get("watch_path") or None,
                    drive_folder_id=str(cfg.get("drive_folder_id") or ""),
                    gmail_subject_filter=str(cfg.get("gmail_subject_filter") or "INVOICE OR PO"),
                    db_path=self._db_path,
                )
                with self._lock:
                    self.last_results[cid] = res
                results.append(res)
            except Exception as exc:
                results.append({"client_id": cid, "error": str(exc), "files_ingested": 0})
        return results

    def _loop(self, interval_s: float) -> None:
        wait_s = max(2.0, float(interval_s))
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(wait_s)

    def start(self, poll_interval_s: float = 30.0) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                args=(poll_interval_s,),
                name="overlord-inbox-watcher",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout_s: float = 2.0) -> bool:
        with self._lock:
            thread = self._thread
            self._stop_event.set()
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)
        return True
