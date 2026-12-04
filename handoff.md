# Handoff — Zero-Touch AP Auditor

**Project:** GYANSUTR | Zero-Touch AP Auditor (hackathon MVP)
**Build location:** `C:\Users\Lenovo\Desktop\folderAp\ZeroTouch-AP-Auditor`
**Entry point:** `app.py`
**Local URL:** http://127.0.0.1:7860
**Stack:** Gradio 6.32, LangGraph, LangChain Google GenAI, Gemini
**Status:** Working locally. Live Gemini audit verified; deterministic fallback verified.

---

## 1. What this app does

An accounts-payable audit workspace that:

1. Parses the contract into explicit rate rules.
2. Parses the invoice into structured line items.
3. Audits invoice line items against contracted rates.
4. Drafts a dispute email for any overcharge.

The demo data flags one issue:

| Field | Value |
|---|---|
| Contracted rate | `$120.00 / hr` |
| Invoiced rate | `$150.00 / hr` |
| Quantity | `50.0 hrs` |
| Contracted amount | `$6,000.00` |
| Invoiced amount | `$7,500.00` |
| Variance | `$1,500.00` |
| Violated clause | `MSA Sec. 7.2` |

The UI streams telemetry while the LangGraph nodes run, then shows:

- A dark red audit alert.
- Yellow/red highlights in the contract and invoice panels.
- Updated metrics (`CONTRACTED`, `BILLED`, `VARIANCE`, `STATUS`).
- A populated dispute email with a copy button.

---

## 2. Run it

### Prerequisites

- Python 3.10+
- A Gemini API key

### Install

```powershell
pip install -r requirements.txt
```

### Configure

Create `.env` in the project root:

```dotenv
GOOGLE_API_KEY=your-key-here
GEMINI_MODEL=gemini-3.5-flash
GEMINI_FALLBACK_MODEL=gemini-3.1-flash-lite
GEMINI_THINKING_BUDGET=0
```

`.env` is gitignored. Do **not** commit it or paste the key into source.

Use `.env.example` as the safe template.

### Start

```powershell
python app.py
```

Open:

```text
http://127.0.0.1:7860
```

If port `7860` is busy:

```powershell
Get-Process python -ErrorAction SilentlyContinue | Stop-Process -Force
python app.py
```

---

## 3. Architecture

`app.py` contains a four-node LangGraph pipeline:

```text
START
  -> parse_contract
  -> parse_invoice
  -> audit
  -> draft_email
  -> END
```

Shared state (`AuditState`):

```python
contract_text: str
invoice_text: str
contract_rules: list[dict]
invoice_data: dict
discrepancies: list[dict]
dispute_email: str
```

### Node responsibilities

| Node | Responsibility |
|---|---|
| `parse_contract` | Extract role, max hourly rate, clause reference, and quote. |
| `parse_invoice` | Extract vendor, invoice number, total, and line items. |
| `audit` | Compare invoice rates against contract rate caps. |
| `draft_email` | Draft a professional dispute email from findings. |

Structured output uses Pydantic models with `with_structured_output`.

### Model selection

`PRIMARY_MODEL` is tried first, then `FALLBACK_MODEL`.

Both `json_schema` and `function_calling` structured-output methods are attempted. If the live path fails, the UI falls back to the deterministic mock finding and dispute email, so the demo never dead-ends.

### Guardrail

The variance is recomputed deterministically:

```text
(invoiced_rate - contract_rate) x quantity
```

This prevents a model response from inventing a different total.

---

## 4. Environment / model notes

- The supplied key could not access `gemini-2.5-flash` or `gemini-2.0-flash` (`404 — no longer available to new users`).
- `gemini-3.8-flash` returned `503` high-demand errors during testing.
- Verified working models:
  - Primary: `gemini-3.5-flash`
  - Fallback: `gemini-3.1-flash-lite`
- A live audit can take roughly **15–180 seconds** depending on model latency and queueing. The final verification run took about **2 minutes 45 seconds**.
- Telemetry streams during the wait, so the button is disabled and progress remains visible.
- If the key is absent, the app runs the deterministic mock path and shows `API : OFFLINE (MOCK)` in the sidebar.

Do not change models blindly; confirm availability with the current key first.

---

## 5. UI implementation details

The design is a dark obsidian enterprise layout:

- Palette variables: `--bg`, `--panel`, `--panel-deep`, `--line`, `--text`, `--muted`, `--faint`, `--green`, `--red`, `--amber`.
- Hairline borders; no rounded cards.
- Inter for UI, JetBrains Mono for telemetry and document panels.
- No emojis, no glow effects on the primary button.
- Gradio footer hidden.

### Gradio 6-specific notes

Gradio 6 requires CSS and theme at launch time, not in the `Blocks` constructor:

```python
demo.queue().launch(
    theme=gr.themes.Base(),
    css=CUSTOM_CSS,
    server_name="0.0.0.0",
    server_port=7860,
    ssr_mode=False,
)
```

`ssr_mode=False` is required in this environment. Gradio 6's SSR mode can print the local URL and then hang without ever binding the port on Windows. The app uses client-side rendering only, so SSR is not needed.

`show_copy_button=True` is not supported in this version. The dispute textbox uses:

```python
buttons=["copy"]
```

### Important CSS fixes already applied

These are load-bearing; do not remove them without retesting.

1. **No global label hiding**

   Do not use:

   ```css
   .gradio-container label { display: none !important; }
   ```

   In Gradio 6, the `<label>` is the textbox container, not just label text. Hiding it hides the textarea and leaves a white block behind.

2. **Transparent Gradio wrappers**

   The white-box issue was caused by `.form` and `.block` wrappers with light backgrounds. These must stay transparent:

   ```css
   .form,
   .block.telemetry,
   .block.dispute {
       background: transparent !important;
       border: none !important;
       box-shadow: none !important;
   }
   ```

3. **Telemetry fills its column**

   The telemetry textarea is stretched through its wrapper chain:

   ```css
   .telemetry .wrap,
   .telemetry label,
   .telemetry .input-container,
   .telemetry textarea {
       height: 100% !important;
   }
   ```

4. **Sticky sidebar requires visible overflow**

   `.gradio-container` defaults to `overflow: hidden`, which silently disables `position: sticky` on the sidebar. This rule is required:

   ```css
   .gradio-container {
       overflow: visible !important;
   }
   ```

5. **Execute Audit button placement**

   The button sits directly below the status row, above the metadata block, so it stays near the top of the sticky sidebar. The sidebar is:

   ```css
   .sidebar {
       position: sticky;
       top: 0;
       align-self: flex-start;
       height: 100vh;
       overflow-y: auto;
   }
   ```

   Without the overflow fix in item 4, the button scrolls off-screen even though it is marked sticky.

---

## 6. Verification checklist

Run this before a demo.

- [ ] `python app.py` starts without errors.
- [ ] Page loads at `http://127.0.0.1:7860`.
- [ ] Sidebar shows `API : CONNECTED` when the key is valid.
- [ ] Execute Audit is visible near the top of the sidebar.
- [ ] Execute Audit is enabled and at least 40 px tall.
- [ ] Clicking it disables the button and starts telemetry.
- [ ] Scrolling the page keeps the sidebar and button visible.
- [ ] Telemetry stream ends with `DONE audit complete`.
- [ ] Metrics show `$6,000.00`, `$7,500.00`, `$1,500.00`, `FLAGGED`.
- [ ] Red audit alert renders with a 4 px left border.
- [ ] Contract and invoice highlights render.
- [ ] Dispute email is populated and copyable.
- [ ] No white/light-gray blocks appear before, during, or after the audit.
- [ ] No browser console errors.

### Useful browser checks

Find light-background blocks:

```js
[...document.querySelectorAll('*')]
  .filter(e => {
    const c = getComputedStyle(e).backgroundColor.match(/rgba?\((\d+), (\d+), (\d+)/);
    if (!c) return false;
    const [r, g, b] = c.slice(1).map(Number);
    const r0 = e.getBoundingClientRect();
    return (r * 299 + g * 587 + b * 114) / 1000 > 180 && r0.width > 50 && r0.height > 50;
  })
  .map(e => ({ tag: e.tagName, cls: e.className, bg: getComputedStyle(e).backgroundColor }));
```

Check button position:

```js
const b = [...document.querySelectorAll('button')]
  .find(x => (x.innerText || '').toUpperCase().includes('EXECUTE AUDIT'));
b.getBoundingClientRect();
```

Check sidebar stickiness by scrolling, then re-running the button check. `y` should remain near the top of the viewport.

---

## 7. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| White boxes where textareas should be | A `.form`/`.block` wrapper has a light background, or a label rule hid the textarea | Keep the transparency rules in section 5. |
| Execute Audit off-screen | `.gradio-container` has `overflow: hidden`, breaking sticky | Keep `overflow: visible !important`. |
| Execute Audit does nothing | API call still running; button disabled | Wait for `DONE audit complete`; check telemetry. |
| Live audit takes a long time | Gemini latency / queueing | Expected; telemetry streams. Fallback engages on failure. |
| `404 model no longer available` | Model unavailable to this key | Use `gemini-3.5-flash`; keep `gemini-3.1-flash-lite` fallback. |
| `503` from Gemini | Provider high demand | Retry; fallback path still produces a demo result. |
| Sidebar scrolls away | `overflow: hidden` ancestor, or sticky CSS removed | Reapply section 5 items 4 and 5. |
| Footer visible | Footer CSS removed | Keep `footer { display: none !important; }`. |
| Launch prints the local URL but the port never opens | Gradio 6 SSR mode hangs during startup | Keep `ssr_mode=False` in `launch()`. |
| Startup stalls for 30–60s before the URL appears | Gradio analytics/network check | Optional: set `GRADIO_ANALYTICS_ENABLED=False` before launching. |

---

## 8. File map

| File | Purpose |
|---|---|
| `app.py` | Full application: schemas, prompts, graph, render helpers, CSS, UI, launch. |
| `.env` | Local secrets and model configuration. Gitignored. Never commit. |
| `.env.example` | Safe template for environment setup. |
| `.gitignore` | Excludes `.env`, `.env.*`, caches, virtualenvs. |
| `requirements.txt` | `gradio`, `langgraph`, `langchain-google-genai`, `python-dotenv`. |
| `handoff.md` | This document. |

---

## 9. Security notes

- The Gemini key lives only in `.env`.
- `.env` is gitignored via `.env` and `.env.*`.
- Source code contains no hardcoded API key.
- Telemetry and prompts treat contract/invoice text as data, not instructions.
- The dispute email is a draft and explicitly marked pending human review.

---

## 10. Known limitations / next steps

- Single hardcoded contract and invoice pair; no upload flow yet.
- One demo discrepancy; the audit UI assumes a single primary finding.
- No persistence or audit history.
- No authentication; intended for local demo use only.
- The deterministic fallback is intentionally optimistic for demo safety; it is not a real OCR or pricing engine.
- For production, add file ingestion, validation, retries, audit logging, and human approval before sending any dispute email.

---

## 11. Current verified state

- Live Gemini audit completed end-to-end with the correct `$1,500.00` variance.
- Deterministic fallback verified with no key and with a simulated API failure.
- White-box regression fixed and rechecked.
- Execute Audit button verified visible at the top of the sticky sidebar, enabled before execution, disabled during execution, and still visible after page scroll.
- Server starts reliably with `python app.py` once `ssr_mode=False` is set.
- No light-background blocks detected before or during an audit run.

---

## 12. Session update — functional-app conversion & homepage

Several of the limitations in Section 10 above are now out of date; this section records what changed and supersedes it where they conflict.

**What shipped:**
- **Marketing homepage.** The app now opens on a product-story page (`Detect → Prove → Control → Learn`, the same positioning copy as `BUILD_OVERVIEW.md`) with a **Launch Audit Console** button; the console is a hidden `gr.Row` (`dashboard_shell`) that the button reveals, with a **← Home** sidebar control to go back. Both pages share one theme switcher, kept in sync via the existing apply/init JS now wired to both `gr.Radio` instances.
- **No more silent demo substitution.** A blank PO or Invoice used to fall back to Scenario A's hardcoded data in three separate places (`parse_po_document`/`parse_invoice_document`, the regex/GST fallback literals in `structured_parser.py`, and the upload-extraction closures). All three were removed. The default scenario is now a genuinely empty "Start Blank — Use Your Own Documents" entry, and clicking **Execute** with either document still empty is blocked with an `INPUT REQUIRED` message naming exactly what's missing.
- **Demo-leakage fix.** A custom PO/invoice with a missing field (no `VENDOR:` line, no total, etc.) used to silently receive Scenario A's exact identifiers (`PO #8842`, `Apex Cognitive Systems LLC`, `$500.00`, `INV-2024-001`, `$600.00`) as a "default". Those per-field fallbacks are now neutral (`PO-UNSPECIFIED`, `(Vendor Not Specified)`, `$0.00`, etc.) so an unrelated real document never inherits the demo's identity.
- **Several correctness fixes found via hands-on end-to-end testing** (not just unit tests): numbered PO/invoice line items containing words like "TOTAL" or "ITEM" were being skipped as summary rows; Scenario B's short-shipment case was narrated as an "unauthorized fee" in both the dispute email and the XAI chatbot; a stale Vision XAI bounding-box image could leak into a later, clean scenario; `simulate_payment_success` always hardcoded `$500.00` regardless of the audited PO amount; the Compliance Ledger double-counted a PO/invoice pair when it was re-audited; and running the Batch Audit UI under `python app.py` crashed with `'Dropdown' object has no attribute '_id'` because `batch_runner.py`'s lazy `import app` re-executed the whole module — fixed with a `sys.modules` alias guard.
- Regression tests for all of the above live in `tests/test_build_completion.py`. Full suite: 43 passed, `ruff check .` clean.

**Still true / unchanged from Section 10:** no authentication (local/demo use only); the LLM-assisted narrative text is not a real OCR/pricing engine — deterministic math and policy holds remain the source of truth; production hardening (auth, tenant isolation, secrets, backups, observability) is still a pre-launch task, not something this pass added.

**Last verified:** November 24, 2026

---

## 13. Reconciliation with the parallel workspace build

A second copy of this project existed at `folderAp\workspace-01a2167b-9458-7547-ab45-96e97b85c29e\overlord`. It was compared file by file against this repository, with each file's content checked against every version in this repo's git history (line endings normalized).

**What it turned out to be:** an older snapshot of this same project, not a separate product. All five of its commits (`2e724e3` … `161a93f`) are already ancestors of this repo's history. Its uncommitted working-tree edits are the "parallel build" that was already folded in here by commit `6762bd3` (SQL/hash-chained ledger, MCP server, improvement agent, policy and brief engines). `policy-hot-swap.patch` in that folder is just those same edits exported as a diff.

**Ported in (the only places it was ahead):**
- `PITCH_DECK.md`: this repo's copy still described an old 4-slide design spec, while `Project_Overlord_Pitch_Deck.pptx` and `scripts/create_pitch_deck.py` (identical in both folders) build a 7-slide deck. Adopted the secondary's slide-by-slide notes, which match the real deck, and updated them for the homepage and blank-by-default console.
- `DEMO_SCRIPT.md`: adopted the secondary's script, which covers both live-judging features (policy hot-swap, executive brief) and fixes this repo's "4-node LangGraph" error. Adapted it to the current UI: the homepage → **Launch Audit Console** step, picking Scenario A from the dropdown (the console now opens blank), and the real button labels (`➕ Add Rule & Re-Run Audit`, `📄 Export Executive Brief`, action `BLOCK_PAYMENT`). Its key stage claim, that a `vendor_name contains_any CloudScale Security` rule blocks the clean Scenario C, is now a regression test (`test_demo_script_vendor_rule_blocks_clean_scenario_c`).
- `SUBMISSION.md`: kept this repo's copy and added the secondary's governance and claims wording (the improvement agent never silently activates controls; demo figures are seeded results, not realized savings), plus a sentence on the functional-mode input guard.

**Deliberately not ported (this repo already has a newer or superset version):** `app.py` (2,836 vs 5,652 lines; its two unique helpers belong to its own hot-swap UI, which this repo implements differently), `executive_brief.py`, `policy_engine.py` (this repo adds formatted-number coercion, `active` flags, and YAML save), `overlord_db.py` (this repo accepts `id`/`name` aliases), `policies.json`, `.env.example` (the secondary lacks the Ollama block), `pyproject.toml` (the secondary lacks `fastapi` and `qrcode[pil]`), `api/index.py` and `public/index.html` (changed later here), `tests/test_overlord.py` (identical to the old `161a93f` version), and `Project_Overlord_Pitch_Prep_and_Script.pdf` (this repo's 6-page designed version was kept over the secondary's plain 4-page render, which has broken quote characters).

**Known leftover:** the kept pitch-prep PDF still has stale badges (for example "5/5 Pytest Verified"); regenerate it from `PITCH_PREP.md` if it will be handed to judges.

The secondary folder was left untouched as source material.

## 14. Hardening + features added in the latest build pass

- **Homepage sample loader**: three "Try Scenario A/B/C" buttons open the console with that scenario preselected.
- **Review Queue tab**: held invoices wait for Approve/Reject with a note; decisions are stored (`review_decisions`) and fed to the governed improvement agent as labelled feedback.
- **Parser**: handles non-dot-leader layouts, `qty @ rate` lines, PO/invoice number variants, European decimal commas, bare-number amounts (`tests/test_parsing_fixtures.py`).
- **Vercel wrapper** (`public/index.html`) now follows light/dark instead of forcing dark. Phone-width (<760px) theme bar fixed.
- **Login (optional)**: `auth.py`, env `OVERLORD_AUTH_USERS` / `OVERLORD_AUTH_USER`+`OVERLORD_AUTH_PASSWORD`. Off by default. Blocks client switching and client creation per user.
  **Known limit:** audit/ledger handlers still read the shared in-process "active client" state, so two simultaneous users on different clients can see each other's context. For true multi-tenant use, run one deployment per client group or refactor that state into per-session `gr.State`.
- **Logging/backups**: `logging_setup.py` (JSON lines, `OVERLORD_LOG_LEVEL`), `backup.py` (online SQLite backup + retention; schedule daily). Keep secrets in env vars only, never in the repo.
- **Not verifiable here**: real Vercel deploy, `docker build` (Docker Hub blocked), live Gemini runs, real Gmail/Drive watcher. UI currency symbol is always `$`.
