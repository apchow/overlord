# Project Overlord — Latest Handoff (updated 2026-12-20)

Canonical folder: `C:\Users\Lenovo\Desktop\folderAp\ZeroTouch-AP-Auditor`
(Full history is in `handoff.md`; section 14 covers the previous build pass.)

## State
- `python -m pytest -q` → **73 passed** in the project `.venv` on Windows.
- `ruff check .` → clean.
- `python app.py` serves the homepage at http://127.0.0.1:7860 (verified with `curl`: HTTP 200,
  "Launch Audit Console" present).
- Nothing is committed to git. Review with `git status` / `git diff`, then commit when ready.

## 2026-12-20 pass — scenarios and Vercel audits
| Area | Fix | Where |
|---|---|---|
| Same receipt for every scenario | Each sample scenario renders its own goods-receipt scan (B shows 8 of 10 bays filled, C a clean delivery note), blank mode shows an "awaiting upload" card, and the Vision node falls back to the current scenario's receipt instead of always the setup-fee one. | `app.py` (`_GR_IMAGE_SPECS`, `scenario_gr_image_path`, `vision_agent_node`) |
| Stale results after switching | Changing scenario now also clears findings, metrics, hot-swap alert, dispute email, Vision badge, telemetry, chat and the audit context the chat answers from. | `app.py` (`on_scenario_change`) |
| Audit relied on Gradio's queue on Vercel | On Vercel (or with `OVERLORD_SERVERLESS=1`) the audit, policy re-audits, improvement apply and batch/inbox runs are unqueued; streaming handlers run to the end and send only the final update. Local runs keep the live queue. | `app.py` (`heavy_event`) |
| Dependencies | `gradio` 6.32.0 → 6.34.0, `langgraph` 1.2.24 → 1.2.25 (1.3 needs Python 3.11+, and CI still covers 3.10). `pymupdf` stays below 2 for the Vercel size limit. | `requirements.txt`, `pyproject.toml` |
| Tests | `tests/test_scenarios_serverless.py` (6 tests) covers all three fixes, including a build with `OVERLORD_SERVERLESS=1`. | `tests/` |

Still to check on the live site after deploy: pick each scenario, run the audit, and confirm the receipt and results change with it.

## 2026-12-04 build pass — what changed
| Area | Fix | Where |
|---|---|---|
| Test determinism | `tests/conftest.py` pins `OVERLORD_LIVE_LLM=0` before `app` imports `.env`. A developer `.env` with a live key used to send the suite to Gemini, so assertions about fallback wording failed and runs took ~10 minutes. | `tests/conftest.py` |
| Backup on Windows | `sqlite3`'s context manager commits but does not close, so pruning a backup raised `WinError 32`. Connections are now closed explicitly and pruning tolerates a missing file. | `backup.py`, `tests/test_backup.py` |
| Multi-user separation (**open item 1 — fixed**) | The active client workspace is never written to process-wide state any more. `run_audit`, `on_client_change`, `on_create_client` and `_on_demo_load` keep it per call/per session; a new session always starts on `default_demo` instead of inheriting the last request's workspace. Regression test added. | `app.py`, `tests/test_build_completion.py` |
| Port binding | A host that exports `PORT=0` used to make Gradio print `Running on local URL: http://127.0.0.1:0` and then die. Empty/non-numeric/`0` values now fall back to 7860. | `app.py` (`_resolve_port`) |
| Bind address | New `GRADIO_SERVER_NAME` (default `0.0.0.0` so containers stay reachable; `127.0.0.1` for local runs, no Windows firewall prompt). | `app.py`, `.env.example`, `README.md` |
| Config drift | `.env.example` advertised `GEMINI_MODEL` / `GEMINI_THINKING_BUDGET`, which no code reads. It now names the variables the app actually uses (`GEMINI_PRO_MODEL`, `GEMINI_VISION_MODEL`, `GEMINI_FALLBACK_MODEL`). | `.env.example` |
| Product text | All PS-BA1 mentions removed from source, docs, HTML and the deck generator (`AUDIT ENGINE ARMED`, `FINANCIAL DEFENSE ENGINE`, `THREE-WAY MATCH ENGINE`), along with the "Donut Challenge" wording in the UI and the executive brief's citation source. | `app.py`, `executive_brief.py`, `README.md`, `SUBMISSION.md`, `PITCH_DECK.md`, `public/index.html`, `pyproject.toml`, `scripts/create_pitch_deck.py` |
| Payment identifier | The settlement preview no longer ships a personal UPI handle. The payee comes from `OVERLORD_UPI_ID` (default non-routable `demo@overlord`), the URI is built from the audited amount, and the panel is labelled as a simulation. | `app.py`, `.env.example`, `README.md` |
| Currency (**open item 3 — fixed**) | Client workspaces store a currency; the audit panels (metrics bar, impact box, findings, PO/invoice documents), console telemetry, dispute email, settlement banners and the ledger rows now render in that currency instead of a hardcoded `$`. Parsers take the workspace currency as the default when a document declares none. | `app.py`, `structured_parser.py`, `batch_runner.py` |
| Repo hygiene | Runtime artifacts (`gradio/`, `pytest-of-*`, generated `overlord_gr_*.png`, `overlord_upi_qr.png`, `backups/`) are gitignored. | `.gitignore` |

## Run
- Local: `python app.py` (PORT / GRADIO_SERVER_PORT, default 7860; `GRADIO_SERVER_NAME` default `0.0.0.0`).
- Tests: `python -m pytest -q`, lint: `ruff check .`. The suite is offline and deterministic by design.
- Login example: `OVERLORD_AUTH_USERS="alice:pw:acme|globex,ops:pw:*"` (`*` = admin; password may be `sha256:<hex>`).

## Open items (priority order)
1. **Schedule the backup.** `python backup.py --dest backups --keep 14` works and is tested; it still
   needs a cron / Task Scheduler entry on the deployment host. Keep secrets in env vars only.
2. **Needs credentials, not verifiable here:** real Vercel deploy, `docker build`, live Gemini audits
   (scanned image-only PDFs need the key for OCR), Inbox Watcher against Gmail/Drive.
3. **Per-session chaos mode / LLM backend.** `on_chaos_toggle` and `on_llm_backend_change` still mirror
   these two UI choices into `_RUNTIME_STATE`, because `_call_gemini_safe` reads the backend from
   module state rather than from the audit state. Client workspaces (the data-bearing one) are
   isolated; these two are settings-only leaks between simultaneous sessions.
4. **Docs.** README / BUILD_OVERVIEW / DEMO_SCRIPT describe the features; expand if presenting.
5. **Generated documents keep ISO prefixes.** The executive brief (PDF/CSV/Markdown) prints `INR 6,000.00`
   rather than `₹6,000.00`: PyMuPDF's base-14 fonts have no rupee glyph, so the ISO prefix keeps the PDF
   legible. The HTML UI uses the glyph.
