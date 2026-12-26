# System #4 handoff: intake + approval queue

Branch: `system4/intake-approval-queue`, from `main` at `d2e67ae`. Draft PR only; nothing is merged
and `main` is untouched. Nothing on this branch is deployed, and no hosted database was set up:
the chained ledger runs on the local SQLite file, as on `main`.

## What to look at first

1. `docs/system4/AUDIT.md`: where approval-gate-mcp lives, what Overlord already has, and the
   gaps. The short version: Overlord already has a hash-chained ledger and a review queue, so the
   plan extends those instead of adding a second ledger.
2. `docs/system4/MERGE_PROPOSAL.md`: the nine steps and the two open questions at the end.
3. `risk_scorer.py`: the weight table in its docstring is the one place where a decision of yours
   changes behaviour.
4. The three named defaults for your two open questions (see "Your two open questions" below).

## Commits, in order

| Commit | Adds | Touches existing code? |
|---|---|---|
| `docs(system4): audit ...` | `docs/system4/AUDIT.md` | No |
| `docs(system4): propose ...` | `docs/system4/MERGE_PROPOSAL.md` | No |
| `System #4 step 1: ...` | `gst_validator.py` + `tests/test_gst_validator.py` (11 tests): GSTIN format, state code and checksum; CGST+SGST vs IGST by supplier state and place of supply; equal CGST/SGST; known GST rates. | No |
| `System #4 step 2: ...` | `matcher_flags.py` + `tests/test_matcher_flags.py` (9 tests): `DUPLICATE_INVOICE`, `POSSIBLE_DUPLICATE_INVOICE`, `MATH_MISMATCH`, `MISSING_GSTIN`, `UNMATCHED_PO`, `POTENTIAL_UNBILLED_WORK`. | No |
| `System #4 step 3: ...` | `risk_scorer.py` + `tests/test_risk_scorer.py` (8 tests): 0-100 score with every point listed in `reasons`, bands, CRITICAL override, LOW-only bulk approve. | No |
| `docs(system4): handoff ...` | this file, and one wording fix in the proposal's open question 1. | No |
| `System #4 step 4a: ...` | `audit_risk.py` (`assess_invoice` runs all three, never raises) + `tests/test_audit_risk.py` (5 tests); the three named defaults below. | No (only the new modules) |
| `System #4 step 4b: ...` | `auditor_node` adds `gst_findings`, `matcher_flags` and `risk` to the discrepancy and a `[RISK] Score n/100` log line; `audit_runs` gains `invoice_date`, `risk_score`, `risk_band`, `risk_json` and now stores the GST fields it already parsed; new modules added to `pyproject.toml` and the `Dockerfile`. `tests/test_system4_wiring.py` (2 tests). | Yes: `app.py`, `storage.py` (additive) |
| `System #4 step 5: ...` | `client_id` column on `overlord_db` audits and ledger events; `list_audits`, `list_compliance_events` and `verify_compliance_ledger` take `client_id`; every approve/reject in the review queue becomes a chained `REVIEW_DECISION` event; every workspace is chained, not only the default one; the flat JSONL receipt is now only a fallback. `tests/test_ledger_clients.py` (4 tests). | Yes: `overlord_db.py`, `app.py`, `batch_runner.py`, `storage.py` |
| `System #4 step 6: ...` | `Risk_Score`, `Risk_Band`, `Risk_Reasons` appended after the 22 existing Tally/Zoho CSV columns. `tests/test_system4_export.py` (2 tests). | Yes: `executive_brief.py`, `batch_runner.py` |
| `System #4 step 7: ...` | `tests/test_system4_e2e.py`: intake, risk score, approve, Tally/Zoho CSV, then the SHA-256 chain verified for that client. | One line in `storage.py` (ledger rows also return `audit_uid`) |
| `System #4 step 8a: ...` | ZIP intake limits (500 files, 25 MB a file, 250 MB a ZIP), macOS/Windows junk files skipped, and a list of skipped files (broken ZIP, nested ZIP, unsafe path, unsupported type, too big) shown under the batch and inbox results. Each document also keeps its SHA-256 and where it came from. `tests/test_system4_intake.py` (6 tests). | Yes: `batch_runner.py`, `app.py` |
| `System #4 step 8b: ...` | `auto_rename.py` (stdlib) suggests `<client>_<vendor>_<invoice>_<YYYY-MM-DD>.<ext>`; every batch row carries `suggested_filename` and its source file. The inbox watcher renames processed invoice files to that name only with `OVERLORD_AUTO_RENAME=1`. `tests/test_auto_rename.py` (5), `tests/test_system4_rename_inbox.py` (3). | Yes: `batch_runner.py`, `inbox_watcher.py` |
| `System #4 step 9a: ...` | `review_panel.py` (stdlib): editable GST fields, triggered rules, severity badge, field checks for Edit & Approve, LOW-only bulk list. `review_decisions.edits_json` stores what a reviewer corrected; new `storage.get_audit_run`. `tests/test_review_panel.py` (6). | Yes: `storage.py`, `overlord_db.py` (additive) |
| `System #4 step 9b: ...` | With `OVERLORD_REVIEW_SPLIT_SCREEN=1`, a copy of each invoice is kept under `workspace/review_sources/<client>/` and the audit run records it (`source_file`, `source_sha256`). `tests/test_review_panel.py` (+2), `tests/test_system4_review_sources.py` (2). | Yes: `batch_runner.py`, `app.py`, `storage.py` |
| `System #4 step 9c: ...` | The split screen itself, in the Review Queue tab, only with the same flag: invoice on the left (image, first PDF page, or text), badge, rules and editable fields on the right, with Approve, Edit & Approve, Reject and Approve all LOW risk. `tests/test_system4_review_screen.py` (5). | Yes: `app.py` |
| `System #4 step 9d: ...` | A test that starts the app with the split-screen setting off and on and checks the review buttons exist only when it is on. | No (test only) |
| `System #4 step 10a: ...` | `review_boxes.py`: what each triggered rule points at (invoice number for a duplicate, the stated total for a math mismatch, the GSTIN, GST amounts or rate, otherwise the held total) and where those words are on the page. A kept PDF also gets its word positions saved beside it as `<sha>.words.json`. `tests/test_review_boxes.py` (5). | Yes: `review_panel.py` |
| `System #4 step 10b: ...` | The split screen draws red boxes on page 1 of a text PDF and says how many it drew; a text source marks the same words with a red outline. `tests/test_system4_review_screen.py` (+1, builds a real PDF). | Yes: `app.py` |
| `System #4 step 11: ...` | `khatasync_intake.py` reads KhataSync's real export, the JSON array of `ReconciliationResult` records the Office Kit Companion saves as `exports/khatasync_<stamp>.json` (there is no `intake_batch_v1.json` in the KhataSync repo). Each valid record becomes an audit run: payable vs billed, one `KHATASYNC_DISCREPANCY` finding per discrepancy, `MSMED_OVERDUE` for an unpaid covered bill past its pay-by date, and the 0-100 risk score. Clean MATCHED bills are stored as cleared; the rest wait in the queue. Bad records are skipped with a reason. The Review Queue tab gets an Import box only with `OVERLORD_KHATASYNC_INTAKE=1`. `tests/test_khatasync_intake.py` (11), `tests/test_system4_khatasync_screen.py` (3). | Yes: `app.py` (behind the flag) |
| `System #4 step 11b: ...` | The import note says when INR amounts land in a workspace whose currency isn't INR. | Yes: `app.py` |

The four new modules are standard library only, take the dicts Overlord already builds
(`po_data`, `gr_data`, `invoice_data`, the `reconcile_three_way` result, `evaluate_policies`
output), return new lists or dicts, and never change their inputs.

## What changes for a user of the app (steps 4b to 6)

- Whether an invoice is held is decided exactly as on `main`. The risk score is extra
  information on each audit, in the log, the stored run and the CSV.
- Audits for every workspace now go on the chained ledger, each tagged with its client. Before,
  only the default demo workspace was chained. The ledger table reads the chain filtered by
  client, so one workspace never sees another's rows. Ledger rows written before this branch have
  no client and count as the default demo workspace.
- `workspace/receipts/overlord_audit.jsonl` is no longer written on every audit. It is written only
  if the database write fails. Set `OVERLORD_JSONL_RECEIPTS=1` to keep a copy of every receipt.
- Approving or rejecting in the review queue adds a `REVIEW_DECISION` event to the chain.

## What changes for a user of the app (steps 8a to 11)

- A broken ZIP in a batch is now listed as skipped instead of stopping the batch with an error.
  `__MACOSX/`, `.DS_Store` and `Thumbs.db` inside a ZIP are skipped without a note.
- Everything else in 8b to 11 is off unless you set the flag: no file is renamed, no source copy
  is kept, nothing is read from KhataSync and the Review Queue tab looks as it does on `main`.

## Settings added in steps 8a to 11

| Setting | Default | What it does |
|---|---|---|
| `batch_runner.ZIP_MAX_MEMBERS` / `ZIP_MAX_MEMBER_BYTES` / `ZIP_MAX_TOTAL_BYTES` | 500 / 25 MB / 250 MB | Limits for one ZIP; files past them are listed as skipped. |
| `batch_runner.ZIP_SKIP_OS_JUNK` | on | Skips macOS and Windows junk files inside a ZIP. |
| `OVERLORD_AUTO_RENAME` | off | Inbox watcher renames processed invoices to the suggested name. |
| `auto_rename.AUTO_RENAME_DAY_FIRST` | on | Reads `03/04/2026` as 3 April, as on Indian invoices. |
| `OVERLORD_REVIEW_SPLIT_SCREEN` | off | Keeps invoice copies (and PDF word positions) and shows the split-screen review with red boxes. |
| `review_boxes.BOX_COLOR` / `BOX_WIDTH` | red / 3 px | How the boxes look. |
| `OVERLORD_KHATASYNC_INTAKE` | off | Shows the Import KhataSync export box in the Review Queue tab. |
| `review_panel.BULK_APPROVE_BANDS` | `("LOW",)` | Bands that "Approve all LOW risk" may approve. Unscored runs never are. |

## Your two open questions, behind named defaults

| Question | Default now | Where to change it |
|---|---|---|
| Does one CRITICAL finding (such as `DUPLICATE_INVOICE`) force the CRITICAL band? | Yes | `risk_scorer.CRITICAL_FORCES_CRITICAL_BAND`, or `score_invoice(..., force_critical=False)` |
| Is a different invoice number with the same vendor, total and date reported? | Yes, as `POSSIBLE_DUPLICATE_INVOICE` (MEDIUM) | `matcher_flags.POSSIBLE_DUPLICATE_ON_AMOUNT_AND_DATE` |
| (Added) Does re-running the same PO + invoice pair count as a duplicate? | No, it is a re-audit | `audit_risk.REAUDIT_COUNTS_AS_DUPLICATE` |

Duplicates are matched on the same vendor (GSTIN when present, otherwise the name) and the same
invoice number after removing spaces and punctuation, within one client's history only.

## How to run the tests

```
pip install -r requirements-dev.txt
OVERLORD_LIVE_LLM=0 python -m pytest -q
ruff check .
```

The four stdlib-only test files need only pytest, so they also run without the app's dependencies:

```
python -m pytest -q tests/test_gst_validator.py tests/test_matcher_flags.py tests/test_risk_scorer.py tests/test_audit_risk.py
```

## What was and wasn't run

- Dec 26: with the project's own packages installed in a local virtualenv, the full suite (179 tests)
  and `ruff check .` passed locally on Python 3.13.
- The app was started locally with `OVERLORD_REVIEW_SPLIT_SCREEN=1` and `OVERLORD_KHATASYNC_INTAKE=1`
  and driven over its own HTTP API: a KhataSync export imported (1 held, 1 cleared, 1 bad record
  skipped), a PDF pair audited in a batch, the split screen opened on it with the total boxed in red
  on page 1, Edit & Approve recorded, and bulk approve found nothing LOW to approve. Started again
  with both settings off, none of the new controls were built.
- It was not opened in a real browser: this workspace blocks browser downloads, so no headless
  browser could be installed.
- CI runs `ruff check .` and the full suite on Python 3.10, 3.12 and 3.13, plus the Docker build.
- approval-gate-mcp's own 15 tests were read, not run.

## Not done yet

- Red boxes on scanned invoices. Boxes work on PDFs with a text layer and on text files. A scan
  (image, or a PDF with no text) is read by Gemini OCR, which returns text without positions, so
  the screen says nothing could be boxed. Boxing scans needs an OCR that returns word boxes.
- Boxes are drawn on page 1 only; boxes on later pages are counted in the note.
- A policy hold (for example the setup-fee rule) boxes the held total, not the line that broke the
  rule; only GST, duplicate and math findings point at their own words.
- KhataSync's Tally CSV is not read; the JSON export carries everything the CSV has and more.
- KhataSync records go on the review queue but not on the chained ledger until a reviewer decides.
- Folder, Drive and Gmail intake already existed on `main` (see AUDIT.md); step 8a only hardened
  the ZIP part. An earlier version of this file wrongly listed ZIP/email intake as missing.
- `HUMAN_AUDIT_FEEDBACK` events (the existing reviewer-label event) don't carry `client_id` yet;
  the new `REVIEW_DECISION` event does.
- Kept source copies are never cleaned up. Fine for a local SQLite workspace; a deployed app
  would need a retention rule.
- Postgres for the deployed app. The code already accepts `DATABASE_URL`; nothing was set up.
