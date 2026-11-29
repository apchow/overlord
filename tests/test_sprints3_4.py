from __future__ import annotations

import csv
import io
import json
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import app
import batch_runner
import executive_brief
import inbox_watcher
import policy_engine
import storage
import structured_parser


class _FakeModels:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        return SimpleNamespace(text=json.dumps(self.payload))


class _FakeGenaiClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.models = _FakeModels(payload)


def test_gemini_structured_json_schema_and_math_safety_net(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gemini Structured JSON uses response_json_schema and deterministic math safety net overrides hallucinated total."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "1")
    structured_parser.clear_parser_cache()

    messy_bill = """
    TAX INVOICE
    Vendor: Kestrel Precision Pvt Ltd
    Supplier GSTIN: 27AAACK4321D1Z9 | Invoice No: INV-GST-900 | PO Ref: PO #900
    Invoice Date: 2026-11-20
    01 | ERP License Module     | HSN 998314 | 2  | 5,000.00 | 18% | Rs. 10,000.00
    CGST @ 9%:  Rs. 900.00
    SGST @ 9%:  Rs. 900.00
    GRAND TOTAL: Rs. 11,800.00
    """
    # Simulate Gemini hallucinating wrong total (10500 instead of 11800) while getting lines & tax right
    fake_client = _FakeGenaiClient({
        "invoice_number": "INV-GST-900",
        "po_ref": "PO #900",
        "vendor": "Kestrel Precision Pvt Ltd",
        "vendor_gstin": "27AAACK4321D1Z9",
        "buyer_gstin": "",
        "invoice_date": "2026-11-20",
        "due_date": "",
        "currency": "INR",
        "line_items": [
            {
                "description": "ERP License Module",
                "hsn_sac": "998314",
                "qty": 2,
                "unit_price": 5000.0,
                "tax_rate": 18.0,
                "cgst": 900.0,
                "sgst": 900.0,
                "igst": 0.0,
                "amount": 10000.0,
            }
        ],
        "subtotal": 10000.0,
        "tax_split": {"cgst": 900.0, "sgst": 900.0, "igst": 0.0, "total_tax": 1800.0, "place_of_supply": "MH"},
        "billed_total": 10500.0,
    })

    parsed = app.parse_invoice_document(messy_bill, use_llm=True, genai_client=fake_client)
    assert len(fake_client.models.calls) == 1
    cfg = fake_client.models.calls[0]["config"]
    assert cfg.response_mime_type == "application/json"
    assert isinstance(cfg.response_json_schema, dict)
    assert parsed["parser_mode"] == "Gemini Structured JSON"
    assert parsed["vendor_gstin"] == "27AAACK4321D1Z9"
    assert parsed["hsn_codes"] == ["998314"]
    assert parsed["tax_split"]["cgst"] == 900.0
    assert parsed["tax_split"]["sgst"] == 900.0
    # Deterministic safety net preserves regex-verified sum (10,000 + 1,800 = 11,800) instead of LLM's 10,500
    assert parsed["billed_total"] == 11800.0
    assert parsed["math_check"]["consistent"] is True


def test_scanned_image_ocr_uses_multimodal_part_bytes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Scanned PNG vendor bills invoke Gemini multimodal Part.from_bytes with structured schema."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "1")
    img_path = tmp_path / "scanned_bill.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nfakeimagebytes")

    fake_client = _FakeGenaiClient({
        "doc_type": "invoice",
        "document_number": "INV-SCAN-42",
        "po_ref": "PO #42",
        "vendor": "Sahyadri Logistics LLP",
        "vendor_gstin": "29AABCS1429B1Z1",
        "invoice_date": "2026-11-25",
        "currency": "INR",
        "canonical_text": (
            "INVOICE NO.: INV-SCAN-42 | PO REF: PO #42\n"
            "VENDOR: Sahyadri Logistics LLP | GSTIN: 29AABCS1429B1Z1\n"
            "01. Cold Chain Transit (HSN 996511) ........ ₹4,000.00\n"
            "IGST @ 18%: ₹720.00\n"
            "TOTAL DUE: ₹4,720.00"
        ),
        "line_items": [],
        "tax_split": {"cgst": 0.0, "sgst": 0.0, "igst": 720.0, "total_tax": 720.0, "place_of_supply": "KA"},
        "total_amount": 4720.0,
    })

    extracted = structured_parser.extract_scanned_document_text(img_path, genai_client=fake_client)
    assert "INV-SCAN-42" in extracted
    assert "29AABCS1429B1Z1" in extracted
    contents = fake_client.models.calls[0]["contents"]
    assert isinstance(contents, list) and len(contents) == 2
    assert contents[1].inline_data.mime_type == "image/png"


def test_offline_messy_gst_multicolumn_graph_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Offline messy multi-column GST tables parse GSTIN/HSN/CGST/SGST and flag overcharges deterministically."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    structured_parser.clear_parser_cache()
    db_path = tmp_path / "gst_graph.db"
    storage.init_db(db_path=db_path)

    po_text = (
        "PURCHASE ORDER NO.: PO #GST-301\n"
        "VENDOR: Orion Cloud India Pvt Ltd | GSTIN: 27AAACO1234K1Z2\n"
        "ISSUE DATE: 2026-11-10\n"
        "01 | Enterprise GPU Cluster | SAC 998315 | 2 | Rs. 2,000.00 | 18% | Rs. 4,000.00\n"
        "CGST (9%): Rs. 360.00\n"
        "SGST (9%): Rs. 360.00\n"
        "AUTHORIZED PO TOTAL: Rs. 4,720.00\n"
    )
    inv_text = (
        "TAX INVOICE NO.: INV-GST-301\n"
        "PO REF: PO #GST-301 | VENDOR: Orion Cloud India Pvt Ltd\n"
        "GSTIN: 27AAACO1234K1Z2 | INVOICE DATE: 2026-11-28\n"
        "01 | Enterprise GPU Cluster | SAC 998315 | 2 | Rs. 2,000.00 | 18% | Rs. 4,000.00\n"
        "02 | Setup Fee | SAC 998319 | 1 | Rs. 500.00 | 0% | Rs. 500.00\n"
        "CGST @ 9%: Rs. 360.00\n"
        "SGST @ 9%: Rs. 360.00\n"
        "GRAND TOTAL: Rs. 5,220.00\n"
    )

    final_state = app.OVERLORD_GRAPH.invoke({
        "po_text": po_text,
        "gr_image_path": app.DEFAULT_GR_IMAGE_PATH,
        "invoice_text": inv_text,
        "discrepancy": {},
        "dispute_email": "",
        "audit_mode": "3-Way Match",
        "apply_tax": False,
        "chaos_mode": False,
        "scenario_name": "GST Multi-Column Test",
        "po_data": {},
        "gr_data": {},
        "invoice_data": {},
        "status": "running",
        "custom_rule": "",
        "hot_swap_violation": {"violated": False, "rule": ""},
        "policies": policy_engine.DEFAULT_POLICIES,
        "policy_violations": [],
        "audit_id": None,
        "client_id": "gst_test",
        "db_path": str(db_path),
        "persist_to_global_ledger": False,
        "step_logs": [],
        "logs": [],
    })

    assert final_state["status"] == "flagged"
    inv_data = final_state["invoice_data"]
    assert inv_data["vendor_gstin"] == "27AAACO1234K1Z2"
    assert "998315" in inv_data["hsn_codes"]
    assert inv_data["tax_split"]["cgst"] == 360.0
    assert inv_data["tax_split"]["sgst"] == 360.0
    assert inv_data["billed_total"] == 5220.0
    assert final_state["discrepancy"]["variance"] == 500.0
    assert any("GST Split Verified" in line for line in final_state["logs"])


def test_tally_zoho_csv_columns_and_inbox_drive_gmail_watchers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Sprint 4 exports TallyPrime/Zoho CSV with balanced accounting columns and automates Folder/Drive/Gmail ingestion."""
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    structured_parser.clear_parser_cache()
    db_path = tmp_path / "sprint4.db"
    storage.init_db(db_path=db_path)
    storage.upsert_client("bharat_fintech", "Bharat FinTech Pvt Ltd", currency="INR", db_path=db_path)

    watch_root = tmp_path / "inbox"
    client_inbox = inbox_watcher.client_inbox_dir("bharat_fintech", watch_root=watch_root)
    client_inbox.mkdir(parents=True, exist_ok=True)
    export_dir = tmp_path / "exports"

    # Drop 1 clean pair and 1 GST flagged pair into synced inbox folder
    (client_inbox / "PO_101.txt").write_text(
        (
            "PURCHASE ORDER NO.: PO #101\n"
            "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
            "ISSUE DATE: 2026-11-15\n"
            "01. Cloud WAF Plan (SAC 998314) ........ ₹1,000.00\n"
            "IGST @ 18%: ₹180.00\n"
            "AUTHORIZED AMOUNT: ₹1,180.00\n"
        ),
        encoding="utf-8",
    )
    (client_inbox / "INV_101.txt").write_text(
        (
            "TAX INVOICE NO.: INV-101 | PO REF: PO #101\n"
            "VENDOR: Deccan SaaS Labs | GSTIN: 27AAACD1111F1Z3\n"
            "INVOICE DATE: 2026-11-22\n"
            "01. Cloud WAF Plan (SAC 998314) ........ ₹1,000.00\n"
            "02. Setup Fee .......................... ₹200.00\n"
            "IGST @ 18%: ₹180.00\n"
            "TOTAL DUE: ₹1,380.00\n"
        ),
        encoding="utf-8",
    )

    scan1 = inbox_watcher.scan_client_inbox_once(
        "bharat_fintech",
        source_type="folder",
        watch_dir=client_inbox,
        export_dir=export_dir,
        db_path=db_path,
    )
    assert scan1["files_ingested"] == 2
    assert scan1["pairs_audited"] == 1
    assert scan1["flagged_count"] == 1
    assert Path(scan1["pdf_path"]).read_bytes().startswith(b"%PDF-")

    tally_csv_path = Path(scan1["csv_path"])
    assert tally_csv_path.is_file()
    tally_rows = list(csv.DictReader(tally_csv_path.read_text(encoding="utf-8-sig").splitlines()))
    assert len(tally_rows) == 1
    tr = tally_rows[0]
    for col in ("GSTIN", "HSN_SAC", "PO_Ref", "Invoice_No", "Billed", "CGST", "SGST", "IGST", "Approved", "Hold_Amount", "Status"):
        assert col in tr
    assert tr["GSTIN"] == "27AAACD1111F1Z3"
    assert "998314" in tr["HSN_SAC"]
    assert float(tr["IGST"]) == 180.0
    assert float(tr["Billed"]) == 1380.0
    assert float(tr["Approved"]) + float(tr["Hold_Amount"]) == pytest.approx(float(tr["Billed"]))
    assert tr["Status"] == "FLAGGED"

    # Consolidated Batch CSV must also expose TallyPrime/Zoho import columns
    batch_csv_path_str, _ = executive_brief.export_batch_executive_brief(
        scan1["batch_result"],
        export_format="CSV",
        export_dir=export_dir,
    )
    batch_csv_rows = list(csv.DictReader(Path(batch_csv_path_str).read_text(encoding="utf-8-sig").splitlines()))
    assert batch_csv_rows[0]["GSTIN"] == "27AAACD1111F1Z3"
    assert float(batch_csv_rows[0]["Hold_Amount"]) == float(tr["Hold_Amount"])

    # Second scan of empty folder is idempotent (source files already archived to processed/)
    assert list((client_inbox / "processed").iterdir())
    scan2 = inbox_watcher.scan_client_inbox_once(
        "bharat_fintech",
        source_type="folder",
        watch_dir=client_inbox,
        export_dir=export_dir,
        db_path=db_path,
    )
    assert scan2["files_ingested"] == 0

    # Test mocked Google Drive API poll + deduplication
    drive_payloads = {
        "files?q=": json.dumps({
            "files": [{"id": "drv-po-501", "name": "PO_501.txt", "mimeType": "text/plain"}],
        }).encode("utf-8"),
        "drv-po-501": b"PURCHASE ORDER NO.: PO #501\n01. Annual Hosting ........ $500.00\nAUTHORIZED AMOUNT: $500.00\n",
    }

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            self.close()

    def _fake_drive_opener(req: Any, timeout: int = 15) -> _FakeResp:
        url = req.full_url
        if "files?q=" in url:
            return _FakeResp(drive_payloads["files?q="])
        return _FakeResp(drive_payloads["drv-po-501"])

    dl_dir = tmp_path / "drive_stage"
    drive_files_1, _ = inbox_watcher.fetch_drive_folder_files(
        "bharat_fintech",
        "FOLDER_123",
        dl_dir,
        api_key="fake-key",
        db_path=db_path,
        opener=_fake_drive_opener,
    )
    drive_files_2, _ = inbox_watcher.fetch_drive_folder_files(
        "bharat_fintech",
        "FOLDER_123",
        dl_dir,
        api_key="fake-key",
        db_path=db_path,
        opener=_fake_drive_opener,
    )
    assert len(drive_files_1) == 1
    assert len(drive_files_2) == 0

    # Test mocked Gmail IMAP attachment fetch + deduplication
    eml = EmailMessage()
    eml["Subject"] = "Monthly Invoice #992 Attachment"
    eml["Message-ID"] = "<msg-992@vendor.example>"
    eml.set_content("See attached vendor invoice.")
    eml.add_attachment(
        b"INVOICE NO.: INV-992\n01. Annual Hosting ........ $500.00\nTOTAL DUE: $500.00\n",
        maintype="text",
        subtype="plain",
        filename="INV_992.txt",
    )

    class _FakeImap:
        def __init__(self, _host: str) -> None:
            pass

        def login(self, _u: str, _p: str) -> tuple[str, list[bytes]]:
            return "OK", [b"logged in"]

        def select(self, _box: str) -> tuple[str, list[bytes]]:
            return "OK", [b"1"]

        def search(self, _cs: Any, _crit: str) -> tuple[str, list[bytes]]:
            return "OK", [b"1"]

        def fetch(self, _num: bytes, _spec: str) -> tuple[str, list[Any]]:
            return "OK", [(b"1 (RFC822)", eml.as_bytes())]

        def logout(self) -> tuple[str, list[bytes]]:
            return "BYE", []

    gmail_dir = tmp_path / "gmail_stage"
    gm1, _ = inbox_watcher.fetch_gmail_attachments(
        "bharat_fintech",
        gmail_dir,
        subject_filter="INVOICE",
        username="ap@client.com",
        app_password="app-password",
        db_path=db_path,
        imap_factory=_FakeImap,
    )
    gm2, _ = inbox_watcher.fetch_gmail_attachments(
        "bharat_fintech",
        gmail_dir,
        subject_filter="INVOICE",
        username="ap@client.com",
        app_password="app-password",
        db_path=db_path,
        imap_factory=_FakeImap,
    )
    assert len(gm1) == 1 and gm1[0].read_text(encoding="utf-8").startswith("INVOICE NO.: INV-992")
    assert len(gm2) == 0

    # Batch runner works seamlessly on GST docs too
    batch_res = batch_runner.run_batch_audit(
        po_files=[str(drive_files_1[0])],
        inv_files=[str(gm1[0])],
        client_id="bharat_fintech",
        db_path=db_path,
    )
    assert batch_res["kpis"]["total_pairs_audited"] == 1
