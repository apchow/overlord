"""System #4 step 10: what gets boxed on the invoice, and where (standard library + Pillow)."""
from __future__ import annotations

from pathlib import Path

import review_boxes


def _run(code: str, detail: str, **extra) -> dict:
    return {"invoice_id": "INV-301", "vendor_gstin": "27AAPFU0939F1ZV", "status": "FLAGGED",
            "invoice_billed": 1400.0, "risk": {"reasons": [{"code": code, "detail": detail}]}, **extra}


WORDS = [{"width": 595, "height": 842, "words": [
    [50, 60, 120, 72, "TAX"], [122, 60, 180, 72, "INVOICE"], [200, 60, 260, 72, "INV-301"],
    [50, 90, 110, 102, "GSTIN:"], [112, 90, 230, 102, "27AAPFU0939F1ZV"],
    [50, 300, 110, 312, "TOTAL"], [112, 300, 150, 312, "DUE:"], [152, 300, 220, 312, "₹1,400.00"],
]}]


def test_terms_follow_the_triggered_rules():
    assert review_boxes.highlight_terms(_run("DUPLICATE_INVOICE", "seen before"))[0]["term"] == "INV-301"
    math = review_boxes.highlight_terms(_run("MATH_MISMATCH", "INVOICE lines 1,000.00 + tax 0.00 = 1,000.00, but the document says 1,400.00."))
    assert [t["term"] for t in math] == ["1400.00"]
    gst = review_boxes.highlight_terms(_run("GSTIN_INVALID", "bad checksum"))
    assert gst[0]["term"] == "27AAPFU0939F1ZV"
    held = review_boxes.highlight_terms({"status": "FLAGGED", "invoice_billed": 1400, "violations": [{"rule_id": "POL-1"}]})
    assert held == [{"term": "1400.00", "kind": "amount", "code": "HELD_TOTAL"}]
    assert review_boxes.highlight_terms({"status": "CLEARED", "invoice_billed": 1400}) == []


def test_boxes_land_on_the_matching_words():
    terms = review_boxes.highlight_terms(_run("MATH_MISMATCH", "the document says 1,400.00.")) + \
        review_boxes.highlight_terms(_run("DUPLICATE_INVOICE", ""))
    boxes = review_boxes.find_boxes(WORDS, terms)
    assert {b["code"]: b["rect"] for b in boxes} == {
        "MATH_MISMATCH": [152.0, 300.0, 220.0, 312.0], "DUPLICATE_INVOICE": [200.0, 60.0, 260.0, 72.0]}


def test_multi_word_terms_join_neighbouring_words():
    pages = [{"words": [[10, 10, 40, 20, "INV"], [42, 10, 70, 20, "-"], [72, 10, 100, 20, "301"]]}]
    boxes = review_boxes.find_boxes(pages, [{"term": "INV-301", "kind": "text", "code": "X"}])
    assert boxes == [{"page": 0, "rect": [10.0, 10.0, 100.0, 20.0], "term": "INV-301", "code": "X"}]
    assert review_boxes.find_boxes(pages, [{"term": "INV-999", "kind": "text", "code": "X"}]) == []


def test_words_round_trip_and_draw(tmp_path: Path):
    from PIL import Image

    src = tmp_path / "abc.pdf"
    src.write_bytes(b"%PDF")
    review_boxes.save_words(src, WORDS)
    assert review_boxes.load_words(src) == WORDS
    assert review_boxes.load_words(tmp_path / "missing.pdf") == []
    png = tmp_path / "abc.page1.png"
    Image.new("RGB", (300, 400), "white").save(png)
    out = review_boxes.draw_boxes(png, [{"page": 0, "rect": [10, 10, 50, 20]}], scale=2.0)
    with Image.open(out) as img:
        assert img.getpixel((20, 18)) == review_boxes.BOX_COLOR  # top edge of the box at 2x
        assert img.getpixel((60, 30)) == (255, 255, 255)  # inside stays white


def test_text_source_marks_terms_and_escapes():
    html = review_boxes.mark_text_html("<b>TOTAL</b> ₹1,400.00 ref INV-301",
                                       [{"term": "1400.00", "kind": "amount", "code": "M"},
                                        {"term": "inv-301", "kind": "text", "code": "D"}])
    assert "&lt;b&gt;" in html
    assert '<mark class="ov-review-hit">₹1,400.00</mark>' in html
    assert '<mark class="ov-review-hit">INV-301</mark>' in html
