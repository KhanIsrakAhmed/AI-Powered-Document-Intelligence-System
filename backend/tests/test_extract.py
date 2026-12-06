"""AI/rule extraction: number & date parsing, field extraction, no invented values,
multi-invoice segmentation, LLM grounding (hallucination guard) and merge."""
import pytest

from app.extract import extract_rules, parse_amount, parse_date, split_invoices
from app.ingest import Page
from app.llm import ground, merge

SAMPLE = """Acme Supplies Ltd                                              INVOICE
12 Industrial Road, Dhaka
Bill To:                                                     Invoice No: INV-00042
Wayne Enterprises                                            Date: 15/03/2024
                                                             Due Date: 2024-04-15
Description                                   Qty     Unit Price      Amount
A4 Copy Paper (box)                             10         24.50      245.00
Laser Toner Cartridge                            2         89.00      178.00
                                         Subtotal                     423.00
                                         VAT (15%)                     63.45
                                         Total                     €486.45
"""


@pytest.mark.parametrize("s,v", [("1,234.56", 1234.56), ("$1,234.56", 1234.56), ("1.234,56", 1234.56),
                                 ("(12.00)", -12.0), ("€ 99", 99.0), ("3.372.58", 3372.58), ("1O0.5O", 100.5),
                                 ("abc", None), ("", None)])
def test_parse_amount(s, v):
    assert parse_amount(s) == v


@pytest.mark.parametrize("s,iso", [("2024-03-15", "2024-03-15"), ("15/03/2024", "2024-03-15"),
                                   ("March 15, 2024", "2024-03-15"), ("15 Mar 2024", "2024-03-15"),
                                   ("15Mar2024", "2024-03-15"), ("June 16.2025", "2025-06-16"),
                                   ("31/02/2024", None)])
def test_parse_date(s, iso):
    assert parse_date(s)[0] == iso


def test_ambiguous_date_has_lower_confidence():
    assert parse_date("03/04/2024")[1] < parse_date("2024-04-03")[1]


def test_extract_all_fields():
    d, c = extract_rules(SAMPLE)
    assert d["invoice_number"] == "INV-00042"
    assert d["invoice_date"] == "2024-03-15"            # not the due date
    assert d["supplier_name"] == "Acme Supplies Ltd"
    assert d["customer_name"] == "Wayne Enterprises"
    assert (d["subtotal"], d["tax"], d["total"], d["currency"]) == (423.0, 63.45, 486.45, "EUR")
    assert [i["amount"] for i in d["line_items"]] == [245.0, 178.0]
    assert d["line_items"][0] == {"description": "A4 Copy Paper (box)", "quantity": 10.0,
                                  "unit_price": 24.5, "amount": 245.0}
    assert c["total"] >= 0.95                           # arithmetic agreement boosts confidence


def test_missing_values_are_none_not_invented():
    d, c = extract_rules("Some letter\nwith no invoice content at all\nRegards")
    for f in ("invoice_number", "invoice_date", "customer_name", "subtotal", "tax", "total", "currency"):
        assert d[f] is None and c[f] == 0.0
    assert d["line_items"] == []


def test_tax_id_is_not_tax_amount():
    d, _ = extract_rules("VAT No: GB123456789\nInvoice No: A-123\nTotal   100.00")
    assert d["tax"] is None and d["total"] == 100.0


def test_split_multi_invoice_pdf():
    other = SAMPLE.replace("INV-00042", "INV-00043")
    cont = "Terms and conditions continued from previous page"
    pages = [Page(1, SAMPLE, "text"), Page(2, cont, "text"), Page(3, other, "text")]
    groups = split_invoices(pages)
    assert [g["number"] for g in groups] == ["INV-00042", "INV-00043"]
    assert [p.page_no for p in groups[0]["pages"]] == [1, 2]


def test_llm_grounding_drops_hallucinations():
    raw = {"invoice_number": "INV-00042", "invoice_date": "2024-03-15", "supplier_name": "Acme Supplies Ltd",
           "customer_name": "Gotham City Council",        # not in the text -> dropped
           "subtotal": 423.0, "tax": 63.45, "total": 999.99,  # 999.99 not printed -> dropped
           "currency": "EUR",
           "line_items": [{"description": "A4 Copy Paper (box)", "quantity": 10, "unit_price": 24.5, "amount": 245},
                          {"description": "Invisible item", "quantity": 1, "unit_price": 1, "amount": 77777}]}
    data, flags = ground(raw, SAMPLE)
    assert data["customer_name"] is None and data["total"] is None
    assert data["invoice_number"] == "INV-00042" and data["subtotal"] == 423.0
    assert data["line_items"][0]["amount"] == 245.0
    assert len(data["line_items"]) == 1          # the invented item is dropped entirely


def test_merge_prefers_agreement():
    rules, rconf = extract_rules(SAMPLE)
    llm, flags = ground({**{k: rules[k] for k in rules}, "customer_name": None}, SAMPLE)
    data, conf = merge(rules, rconf, llm, flags)
    assert conf["total"] == 0.99 and data["customer_name"] == "Wayne Enterprises"


def test_llm_call_is_grounded(monkeypatch):
    import json
    from app import config, llm

    class R:
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": json.dumps(
                {"invoice_number": "INV-00042", "total": 486.45, "supplier_name": "Made Up Corp"})}}]}

    monkeypatch.setattr(config, "LLM_BASE_URL", "http://fake")
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: R())
    data, flags = llm.llm_extract(SAMPLE)
    assert data["invoice_number"] == "INV-00042" and data["total"] == 486.45
    assert data["supplier_name"] is None and flags["supplier_name"] is False
