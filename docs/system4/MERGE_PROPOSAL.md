# System #4 merge proposal: smallest change that keeps every Overlord test passing

Read AUDIT.md first. Short version: Overlord already has intake, the 3-way match, a
SHA-256 chained ledger and a basic review queue. The merge should **extend Overlord's own
ledger and queue**, not add Approval Gate's second ledger beside them.

## Rules for every step

- Additive only: new modules, new optional dict keys, new nullable columns. No renamed
  functions, no changed return shapes, no removed keys. Existing tests stay untouched.
- Money math stays in code. The LLM never computes a score, a total or a tax.
- Every new record carries `client_id`.
- Each step is its own commit (or small group of commits) with its own tests.

## Target pipeline

```
ingestion (batch_runner / inbox_watcher, + KhataSync intake later)
  -> parser + vision (existing nodes)
  -> reconcile_three_way (existing) + matcher_flags (new) + gst_validator (new)
  -> supervisor math firewall (existing)
  -> risk_scorer (new): 0-100 score, band, reasons, bulk-approve eligibility
  -> review queue (existing storage, extended): approve / edit & approve / reject
  -> Tally / Zoho CSV + brief PDF (existing) + auto-rename (later)
  -> compliance ledger (existing chain, + client_id and review events)
```

## Steps

| # | Step | Touches | Status |
|---|---|---|---|
| 1 | `gst_validator.py`: GSTIN checksum, state code, intra/inter-state tax split check, rate check. | new file + `tests/test_gst_validator.py` | On this branch |
| 2 | `matcher_flags.py`: `DUPLICATE_INVOICE`, `MATH_MISMATCH`, `MISSING_GSTIN`, `UNMATCHED_PO`, `POTENTIAL_UNBILLED_WORK` from the parsed dicts Overlord already builds. | new file + `tests/test_matcher_flags.py` | On this branch |
| 3 | `risk_scorer.py`: deterministic 0-100 score from variance, policy violations, matcher flags and GST findings; bands LOW < 25 <= MEDIUM < 50 <= HIGH < 75 <= CRITICAL; only LOW is bulk-approvable. | new file + `tests/test_risk_scorer.py` | On this branch |
| 4 | Wire steps 1-3 into the audit: `auditor_node` adds `matcher_flags`, `gst_findings`, `risk` keys to `discrepancy`; `storage.insert_audit_run` saves the score in a new nullable column. | `app.py`, `storage.py` | Next, after review |
| 5 | Ledger: nullable `client_id` on `compliance_events`; `record_review_decision` also appends a `REVIEW_DECISION` event (reviewer, decision, note hash, fields hash); `verify_compliance_ledger(client_id=None)` keeps today's behaviour when no client is given. | `overlord_db.py`, `storage.py` | Later |
| 6 | Approval binding (from approval-gate-mcp): hash the reviewed invoice fields; "Edit & Approve" stores the edited fields and their new hash; an approval only releases the hash it was given. Timeout or no decision keeps the hold. | `storage.py`, new helper | Later |
| 7 | Review UI tab: source PDF/image with the XAI box on the left; GST fields, triggered rules, score badge, Approve / Edit & Approve / Reject on the right; bulk approve for LOW only. | `app.py` | Later |
| 8 | Auto-rename processed files (`<client>_<vendor>_<invoice>_<date>.pdf`), optional KhataSync `intake_batch_v1.json` and Tally CSV intake. | `inbox_watcher.py`, `batch_runner.py` | Later |
| 9 | End-to-end test: ingest -> score -> edit & approve -> Tally CSV -> chain verifies. | `tests/` | Later |

Small fixes found during the audit, each a one-line commit once the suite can run here:
`review_queue_rows()` and `supervisor_node` print `$` for every client instead of the
client's currency.

## What stays out

- approval-gate-mcp's own SQLite ledger and MCP stdio proxy (Overlord's chain covers it).
- Gemini-based risk scoring from `agentgater` (the score must be reproducible).
- Any change to Vercel settings, deploys or Render.

## Open questions for Apoorv

1. Score weights in `risk_scorer.py` are a first guess (see the table in that file). Should a
   CRITICAL policy rule or a CRITICAL finding (today only `DUPLICATE_INVOICE`) alone always
   force the CRITICAL band? It does today.
2. Should `DUPLICATE_INVOICE` match on vendor GSTIN + invoice number only, or also on
   vendor + amount + date when the invoice number differs? Today it does both, and the second
   one is reported as a possible duplicate with a lower weight.
