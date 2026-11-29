from __future__ import annotations

import csv
import zipfile
from pathlib import Path

import pytest

import app
import batch_runner
import executive_brief
import policy_engine
import storage


def _make_doc_pair(
    root: Path,
    po_name: str,
    inv_name: str,
    *,
    po_id: str,
    inv_id: str,
    vendor: str,
    line_item: str,
    po_total: float,
    inv_total: float,
    extra_line: str = "",
) -> tuple[Path, Path]:
    po_path = root / po_name
    inv_path = root / inv_name
    po_path.write_text(
        (
            f"PURCHASE ORDER {po_id}\n"
            f"Vendor: {vendor}\n"
            f"PO Reference: {po_id}\n"
            f"1. {line_item}: ${po_total:,.2f}\n"
            f"Authorized PO Total: ${po_total:,.2f}\n"
        ),
        encoding="utf-8",
    )
    inv_body = (
        f"INVOICE {inv_id}\n"
        f"Vendor: {vendor}\n"
        f"PO Reference: {po_id}\n"
        f"1. {line_item}: ${po_total:,.2f}\n"
    )
    if extra_line:
        inv_body += f"2. {extra_line}\n"
    inv_body += f"Total Amount Due: ${inv_total:,.2f}\n"
    inv_path.write_text(inv_body, encoding="utf-8")
    return po_path, inv_path


def test_auditor_node_empty_policy_list_does_not_fallback_to_disk(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Fix 1A: an explicit empty policies=[] list must not fall back to policies.json."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    disk_pol = tmp_path / "policies.json"
    policy_engine.save_policies(policy_engine.DEFAULT_POLICIES, path=disk_pol)
    monkeypatch.setattr(policy_engine, "POLICY_FILE", disk_pol)

    sc_a = app.SCENARIOS[app.DEFAULT_SCENARIO]
    po_data = app.parse_po_document(sc_a["po_text"])
    inv_data = app.parse_invoice_document(sc_a["inv_text"], apply_tax=False)
    gr_data = {"expected_qty": 10, "delivered_qty": 10, "chaos_triggered": False}

    result_empty = app.auditor_node({
        "po_text": sc_a["po_text"],
        "invoice_text": sc_a["inv_text"],
        "po_data": po_data,
        "invoice_data": inv_data,
        "gr_data": gr_data,
        "audit_mode": "3-Way Match",
        "apply_tax": False,
        "chaos_mode": False,
        "scenario_name": app.DEFAULT_SCENARIO,
        "custom_rule": "",
        "policies": [],
        "client_id": "empty_pol_client",
        "db_path": str(tmp_path / "overlord.db"),
        "persist_to_global_ledger": False,
        "logs": [],
    })
    assert result_empty["policy_violations"] == []

    # Sanity control: policies=None falls back to disk and catches Setup Fee via POL-001.
    result_none = app.auditor_node({
        "po_text": sc_a["po_text"],
        "invoice_text": sc_a["inv_text"],
        "po_data": po_data,
        "invoice_data": inv_data,
        "gr_data": gr_data,
        "audit_mode": "3-Way Match",
        "apply_tax": False,
        "chaos_mode": False,
        "scenario_name": app.DEFAULT_SCENARIO,
        "custom_rule": "",
        "policies": None,
        "client_id": "fallback_client",
        "db_path": str(tmp_path / "overlord.db"),
        "persist_to_global_ledger": False,
        "logs": [],
    })
    assert any(v.get("rule_id") == "POL-001" for v in result_none["policy_violations"])


def test_multi_client_isolation_policies_and_ledgers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Clients must keep isolated policies and audit ledgers inside SQLite storage."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    db_path = tmp_path / "overlord.db"
    storage.init_db(db_path=db_path)

    storage.upsert_client("acme_corp", "Acme Corp", currency="USD", db_path=db_path)
    storage.upsert_client("beta_llc", "Beta LLC", currency="USD", db_path=db_path)

    acme_cfg = {
        "version": 1,
        "rules": [
            *policy_engine.DEFAULT_POLICIES["rules"],
            {
                "rule_id": "ACME-400",
                "rule_name": "Acme Cap Over $400",
                "field": "invoice_total",
                "operator": ">",
                "value": 400,
                "severity": "CRITICAL",
                "action": "BLOCK_PAYMENT",
                "active": True,
            },
        ],
    }
    storage.save_client_policies("acme_corp", acme_cfg, db_path=db_path)

    beta_cfg = storage.get_client_policies("beta_llc", db_path=db_path)
    beta_ids = {r["rule_id"] for r in beta_cfg["rules"]}
    assert "ACME-400" not in beta_ids

    sc_c_name = "Scenario C: Clean 3-Way Match ($0.00 Variance)"
    sc_c = app.SCENARIOS[sc_c_name]
    base_state = {
        "po_text": sc_c["po_text"],
        "gr_image_path": app.DEFAULT_GR_IMAGE_PATH,
        "invoice_text": sc_c["inv_text"],
        "discrepancy": {},
        "dispute_email": "",
        "audit_mode": "3-Way Match",
        "apply_tax": False,
        "chaos_mode": False,
        "scenario_name": sc_c_name,
        "po_data": {},
        "gr_data": {},
        "invoice_data": {},
        "status": "running",
        "custom_rule": "",
        "hot_swap_violation": {"violated": False, "rule": ""},
        "policy_violations": [],
        "audit_id": None,
        "db_path": str(db_path),
        "persist_to_global_ledger": False,
        "step_logs": [],
        "logs": [],
    }

    acme_final = app.OVERLORD_GRAPH.invoke({
        **base_state,
        "client_id": "acme_corp",
        "policies": storage.get_client_policies("acme_corp", db_path=db_path),
    })
    beta_final = app.OVERLORD_GRAPH.invoke({
        **base_state,
        "client_id": "beta_llc",
        "policies": storage.get_client_policies("beta_llc", db_path=db_path),
    })

    assert acme_final["status"] == "flagged"
    assert any(v.get("rule_id") == "ACME-400" for v in acme_final["policy_violations"])
    assert beta_final["status"] == "cleared"
    assert beta_final["policy_violations"] == []

    acme_ledger = storage.get_client_ledger("acme_corp", db_path=db_path)
    beta_ledger = storage.get_client_ledger("beta_llc", db_path=db_path)
    assert len(acme_ledger) == 1
    assert len(beta_ledger) == 1
    assert "FLAG" in str(acme_ledger[0]["status"]).upper()
    assert "CLEAR" in str(beta_ledger[0]["status"]).upper()


def test_batch_runner_mixed_pairs_and_consolidated_exports(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Batch runner reconciles mixed pairs (2 flagged, 1 clean) and exports branded PDF & CSV briefs."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    db_path = tmp_path / "batch_mvp.db"
    storage.init_db(db_path=db_path)
    storage.upsert_client("nexus_industries", "Nexus Industries", currency="USD", db_path=db_path)

    docs_dir = tmp_path / "batch_docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    # Pair 1 (FLAGGED): unauthorized Setup Fee overcharge
    po1, inv1 = _make_doc_pair(
        docs_dir,
        "PO_9101.txt",
        "INV_9101.txt",
        po_id="PO #9101",
        inv_id="INV-9101",
        vendor="Apex Hardware",
        line_item="10x Rack Cables ($50 each)",
        po_total=500.0,
        inv_total=600.0,
        extra_line="Setup Fee: $100.00",
    )
    # Pair 2 (FLAGGED): invoice_total > $5,000 triggers POL-002 even on $0 math variance
    po2, inv2 = _make_doc_pair(
        docs_dir,
        "PO_9102.txt",
        "INV_9102.txt",
        po_id="PO #9102",
        inv_id="INV-9102",
        vendor="Apex Hardware",
        line_item="Annual Fiber Core Switch",
        po_total=5500.0,
        inv_total=5500.0,
    )
    # Pair 3 (CLEARED): clean under-cap 3-way match
    po3, inv3 = _make_doc_pair(
        docs_dir,
        "PO_9103.txt",
        "INV_9103.txt",
        po_id="PO #9103",
        inv_id="INV-9103",
        vendor="Apex Hardware",
        line_item="CAT6A Patch Panel Bundle",
        po_total=450.0,
        inv_total=450.0,
    )

    bundle_zip = tmp_path / "nexus_batch.zip"
    with zipfile.ZipFile(bundle_zip, "w") as zf:
        for p in (po1, inv1, po2, inv2, po3, inv3):
            zf.write(p, arcname=p.name)

    batch_result = batch_runner.run_batch_audit(
        po_files=[str(bundle_zip)],
        inv_files=None,
        client_id="nexus_industries",
        audit_mode="3-Way Match",
        apply_tax=False,
        chaos_mode=False,
        llm_backend="Offline Deterministic",
        db_path=db_path,
    )

    kpis = batch_result["kpis"]
    assert batch_result["client_name"] == "Nexus Industries"
    assert kpis["total_pairs_audited"] == 3
    assert kpis["flagged_count"] == 2
    assert kpis["cleared_count"] == 1
    assert kpis["total_leakage_blocked"] >= 100.0
    assert len(batch_result["summary_rows"]) == 3
    assert len(batch_result["table_rows"]) == 3

    ledger_rows = storage.get_client_ledger("nexus_industries", db_path=db_path)
    assert len(ledger_rows) == 3

    export_dir = tmp_path / "exports"
    pdf_path_str, pdf_md = executive_brief.export_batch_executive_brief(
        batch_result,
        export_format="PDF",
        export_dir=export_dir,
    )
    pdf_path = Path(pdf_path_str)
    assert pdf_path.is_file()
    assert pdf_path.read_bytes().startswith(b"%PDF-")
    assert "Prepared for Nexus Industries" in pdf_md
    assert "Top 3 Most Urgent Exceptions Across Batch" in pdf_md

    csv_path_str, csv_md = executive_brief.export_batch_executive_brief(
        batch_result,
        export_format="CSV",
        export_dir=export_dir,
    )
    csv_path = Path(csv_path_str)
    assert csv_path.is_file()
    assert csv_path.suffix.lower() == ".csv"
    assert "Prepared for Nexus Industries" in csv_md
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    rows = list(csv.reader(csv_text.splitlines()))
    flat_cells = "\n".join(",".join(r) for r in rows)
    assert "Nexus Industries" in flat_cells
    assert "INV-9101" in flat_cells
    assert "INV-9102" in flat_cells
    assert "INV-9103" in flat_cells


def test_app_client_workspace_and_batch_callbacks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Gradio callbacks for client switching, batch execution, and export stay isolated and type-safe."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "ui_clients.db")
    monkeypatch.setenv("OVERLORD_DB_PATH", str(tmp_path / "ui_clients.db"))
    monkeypatch.setattr(policy_engine, "POLICY_FILE", tmp_path / "policies.json")
    policy_engine.save_policies(policy_engine.DEFAULT_POLICIES, path=tmp_path / "policies.json")
    monkeypatch.setattr(app, "CERT_EXPORT_DIR", str(tmp_path / "ui_exports"))
    monkeypatch.setattr(app, "AUDIT_RECEIPTS_PATH", str(tmp_path / "receipts.jsonl"))
    monkeypatch.setattr(app.overlord_db, "list_audits", lambda **_kw: [])
    monkeypatch.setattr(app, "log_audit_receipt", lambda *_a, **_kw: None)
    monkeypatch.setitem(app._RUNTIME_STATE, "active_client_id", storage.DEFAULT_CLIENT_ID)

    storage.init_db()
    dd_upd, status_md, editor_json, pol_status, rows, kpi_html, batch_banner, _storage_html = app.on_create_client(
        "Globex India",
        "INR",
    )
    assert dd_upd["value"] == "globex_india"
    assert "Globex India" in status_md
    assert "INR" in batch_banner
    assert rows == []
    assert "Globex India" in kpi_html
    assert editor_json and pol_status

    docs_dir = tmp_path / "ui_batch"
    docs_dir.mkdir(parents=True, exist_ok=True)
    po_p, inv_p = _make_doc_pair(
        docs_dir,
        "PO_7701.txt",
        "INV_7701.txt",
        po_id="PO #7701",
        inv_id="INV-7701",
        vendor="Globex Vendor",
        line_item="Thermal Rack Fans",
        po_total=500.0,
        inv_total=600.0,
        extra_line="Setup Fee: $100.00",
    )

    batch_state, batch_kpi, table_rows, md_preview, ledger_rows, ledger_kpi, _st, brief_file = (
        app.handle_run_batch_audit(
            [str(po_p)],
            [str(inv_p)],
            "globex_india",
            "3-Way Match",
            False,
            False,
            "Offline Deterministic",
        )
    )
    assert isinstance(batch_state, dict), md_preview
    assert "Globex India" in batch_kpi
    assert len(table_rows) == 1
    assert len(ledger_rows) == 1
    assert "Globex India" in ledger_kpi
    assert "Prepared for Globex India" in md_preview
    assert brief_file is None

    out_pdf, out_md = app.handle_export_batch_brief(batch_state, "PDF")
    assert out_pdf and Path(out_pdf).is_file()
    assert Path(out_pdf).read_bytes().startswith(b"%PDF-")
    assert "INV-7701" in out_md

    # Switch back to default_demo and ensure Globex India's ledger row does not appear there.
    _ed, _st_md, default_rows, default_kpi, _bb, _cs, _sh = app.on_client_change(storage.DEFAULT_CLIENT_ID)
    assert all(r[2] != "INV-7701" for r in default_rows)
    assert "Globex India" not in default_kpi

