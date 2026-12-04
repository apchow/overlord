# Project Overlord — 3-Minute Live Demo

## 0:00–0:25 | Hook *(on the homepage)*
“Finance does not need another dashboard that paints a risk score red. It needs proof that connects a source document to a safe decision and traceable action. Project Overlord moves from spend visibility to provable financial action.”

## 0:25–0:55 | The product difference
“Read the four steps on this page: detect, prove, control, learn. An insight-only tool raises an alert. Overlord connects the source line, policy rule, deterministic calculation, approved action, and audit receipt.” *(Click **Launch Audit Console →**.)* “The five LangGraph stages are PO Parser, Vision Agent, Invoice Parser, Auditor, and Supervisor. Gemini can assist with extraction; policy math stays deterministic.”

## 0:55–1:25 | Scenario A proof
“The console opens blank. It never pre-fills sample data, and clicking Execute with an empty document is blocked. For the demo I pick **Scenario A** from the Scenario dropdown: $500 authorized, $600 billed because of a $100 setup fee. I click **Execute 3-Way Match**. Overlord flags the line, calculates the variance, drafts the dispute, and records the result. The $100 is the seeded scenario result, not a company-wide savings claim.”

## 1:25–2:10 | Donut 1: live custom policy
“Now I switch to **Scenario C**, a clean $1,200 match. In **Quick Rule Builder (UI Form)** I add a rule: field `vendor_name`, operator `contains_any`, value `CloudScale Security`, severity Critical, action `BLOCK_PAYMENT`. I click **➕ Add Rule & Re-Run Audit**. No code edit or redeploy. The new deterministic rule forces a red payment-blocked exception even though the three-way match was clean.”

## 2:10–2:45 | Donut 2: cited executive brief
“From this exact audit I open **CFO Boardroom**, choose PDF, and click **📄 Export Executive Brief**. It reports processed items, the invoice amount on hold, the top exception, and exact citations to the PO vendor line, policy rule, and telemetry. Markdown and CSV are available too.”

## 2:45–3:00 | Close
“Overlord makes AP exceptions visible, rules adaptable, and decisions traceable. Detect, explain, hold, review—and only then learn.”

### Stage setup
Keep the supplied `policies.json` defaults, and remove any rule you added in a rehearsal before going on stage (otherwise Scenario C will already be blocked). For a fully deterministic stage demo, run with `OVERLORD_LIVE_LLM=0`. Full Q&A, recovery steps, and the self-improvement explanation are in [PITCH_PREP.md](PITCH_PREP.md).
