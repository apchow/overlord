"""Regression tests for defects found during the end-to-end build-completion pass."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import app
import policy_engine
import storage
import structured_parser

ROOT = Path(__file__).resolve().parent.parent
SCENARIO_B = "Scenario B: Short-Delivery GPU Fraud ($2,000 Overcharge)"
SCENARIO_C = "Scenario C: Clean 3-Way Match ($0.00 Variance)"


@pytest.fixture()
def isolated_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    db_path = tmp_path / "clients.db"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setenv("OVERLORD_DB_PATH", str(db_path))
    pol_path = tmp_path / "policies.json"
    policy_engine.save_policies(policy_engine.DEFAULT_POLICIES, path=pol_path)
    monkeypatch.setattr(policy_engine, "POLICY_FILE", pol_path)
    monkeypatch.setattr(app, "AUDIT_RECEIPTS_PATH", str(tmp_path / "receipts.jsonl"))
    monkeypatch.setattr(app.overlord_db, "list_audits", lambda **_kw: [])
    monkeypatch.setattr(app, "log_audit_receipt", lambda *_a, **_kw: None)
    monkeypatch.setitem(app._RUNTIME_STATE, "active_client_id", storage.DEFAULT_CLIENT_ID)
    monkeypatch.setattr(app.gr, "Info", lambda *_a, **_kw: None)
    storage.init_db()
    return tmp_path


def _final_ctx(steps: list[tuple]) -> dict:
    return next(x for x in steps[-1] if isinstance(x, dict) and x.get("executed"))


def test_single_dot_leader_and_numbered_total_rows_are_parsed():
    sc = app.SCENARIOS[SCENARIO_B]
    items = structured_parser.extract_line_items_regex(sc["inv_text"])
    assert [i["amount"] for i in items] == [8000.0, 2000.0]

    text = "01. Total Care Support Plan ...... $300.00\nTOTAL DUE: $300.00\nSUBTOTAL: $300.00\n"
    items = structured_parser.extract_line_items_regex(text)
    assert [(i["description"], i["amount"]) for i in items] == [("Total Care Support Plan", 300.0)]


def test_scenario_b_flags_only_the_undelivered_line(isolated_app):
    sc = app.SCENARIOS[SCENARIO_B]
    steps = list(app.run_audit(SCENARIO_B, "3-Way Match", po_text_input=sc["po_text"], inv_text_input=sc["inv_text"]))
    ctx = _final_ctx(steps)
    flagged = [i["description"] for i in ctx["flagged_items"]]
    assert flagged == ["2x Enterprise GPU Nodes (Missing / Undelivered)"]
    assert ctx["recovered"] == 2000.0

    email = next(x for x in steps[-1] if isinstance(x, str) and x.startswith("Subject:"))
    assert "Short-Shipment Dispute" in email
    assert "8 of 10 units delivered" in email

    reply = app._build_xai_fallback_reply("Why did you flag this?", sc["po_text"], sc["gr_status"], sc["inv_text"], ctx)
    assert "undelivered" in reply and "unauthorized" not in reply


def test_chat_fallback_is_scenario_aware(isolated_app):
    sc = app.SCENARIOS[SCENARIO_C]
    ctx = _final_ctx(list(app.run_audit(SCENARIO_C, "3-Way Match")))
    memo = app._build_xai_fallback_reply("Draft Payment Approval", sc["po_text"], sc["gr_status"], sc["inv_text"], ctx)
    assert "REJECTED" not in memo
    what_if = app._build_xai_fallback_reply("What if the invoice was $1,500?", sc["po_text"], sc["gr_status"], sc["inv_text"], ctx)
    assert "**FLAG**" in what_if and "$300.00" in what_if


def test_settlement_amount_follows_audited_po(isolated_app):
    ctx = _final_ctx(list(app.run_audit(SCENARIO_B, "3-Way Match")))
    banner, _rows, _kpi = app.simulate_payment_success(ctx)
    assert "Payment of $8,000.00 successful" in banner


def test_reaudit_does_not_double_count_cumulative_ledger(isolated_app):
    for _ in range(2):
        list(app.run_audit(SCENARIO_B, "3-Way Match"))
    rows, total = app.build_ledger_rows_and_total(storage.DEFAULT_CLIENT_ID)
    assert len(rows) == 2
    assert total == 2000.0


def test_scenario_change_resets_goods_receipt_overlay(isolated_app):
    steps = list(app.run_audit(SCENARIO_B, "3-Way Match"))
    annotated = steps[-1][15]
    assert Path(annotated).name == app.XAI_BBOX_IMAGE_NAME
    # Feeding the overlay back in (as the image component does) must not be treated as evidence.
    out = app.vision_agent_node({"scenario_name": SCENARIO_C, "gr_image_path": annotated, "chaos_mode": False})
    assert out["gr_data"]["xai_bbox_drawn"] is False


def test_running_as_main_registers_app_alias(tmp_path: Path):
    """`python app.py` must expose itself as `app` so batch_runner's lazy import reuses it."""
    code = (
        "import sys, runpy, gradio\n"
        "def fake_launch(self, *a, **k):\n"
        "    print('ALIAS_OK' if sys.modules.get('app') is sys.modules['__main__'] else 'ALIAS_MISSING')\n"
        "gradio.Blocks.launch = fake_launch\n"
        "runpy.run_path('app.py', run_name='__main__')\n"
    )
    env = {
        **os.environ,
        "OVERLORD_LIVE_LLM": "0",
        "GRADIO_ANALYTICS_ENABLED": "False",
        "OVERLORD_DB_PATH": str(tmp_path / "alias.db"),
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'alias.sqlite3').as_posix()}",
    }
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=170
    )
    assert "ALIAS_OK" in proc.stdout, proc.stdout[-2000:] + proc.stderr[-2000:]


def test_blank_po_and_invoice_block_execution_with_clear_prompt(isolated_app):
    steps = list(app.run_audit(app.BLANK_SCENARIO_KEY, "3-Way Match"))
    frame = steps[-1]
    assert frame[0]["interactive"] is True
    assert "executed" not in frame[9] or frame[9]["executed"] is False
    assert "VALIDATION" in frame[3] and "Purchase Order" in frame[3] and "Vendor Invoice" in frame[3]
    assert "INPUT REQUIRED" in frame[4]


def test_blank_scenario_default_is_first_and_truly_empty():
    assert list(app.SCENARIOS.keys())[0] == app.BLANK_SCENARIO_KEY
    blank = app.SCENARIOS[app.BLANK_SCENARIO_KEY]
    assert blank["po_text"] == "" and blank["inv_text"] == ""


def test_parse_functions_never_invent_scenario_a_for_blank_text():
    po = app.parse_po_document("")
    inv = app.parse_invoice_document("")
    assert po["vendor"] == "" and po["authorized_amount"] == 0.0 and po["line_items"] == []
    assert inv["vendor"] == "" and inv["billed_total"] == 0.0 and inv["line_items"] == []


def test_messy_real_po_without_vendor_line_never_leaks_demo_identity():
    """A genuine custom PO lacking a VENDOR: line must not silently become 'Apex Cognitive
    Systems LLC' / 'PO #8842' / $500.00 — those are this app's own demo scenario's exact
    identifiers, and inventing them for an unrelated real document is misleading."""
    po = app.parse_po_document("Some custom one-off procurement note with no vendor line at all.")
    assert po["vendor"] != "Apex Cognitive Systems LLC"
    assert po["po_number"] != "PO #8842"
    assert po["authorized_amount"] == 0.0

    inv = app.parse_invoice_document("A vendor invoice note with no invoice number or total.")
    assert inv["invoice_number"] != "INV-2024-001"
    assert inv["billed_total"] == 0.0


def test_landing_homepage_is_the_initial_view_with_launch_and_back_controls():
    """The product-story homepage (marketing copy + 'Launch Audit Console' CTA) must be what a
    fresh visitor sees first; the full audit dashboard stays hidden until they click through,
    and a 'Home' control must exist to get back."""
    assert app.landing_shell.visible is True
    assert app.dashboard_shell.visible is False
    assert "Launch Audit Console" in app.launch_console_btn.value
    assert "Home" in app.back_home_btn.value


def test_launch_and_back_buttons_toggle_landing_and_dashboard_visibility():
    landing_update, dashboard_update = app._enter_audit_console()
    assert landing_update["visible"] is False
    assert dashboard_update["visible"] is True

    landing_update, dashboard_update = app._return_to_homepage()
    assert landing_update["visible"] is True
    assert dashboard_update["visible"] is False


def test_theme_toggle_is_present_on_both_landing_and_dashboard():
    """Per the product decision to keep the existing theme toggle and 'carry it onto the new
    homepage', both the landing page and the dashboard must expose a working Light/Dark/System
    control, and both must be wired to the same apply/init JS so they stay in sync."""
    assert set(app.theme_mode_landing.choices or []) == {"☀ Light", "☾ Dark", "◐ System"} or [
        c[0] if isinstance(c, tuple) else c for c in app.theme_mode_landing.choices
    ] == ["☀ Light", "☾ Dark", "◐ System"]
    assert set(
        (c[0] if isinstance(c, tuple) else c) for c in app.theme_mode.choices
    ) == {"☀ Light", "☾ Dark", "◐ System"}


def test_demo_script_vendor_rule_blocks_clean_scenario_c(isolated_app):
    """DEMO_SCRIPT.md's 'Donut 1' step, exactly as performed on stage: a Quick Rule Builder
    rule on vendor_name must turn the otherwise-clean Scenario C into a payment block."""
    scenario_c = next(k for k in app.SCENARIOS if k.startswith("Scenario C"))
    clean = _final_ctx(list(app.run_audit(scenario_c, "3-Way Match")))
    assert not clean.get("policy_violations")

    audit_args = (scenario_c, "3-Way Match", "", "", None, False, False, "", None, storage.DEFAULT_CLIENT_ID)
    steps = list(
        app.add_rule_and_reaudit(
            "Block CloudScale", "vendor_name", "contains_any", "CloudScale Security",
            "CRITICAL", "BLOCK_PAYMENT", *audit_args,
        )
    )
    ctx = _final_ctx(steps)
    violations = ctx.get("policy_violations") or []
    assert any("CloudScale" in str(v.get("rule_name", "")) for v in violations), violations
    assert "BLOCK" in str(steps[-1]).upper()


def test_homepage_sample_buttons_open_console_with_the_named_scenario():
    assert [prefix for _label, prefix in app.SAMPLE_SCENARIO_BUTTONS] == ["Scenario A", "Scenario B", "Scenario C"]
    for _label, prefix in app.SAMPLE_SCENARIO_BUTTONS:
        landing, dashboard, scenario = app._enter_console_with_scenario(prefix)
        assert landing["visible"] is False and dashboard["visible"] is True
        assert scenario["value"].startswith(prefix)
        assert scenario["value"] in app.SCENARIOS


def test_client_workspace_choice_is_never_published_to_process_state(isolated_app):
    """Two sessions on different client workspaces must not leak context into each other.

    The active workspace is per-session UI state (the client dropdown) and is passed to every
    handler; writing it to module-level state let a later session inherit the previous user's
    client, ledger, and policies.
    """
    storage.upsert_client("acme", "Acme Corp", "USD")

    steps = list(app.run_audit(app.DEFAULT_SCENARIO, "3-Way Match", client_id="acme"))
    assert _final_ctx(steps)["client_id"] == "acme"
    assert app._RUNTIME_STATE["active_client_id"] == storage.DEFAULT_CLIENT_ID
    assert app._resolve_client_id(None) == storage.DEFAULT_CLIENT_ID

    app.on_client_change("acme")
    assert app._RUNTIME_STATE["active_client_id"] == storage.DEFAULT_CLIENT_ID
    assert app._resolve_client_id(None) == storage.DEFAULT_CLIENT_ID

    app.on_create_client("Initech", "EUR")
    assert storage.get_client("initech") is not None
    assert app._RUNTIME_STATE["active_client_id"] == storage.DEFAULT_CLIENT_ID
