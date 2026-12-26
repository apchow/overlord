# System #4 audit: Overlord + Approval Gate

Date: 2026-12-24. Overlord commit audited: `d2e67ae` (main, after PR #8).

System #4 (Document Intake + Approval Queue) merges Overlord's audit pipeline with the
Approval Gate prototype. This page records what each codebase already has, so the merge
adds only what is missing.

## 1. Where the two codebases are

| Codebase | Where | Language | Tests |
|---|---|---|---|
| Overlord | `apchow/overlord` (this repo) | Python 3.10+, Gradio, LangGraph, SQLAlchemy | 17 files, 76 test functions, run by CI on py3.10 / 3.12 / 3.13 |
| approval-gate-mcp | private `apchow/folderAp`, under `04-IDEAS/IDEATION/approval-gate-mcp/` | Python 3.11+, stdlib only | 15 `unittest` tests in one file |
| (older copy) | `apchow/folderAp`, under `IDEATION/approval-gate-mcp/` | same | same tests |
| Approval Gate (web) | `apchow/agentgater` | JavaScript, Netlify Functions + Netlify Database (Postgres) | none |

The `04-IDEAS` copy is the newer one: its HTTP approval card escapes every field, binds only to
loopback, caps request size and sends security headers. The `IDEATION` copy lacks those fixes.
Use the `04-IDEAS` copy as the source.

The plan said approval-gate-mcp has a 0-100 severity score and a PostgreSQL ledger. It has
neither: it classifies each call as ALLOW / REQUIRE_APPROVAL / BLOCKED and keeps its ledger in
SQLite. The 0-100 score and the Postgres ledger are in the separate `agentgater` web app, where
the score comes from keyword rules or a Gemini call.

## 2. Overlord: what it already has

| Plan item | Overlord today | Where |
|---|---|---|
| Ingestion: PDF, ZIP, scans | Done. Batch upload takes `.pdf`, `.txt`, images and `.zip` bundles and pairs POs with invoices. | `batch_runner.py` (`_expand_uploads_to_docs`, `pair_po_and_invoice_docs`) |
| Ingestion: email / Drive / folder | Done. Inbox watcher polls a local folder, Google Drive or Gmail per client. | `inbox_watcher.py` |
| Parser + vision | Done. Regex + optional Gemini structured parse; vision node reads the goods-receipt image. | `structured_parser.py`, `app.py` (`po_parser_node`, `vision_agent_node`, `invoice_parser_node`) |
| 3-way matcher | Done for line amounts and cumulative billing. | `app.py` `reconcile_three_way()` |
| GST extraction | CGST / SGST / IGST split, rates, place of supply, GSTIN pair, HSN codes. | `structured_parser.py` (`extract_tax_split`, `extract_gstin_pair`) |
| GSTIN validation | Format only (regex). No checksum, no state-code check, no intra/inter-state check. | `structured_parser.py` `GSTIN_RE` |
| Math firewall | Supervisor re-checks variance and line_sum + tax = total in code, not by the LLM. | `app.py` `supervisor_node`, parser `math_check` |
| Policy engine | Versioned JSON rules, per-client copies, hot-swap, severity labels (LOW..CRITICAL). | `policy_engine.py`, `policies.json`, `storage.py` |
| Multi-client isolation | `client_id` on clients, client policies, audit runs, watcher configs, review decisions. | `storage.py` |
| Review queue | Done in a basic form: held runs per client, approve / reject with a note, decisions feed the improvement agent. 7 tests. | `storage.py` (`list_review_queue`, `record_review_decision`), `app.py` (`review_queue_rows`, `submit_review_decision`) |
| Hash-chained ledger | Done. SHA-256 chain over every audit record (`compliance_events` + `ledger_head`), SQLite locally, Postgres with `DATABASE_URL`, plus a verifier. | `overlord_db.py` (`_append_compliance_event`, `verify_compliance_ledger`) |
| Flat JSONL receipts | Still written next to the chained ledger as a fallback. Ledger rows in the UI are read from the JSONL. | `app.py` (`log_audit_receipt`, `read_audit_receipts`, `build_ledger_rows_and_total`) |
| Tally / Zoho CSV, brief PDF | Done. | `executive_brief.py` (`render_tally_zoho_csv`, `write_brief_pdf`) |
| MCP server | Done: policies, audits, ledger check exposed as MCP tools. | `mcp_server.py` |

## 3. Overlord: gaps against the System #4 plan

1. **No 0-100 risk score.** Policy rules carry a severity word, but nothing turns an audit into
   one number or decides which items are LOW enough to bulk-approve.
2. **Missing matcher flags.** There is no `DUPLICATE_INVOICE` check (the same invoice number from the
   same vendor twice), no `MISSING_GSTIN` flag, no `POTENTIAL_UNBILLED_WORK`, and `UNMATCHED_PO`
   exists only in batch mode as `UNMATCHED-DOC`. Math mismatches are logged by the supervisor
   but are not a named flag.
3. **GSTIN checks are format-only.** A mistyped GSTIN with the right shape passes. The
   15th character is a checksum that can be verified offline.
4. **Ledger has no `client_id`.** `compliance_events` rows are global, so one client's chain
   cannot be verified or exported on its own.
5. **Review decisions are not in the chain.** `review_decisions` is a plain SQLite table: an
   approve can be edited later without the ledger noticing.
6. **Review queue shows `$` for every client.** `review_queue_rows()` formats money with a
   hardcoded `$`, and `supervisor_node` logs GST amounts with `$`, while the rest of the app
   uses the client's currency.
7. **No split-screen review UI.** The queue is a table with a run-number box; there is no
   source-document view, no edit-then-approve, no bulk approve.
8. **No auto-rename** of processed files and no KhataSync `intake_batch_v1.json` intake.

## 4. Approval Gate: parts worth bringing in

| Part | Source | Use in System #4 |
|---|---|---|
| Out-of-band approval with a sanitized view (justification fields stripped) | `approval_gate_mcp/policy.py` `sanitize_args_for_approver` | Reviewer sees extracted fields and triggered rules, not LLM prose arguing for payment. |
| Single-use HMAC approval token bound to `args_hash` | `approval_gate_mcp/proxy.py` `ApprovalQueue._mint_token`, `verify_and_consume_token` | Bind an approval to the exact invoice fields approved; an edit after approval voids it. |
| Ledger fields `approver`, `token_id`, `decision`, `args_hash` | `approval_gate_mcp/audit.py` | Add to Overlord's chain records for review events (Overlord's chain code stays). |
| Timeout means deny | `proxy.py` | A held invoice is never released by waiting. |
| 0-100 score and LOW / MEDIUM / HIGH / CRITICAL bands | `agentgater/netlify/functions/requests.mjs` | Same bands, but computed by deterministic AP rules, no LLM. |

Not worth bringing in: the MCP stdio proxy and subprocess downstream (Overlord is not wrapping
another MCP server), the Telegram webhook stub, the demo report HTML, and the YAML parser
(Overlord already reads JSON policies).

## 5. Tests: what was run

- Overlord: the full suite needs `requirements-dev.txt` installed (Gradio, LangGraph,
  SQLAlchemy and others). That install was not done in this session, so the suite runs in CI on
  the draft PR. See HANDOFF.md for the result.
- New modules on this branch use only the standard library, so their tests run here with
  `pytest` alone.
- approval-gate-mcp's own 15 tests were read, not run.
