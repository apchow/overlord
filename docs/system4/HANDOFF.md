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

- The stdlib-only test files (`test_gst_validator`, `test_matcher_flags`, `test_risk_scorer`,
  `test_audit_risk`, 33 tests) passed locally with pytest.
- The full suite and `ruff` were not run locally, because the app's dependencies aren't installed
  in this workspace. CI on the draft PR runs `ruff check .` and the full suite on Python 3.10, 3.12
  and 3.13, plus the Docker build. Results per commit are in the PR's checks; the latest counts are
  in the PR description.
- approval-gate-mcp's own 15 tests were read, not run.

## Not done yet

- The split-screen review UI (source document beside editable GST fields, Edit & Approve,
  LOW-only bulk approve). The data it needs is now stored; the screen is not built.
- ZIP/email intake and the auto-rename step from the proposal.
- `HUMAN_AUDIT_FEEDBACK` events (the existing reviewer-label event) don't carry `client_id` yet;
  the new `REVIEW_DECISION` event does.
- Postgres for the deployed app. The code already accepts `DATABASE_URL`; nothing was set up.
