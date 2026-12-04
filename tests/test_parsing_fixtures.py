"""Real-world-style PO / invoice layouts the parser must keep handling.

Each fixture is the text a PDF extractor would hand us. Expectations are the numbers an AP
clerk would read off the page: document id, vendor, total, and the individual line amounts.
"""
from __future__ import annotations

import pytest

import app

PO_CASES = [
    pytest.param(
        "PURCHASE ORDER\nShree Ganesh Traders Pvt Ltd  |  GSTIN: 27AABCS1234Q1Z5\n"
        "PO No: SGT/PO/2024-25/0173      Date: 14-Nov-2024\nVendor: Kaveri Office Supplies\n"
        "S.No  Description              Qty   Rate     Amount\n"
        "1     A4 Copier Paper (500 sh)  40   Rs.285.00  Rs.11,400.00\n"
        "2     Ink Cartridge HP 680      10   Rs.640.00  Rs.6,400.00\n"
        "Sub Total                                  Rs.17,800.00\nCGST 9%   Rs.1,602.00\nSGST 9%   Rs.1,602.00\n"
        "Grand Total (Max Authorized)               Rs.21,004.00\n",
        ("SGT/PO/2024-25/0173", "Kaveri Office Supplies", 21004.0, [11400.0, 6400.0]),
        id="gst-po-space-table",
    ),
    pytest.param(
        "po # : 5521   (revised)\nsupplier -> Northwind Fabricators LLC\nship to: Plant 2, Dock 4\n\n"
        "- 12 pcs steel bracket SB-20 @ $18.50 = $222.00\n- 4 pcs mounting plate MP-9 @ $41.25 = $165.00\n\n"
        "authorized total .... $387.00\n",
        ("5521", "Northwind Fabricators LLC", 387.0, [222.0, 165.0]),
        id="messy-bullets-at-rate",
    ),
    pytest.param(
        "PURCHASE ORDER NO.: PO #8850 | ISSUE DATE: 2024-11-12\nVENDOR:             CloudScale Security Corp. (VND-55019)\n"
        "  01. 1x Annual SOC2 Compliance Suite ................. $1,200.00\n  MAXIMUM AUTHORIZED AMOUNT: $1,200.00 USD\n",
        ("PO #8850", "CloudScale Security Corp.", 1200.0, [1200.0]),
        id="dot-leader-usd",
    ),
    pytest.param(
        "PO-7731\nVendor: Brightline Logistics\n"
        "01 | Freight - Mumbai to Pune | 996511 | 2 | 4500.00 | 18% | 9000.00\n"
        "02 | Loading charges | 996719 | 1 | 1500.00 | 18% | 1500.00\nGrand Total: INR 10,500.00\n",
        ("PO-7731", "Brightline Logistics", 10500.0, [9000.0, 1500.0]),
        id="pipe-table-hsn",
    ),
    pytest.param(
        "Purchase Order Number: 4500012345\nSupplier: Hartmann Industrial GmbH\n"
        "1.  Hydraulic pump HP-40    3   $1,250.00   $3,750.00\n2.  Seal kit SK-2        6   $80.00   $480.00\n"
        "PO Total: $4,230.00\n",
        ("4500012345", "Hartmann Industrial GmbH", 4230.0, [3750.0, 480.0]),
        id="numbered-multicol-dollar",
    ),
]

INVOICE_CASES = [
    pytest.param(
        "TAX INVOICE\nKaveri Office Supplies  GSTIN: 29AAACK9876M1Z2\n"
        "Invoice No: KOS/24-25/4471   Dated: 22/11/2024   Ref PO: SGT/PO/2024-25/0173\n"
        "1  A4 Copier Paper (500 sh)   40   285.00   11,400.00\n2  Ink Cartridge HP 680        10   640.00    6,400.00\n"
        "3  Express Delivery Surcharge    1  1,200.00   1,200.00\nTaxable Value   19,000.00\nCGST @9%  1,710.00\nSGST @9%  1,710.00\n"
        "TOTAL INVOICE VALUE  INR 22,420.00\n",
        ("KOS/24-25/4471", "Kaveri Office Supplies", 22420.0, [11400.0, 6400.0, 1200.0]),
        id="gst-invoice-plain-index",
    ),
    pytest.param(
        "INVOICE 88-1204\nfrom: Northwind Fabricators LLC\nre: your PO 5521\n"
        "12 pcs steel bracket SB-20 @ $18.50 = $222.00\n4 pcs mounting plate MP-9 @ $41.25 = $165.00\n"
        "rush handling = $60.00\n\nAMOUNT DUE: $447.00\n",
        ("88-1204", "Northwind Fabricators LLC", 447.0, [222.0, 165.0, 60.0]),
        id="messy-rush-fee",
    ),
    pytest.param(
        "INVOICE NO.: INV-2024-001 | DATE: 2024-11-15\nVENDOR: Apex Cognitive Systems LLC\n"
        "01. Core Cognitive License ............ $500.00\n02. Setup Fee (Post-Deployment Configuration) ....... $100.00\n"
        "INVOICE TOTAL: $600.00\n",
        ("INV-2024-001", "Apex Cognitive Systems LLC", 600.0, [500.0, 100.0]),
        id="dot-leader-setup-fee",
    ),
    pytest.param(
        "Invoice #: HL-20931\nSeller: Hartmann Industrial GmbH\n"
        "Hydraulic pump HP-40    3   $1,250.00   $3,750.00\nSeal kit SK-2        6   $80.00   $480.00\n"
        "Weekend delivery surcharge   1   $350.00   $350.00\nTotal Due: $4,580.00\n",
        ("HL-20931", "Hartmann Industrial GmbH", 4580.0, [3750.0, 480.0, 350.0]),
        id="multicol-surcharge",
    ),
]


@pytest.mark.parametrize("text,expected", PO_CASES)
def test_po_layouts(text, expected):
    po_no, vendor, total, amounts = expected
    r = app.parse_po_document(text)
    assert r["po_number"] == po_no
    assert r["vendor"] == vendor
    assert r["authorized_amount"] == total
    assert [i["amount"] for i in r["line_items"]] == amounts


@pytest.mark.parametrize("text,expected", INVOICE_CASES)
def test_invoice_layouts(text, expected):
    inv_no, vendor, total, amounts = expected
    r = app.parse_invoice_document(text)
    assert r["invoice_number"] == inv_no
    assert r["vendor"] == vendor
    assert r["billed_total"] == total
    assert [i["amount"] for i in r["line_items"]] == amounts


def test_gst_surcharge_is_flagged_per_line_not_just_as_a_total_mismatch(monkeypatch):
    monkeypatch.setenv("OVERLORD_LIVE_LLM", "0")
    po = app.parse_po_document(PO_CASES[0].values[0])
    inv = app.parse_invoice_document(INVOICE_CASES[0].values[0])
    names = [i["description"].lower() for i in inv["line_items"]]
    assert any("surcharge" in n for n in names)
    assert po["authorized_amount"] < inv["billed_total"]


@pytest.mark.parametrize(
    "text,total,amounts",
    [
        pytest.param("Rechnung Nr: 4411\nVendor: Müller GmbH\nWartung  2  € 300,00  € 600,00\nTotal: € 600,00\n", 600.0, [600.0], id="euro-decimal-comma"),
        pytest.param("Invoice No: E-1\nVendor: Köln AG\nAnlage ........ € 1.234,56\nTotal: € 1.234,56\n", 1234.56, [1234.56], id="euro-thousands-and-comma"),
        pytest.param("Invoice No: N-55\nVendor: Plain Co\nItem A .......... 400.00\nItem B .......... 100.00\nTotal 500.00\n", 500.0, [400.0, 100.0], id="no-currency-symbol"),
        pytest.param("Invoice No: U-1\nVendor: US Co\nSvc ........ $1,234.56\nTotal: $1,234.56\n", 1234.56, [1234.56], id="us-format-untouched"),
    ],
)
def test_number_formats_never_misread_amounts(text, total, amounts):
    """A decimal comma must not be read as a thousands separator (600,00 -> 60000 is a 100x error),
    and an amount without a currency symbol must not silently become zero."""
    r = app.parse_invoice_document(text)
    assert r["billed_total"] == total
    assert [i["amount"] for i in r["line_items"]] == amounts
