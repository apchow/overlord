"""Regression guard: a workspace's currency must reach every reader-facing surface.

The audit panels, the ledger and the dispute email all render bare numbers (some read them
back out of SQLite), so a ``$`` in front of an INR or EUR amount can only come from a
hardcoded literal. Each test drives the real entry point with an INR or EUR workspace and
asserts the workspace glyph arrived and no ``$`` did.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import app
import policy_engine
import storage

SCENARIO_B = "Scenario B: Short-Delivery GPU Fraud ($2,000 Overcharge)"

INR_PO = (
    "PURCHASE ORDER NO.: PO #8811\n"
    "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
    "01. Edge Compute Nodes (SAC 998314) ........ ₹8,000.00\n"
    "AUTHORIZED AMOUNT: ₹8,000.00\n"
)
INR_INV = (
    "TAX INVOICE NO.: INV-8811 | PO REF: PO #8811\n"
    "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
    "01. Edge Compute Nodes (SAC 998314) ........ ₹8,000.00\n"
    "02. Setup Fee .............................. ₹2,000.00\n"
    "TOTAL DUE: ₹10,000.00\n"
)
# No GSTIN/CGST markers here on purpose: the euro figures must be what identifies the
# document, not an Indian tax identifier.
EUR_PO = (
    "PURCHASE ORDER NO.: PO #7712\n"
    "VENDOR: Rhein Industrie GmbH\n"
    "01. Edge Compute Nodes ........ €8,000.00\n"
    "AUTHORIZED AMOUNT: €8,000.00\n"
)
EUR_INV = (
    "TAX INVOICE NO.: INV-7712 | PO REF: PO #7712\n"
    "VENDOR: Rhein Industrie GmbH\n"
    "01. Edge Compute Nodes ........ €8,000.00\n"
    "02. Setup Fee ................. €2,000.00\n"
    "TOTAL DUE: €10,000.00\n"
)


@pytest.fixture()
def workspaces(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Isolated DB with an INR and a EUR client workspace, plus offline/quiet defaults."""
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
    storage.upsert_client("bharat_fintech", "Bharat FinTech Pvt Ltd", currency="INR", db_path=db_path)
    storage.upsert_client("rhein_ag", "Rhein Industrie GmbH", currency="EUR", db_path=db_path)
    return tmp_path


def _surface(texts: list[str], marker: str) -> str:
    """The last rendered surface containing `marker` (the final frame of an audit run)."""
    matches = [t for t in texts if marker in t]
    assert matches, f"no rendered surface contained {marker!r}"
    return matches[-1]


def _audit_frame(client_id: str, po_text: str, inv_text: str) -> tuple[Any, ...]:
    steps = list(
        app.run_audit(
            SCENARIO_B,
            "3-Way Match",
            po_text_input=po_text,
            inv_text_input=inv_text,
            client_id=client_id,
        )
    )
    return steps[-1]


@pytest.mark.parametrize(
    ("client_id", "po_text", "inv_text", "currency", "glyph"),
    [
        pytest.param("bharat_fintech", INR_PO, INR_INV, "INR", "₹", id="inr"),
        pytest.param("rhein_ag", EUR_PO, EUR_INV, "EUR", "€", id="eur"),
    ],
)
def test_audit_panels_and_dispute_email_use_workspace_currency(
    workspaces: Path,
    client_id: str,
    po_text: str,
    inv_text: str,
    currency: str,
    glyph: str,
) -> None:
    final = _audit_frame(client_id, po_text, inv_text)
    assert final[9]["currency"] == currency

    texts = [item for item in final if isinstance(item, str)]
    surfaces = {
        "topbar": _surface(texts, "TOTAL RECOVERED"),
        "metrics": _surface(texts, "PO AUTHORIZED"),
        "findings": _surface(texts, "OVERCHARGE"),
        "po panel": _surface(texts, "01 / PURCHASE ORDER"),
        "invoice panel": _surface(texts, "03 / VENDOR INVOICE"),
        "dispute email": _surface(texts, "Subject:"),
    }
    for name, html in surfaces.items():
        assert glyph in html, f"{name} did not render the workspace glyph {glyph}"
        assert "$" not in html, f"{name} still contains a hardcoded dollar sign"

    # The figures themselves, not just the glyph, must be the workspace ones.
    assert f"{glyph}8,000.00" in surfaces["po panel"]
    assert f"{glyph}10,000.00" in surfaces["invoice panel"]
    assert f"{glyph}2,000.00" in surfaces["topbar"]
    assert f"{glyph}10,000.00" in surfaces["dispute email"]
    assert f"{glyph}8,000.00" in surfaces["dispute email"]


def test_ledger_rows_and_kpi_use_workspace_currency(workspaces: Path) -> None:
    storage.insert_audit_run(
        "bharat_fintech",
        {
            "po_id": "PO #8811",
            "invoice_id": "INV-8811",
            "audit_mode": "3-Way Match",
            "po_authorized": 8000.0,
            "invoice_billed": 10000.0,
            "variance": 2000.0,
            "recovered": 2000.0,
            "status": "FLAGGED",
        },
    )
    rows, total = app.build_ledger_rows_and_total("bharat_fintech")
    ledger_text = " ".join(str(cell) for row in rows for cell in row)
    assert "₹8,000.00" in ledger_text
    assert "₹10,000.00" in ledger_text
    assert "₹2,000.00" in ledger_text
    assert "$" not in ledger_text
    assert total == 2000.0

    kpi = app.render_ledger_kpi_html("bharat_fintech")
    assert "₹2,000.00" in kpi
    assert "$" not in kpi


def test_symbol_less_document_inherits_workspace_currency(workspaces: Path) -> None:
    po_html = app.render_po_html_from_text(
        "PURCHASE ORDER NO.: PO #9021\n01. Support Plan ........ 4000.00\nAUTHORIZED AMOUNT: 4000.00\n",
        currency="INR",
    )
    assert "₹4,000.00" in po_html
    assert "$" not in po_html


def test_chat_reply_is_drafted_in_workspace_currency(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "_call_gemini_safe", lambda *_a, **_kw: None)
    ctx = _audit_frame("bharat_fintech", INR_PO, INR_INV)[9]
    history, _ = app.chat_with_auditor("Why did you flag this?", [], ctx)
    reply = history[-1]["content"]
    assert "₹2,000.00" in reply
    assert "$" not in reply


def test_fallback_answer_drafts_currency_without_post_processing(workspaces: Path) -> None:
    """The offline answer path must format in the workspace currency on its own."""
    ctx = {"currency": "INR", "extra_label": "Setup Fee", "short_shipped_units": 2, "recovered": 2000.0}
    reply = app._build_xai_fallback_reply(
        "Why did you flag this?", INR_PO, "8 of 10 units delivered", INR_INV, ctx
    )
    assert "₹2,000.00" in reply
    assert "$" not in reply

    # A question that states its amount in the workspace currency is still understood.
    hypo = app._build_xai_fallback_reply(
        "What if the invoice was ₹12,000?", INR_PO, "8 of 10 units delivered", INR_INV, ctx
    )
    assert "₹4,000.00" in hypo
    assert "$" not in hypo

    euro = app._build_xai_fallback_reply(
        "Why did you flag this?",
        EUR_PO,
        "8 of 10 units delivered",
        EUR_INV,
        {**ctx, "currency": "EUR"},
    )
    assert "€2,000.00" in euro
    assert "$" not in euro


def test_chat_system_prompt_names_the_workspace_currency(
    workspaces: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, str] = {}

    def _fake(prompt: str, **kwargs: Any) -> str:
        seen["system"] = str(kwargs.get("system_instruction") or "")
        return "PO authorized ₹8,000.00 against an invoice of ₹10,000.00."

    monkeypatch.setattr(app, "_call_gemini_safe", _fake)
    ctx = _audit_frame("bharat_fintech", INR_PO, INR_INV)[9]
    history, _ = app.chat_with_auditor("Why did you flag this?", [], ctx)

    assert "INR" in seen["system"]
    assert "₹8,000.00" in seen["system"]
    assert "$" not in seen["system"]
    assert history[-1]["content"] == "PO authorized ₹8,000.00 against an invoice of ₹10,000.00."


def test_chat_path_has_no_blanket_dollar_replacement() -> None:
    """Guards the fix itself: currency is threaded into the draft, never patched in after."""
    assert not hasattr(app, "_localize_currency")
