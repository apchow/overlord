"""Scenario switching and the serverless (Vercel) audit path."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import app

SAMPLES = [k for k in app.SCENARIOS if k != app.BLANK_SCENARIO_KEY]


def test_each_scenario_has_its_own_goods_receipt():
    paths = [app.scenario_gr_image_path(name) for name in app.SCENARIOS]
    assert len(set(paths)) == len(app.SCENARIOS)
    contents = {Path(p).read_bytes() for p in paths}
    assert len(contents) == len(app.SCENARIOS), "two scenarios render the same receipt"
    assert app.scenario_gr_image_path(app.DEFAULT_SCENARIO) == app.DEFAULT_GR_IMAGE_PATH
    assert app.scenario_gr_image_path("no such scenario") == app.DEFAULT_GR_IMAGE_PATH
    assert all(app.is_builtin_gr_image(p) for p in paths)


def test_scenario_change_clears_the_previous_audit():
    stale = list(app.run_audit(app.DEFAULT_SCENARIO, "3-Way Match"))[-1]
    assert stale[9].get("executed") is True  # the audit left context behind

    for name in app.SCENARIOS:
        out = app.on_scenario_change(name, "3-Way Match", False)
        assert len(out) == app.SCENARIO_CHANGE_OUTPUT_COUNT
        po_text, inv_text, _po_html, _inv_html, image, metrics, findings, alert, email, badge, telemetry, chat, banner, ctx = out
        assert po_text == app.SCENARIOS[name]["po_text"]
        assert inv_text == app.SCENARIOS[name]["inv_text"]
        assert image == app.scenario_gr_image_path(name)
        assert metrics == app.render_metrics_bar_html()
        assert findings == app.render_findings_html("idle")
        assert alert == "" and email == "" and chat == []
        assert telemetry == app.TELEMETRY_IDLE_TEXT
        assert banner == app.DISPATCH_IDLE_HTML
        assert ctx == {"executed": False}
        assert "99.4%" not in badge  # nothing has been verified yet


def test_vision_node_falls_back_to_the_scenarios_own_receipt():
    for name in SAMPLES:
        if app.SCENARIOS[name]["gr_short"]:
            continue  # the short-delivery scenario returns the annotated overlay instead
        result = app.vision_agent_node({"scenario_name": name, "gr_image_path": None, "chaos_mode": False})
        assert result["gr_data"]["image_path"] == app.scenario_gr_image_path(name)


def test_heavy_event_keeps_the_queue_locally():
    kwargs = app.heavy_event(app.run_audit, serverless=False, concurrency_limit=1)
    assert kwargs == {"fn": app.run_audit, "concurrency_limit": 1}


def test_heavy_event_serverless_returns_only_the_final_update():
    kwargs = app.heavy_event(app.run_audit, serverless=True, concurrency_limit=1)
    assert kwargs["queue"] is False and "concurrency_limit" not in kwargs
    final = kwargs["fn"](app.DEFAULT_SCENARIO, "3-Way Match")
    streamed = list(app.run_audit(app.DEFAULT_SCENARIO, "3-Way Match"))
    assert isinstance(final, tuple) and len(final) == app.AUDIT_OUTPUT_COUNT
    assert final[9]["executed"] is True
    assert final[4] == streamed[-1][4]  # same findings as the streamed run

    plain = app.heavy_event(app.handle_run_batch_audit, serverless=True)
    assert plain == {"fn": app.handle_run_batch_audit, "queue": False}


def test_serverless_build_runs_audits_unqueued():
    root = Path(__file__).resolve().parent.parent
    code = (
        "import app\n"
        "deps = app.demo.config['dependencies']\n"
        "audits = [d for d in deps if str(d.get('api_name') or '').startswith(('run_audit', 'handle_run_batch_audit'))]\n"
        "assert audits, 'audit events not found'\n"
        "assert all(d['queue'] is False for d in audits), [(d['api_name'], d['queue']) for d in audits]\n"
        "print(len(audits))\n"
    )
    env = {**os.environ, "OVERLORD_SERVERLESS": "1", "OVERLORD_LIVE_LLM": "0", "GRADIO_ANALYTICS_ENABLED": "False"}
    proc = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert int(proc.stdout.strip().splitlines()[-1]) >= 3
