"""System #4 step 6: risk columns at the end of the Tally / Zoho CSV."""
from __future__ import annotations

import csv
import io

import executive_brief

BASE_COLUMNS = [
    "Client_Name", "Voucher_Date", "Voucher_Type", "PO_Ref", "Invoice_No",
    "Invoice_Date", "Vendor", "GSTIN", "HSN_SAC", "Currency",
    "Subtotal", "CGST", "SGST", "IGST", "Total_Tax",
    "Billed", "Approved", "Hold_Amount", "Status",
    "Ledger_Account", "Tax_Ledger", "Narration",
]


def _batch(rows: list[dict]) -> dict:
    return {"per_invoice_rows": rows, "currency": "INR", "client_name": "Acme", "generated_at_utc": "2026-12-25T00:00:00"}


def test_risk_columns_come_after_the_existing_import_columns():
    row = {
        "po_id": "PO-1", "invoice_id": "INV-1", "vendor": "Acme", "invoice_billed": 118.0, "po_authorized": 118.0,
        "status": "CLEARED", "cgst": 9.0, "sgst": 9.0,
        "risk": {"score": 30, "band": "MEDIUM", "reasons": [{"code": "GSTIN_INVALID"}, {"code": "GSTIN_INVALID"}]},
    }
    text = executive_brief.render_tally_zoho_csv(_batch([row, {"po_id": "PO-2", "status": "FLAGGED"}]))
    reader = csv.DictReader(io.StringIO(text))
    assert reader.fieldnames == [*BASE_COLUMNS, "Risk_Score", "Risk_Band", "Risk_Reasons"]
    first, second = list(reader)
    assert (first["Risk_Score"], first["Risk_Band"], first["Risk_Reasons"]) == ("30", "MEDIUM", "GSTIN_INVALID")
    assert first["Approved"] == "118.0" and first["Hold_Amount"] == "0.0"
    # A row from before System #4 (no risk) still exports, with the new columns left empty.
    assert (second["Risk_Score"], second["Risk_Band"], second["Risk_Reasons"]) == ("", "", "")


def test_single_audit_export_carries_its_risk():
    brief = {"po_id": "PO-9", "inv_id": "INV-9", "invoice_billed": 50.0, "top_3_exceptions": [],
             "risk": {"score": 5, "band": "LOW", "reasons": []}}
    rows = list(csv.DictReader(io.StringIO(executive_brief.render_tally_zoho_csv(brief))))
    assert (rows[0]["Risk_Score"], rows[0]["Risk_Band"]) == ("5", "LOW")
