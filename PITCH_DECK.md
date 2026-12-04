# Project Overlord — Competition Pitch Deck

**Focus:** 3-Way Match Financial Defense Engine  
**Deck file:** `Project_Overlord_Pitch_Deck.pptx` (16:9, 7 slides)  
**Source generator:** `scripts/create_pitch_deck.py`  
**Visual language:** Obsidian dark background, emerald for verified/approved, signal red for exceptions, amber for human review. Built from editable PowerPoint vector shapes; no external assets required.

## Slide 1 — Stop invoice leakage before payment
The PO, Goods Receipt, and Invoice are disconnected evidence sources. Overlord brings them together, explains exceptions, and holds payment for review. State the problem without making an unsupported industry-loss claim.

## Slide 2 — Five-node audit engine
Show the actual LangGraph flow: PO Parser → Vision Agent → Invoice Parser → Auditor → Supervisor. Explain that Python performs arithmetic and deterministic policy checks; Gemini is an optional document/vision assist, not the source of truth for math. Safe fallbacks keep the demo operational offline.

## Slide 3 — Three seeded proof cases
- **A:** PO $500 vs invoice $600 with a $100 setup fee.
- **B:** 10 units ordered, 8 delivered, and $2,000 billed for missing units; Vision XAI highlights the discrepancy.
- **C:** $1,200 PO and $1,200 invoice; clean by default, but a custom policy can still force a hold.

The console opens blank ("Start Blank — Use Your Own Documents"), so each case is picked from the **Scenario** dropdown. The blank default is a point to make in its own right: a real user's documents are never quietly swapped for demo data.

## Slide 4 — Donut 1: Zero-Code Policy Hot-Swap
Use the Quick Rule Builder or JSON/YAML editor to add a rule. The engine validates it, hot-reloads the config, evaluates it deterministically, and forces a red payment-blocked exception—even on Scenario C. Show rule ID, severity, reason, action, and the supervisor verification.

## Slide 5 — Donut 2: One-Click Executive Brief
Generate PDF, Markdown, or CSV from the current completed audit. Show processed documents and line items, overcharge exposure, payment hold amount, top exceptions, and exact source-line / clause / metric / telemetry citations. Exposure figures are shown separately to avoid double-counting.

## Slide 6 — Durable evidence and governed improvement
SQLAlchemy stores audit runs, policy revisions, reviewer feedback, and violations; local SQLite is the default and PostgreSQL is supported with `DATABASE_URL`. A hash-chained SQL event table and JSONL compatibility ledger provide auditable history. The learning agent proposes policy changes only from repeated independent human feedback; approval is required before hot-swapping. MCP stdio exposes 11 controlled tools.

## Slide 7 — Close
“Overlord turns three disconnected documents into a decision that is explainable, changeable, and traceable.” The $100 figure is the exact seeded Scenario A variance. CFO calculator values are scenario projections, not audited historical savings.

## What to show in the 4-minute demo
1. From the homepage, click **Launch Audit Console →**, pick Scenario A, and show its $100 discrepancy.
2. Switch to Scenario C; use the Quick Rule Builder to block the known vendor, then point to the red policy card.
3. Export the boardroom PDF and show its exact PO vendor-line citation and policy telemetry.
4. Briefly show the 5-node pipeline and governed reviewer-feedback loop.

See [DEMO_SCRIPT.md](DEMO_SCRIPT.md) for the timed spoken script.

## Rebuild the deck
Install the optional authoring dependency (`pip install python-pptx`) and run:

```bash
python scripts/create_pitch_deck.py
```
