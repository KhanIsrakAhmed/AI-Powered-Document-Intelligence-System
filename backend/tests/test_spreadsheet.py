"""Spreadsheet parsing: XLSX multi-sheet, header-row detection, line-level grouping,
column synonyms, XLS, CSV delimiters and encodings."""
import pandas as pd
import pytest

from app.ingest import IngestError, ingest
from app.tables import map_columns, table_invoices


def test_column_synonyms():
    m = map_columns(["Inv #", "Bill Date", "Vendor Name", "Client", "Net Amount", "VAT", "Grand Total", "CCY"])
    assert m == {"invoice_number": "Inv #", "invoice_date": "Bill Date", "supplier_name": "Vendor Name",
                 "customer_name": "Client", "subtotal": "Net Amount", "tax": "VAT", "total": "Grand Total",
                 "currency": "CCY"}


def test_xlsx_multiple_sheets_and_offset_header(tmp_path):
    p = tmp_path / "x.xlsx"
    with pd.ExcelWriter(p) as w:
        pd.DataFrame([["Report title"], [None]]).to_excel(w, sheet_name="A", index=False, header=False)
        pd.DataFrame([{"Invoice No": "INV-1", "Date": "2024-05-01", "Supplier": "Acme Ltd", "Customer": "Beta",
                       "Subtotal": 100, "Tax": 10, "Total": 110, "Currency": "usd"}]).to_excel(
            w, sheet_name="A", index=False, startrow=2)
        pd.DataFrame([{"Invoice Number": "INV-2", "Description": "Widget", "Qty": 2, "Unit Price": 5,
                       "Amount": 10, "Total": 10},
                      {"Invoice Number": "INV-2", "Description": "Gadget", "Qty": 1, "Unit Price": 3,
                       "Amount": 3, "Total": 10}]).to_excel(w, sheet_name="B", index=False)
    pages, tables = ingest(p, "xlsx")
    assert [t.sheet for t in tables] == ["A", "B"]
    a = table_invoices(tables[0])
    assert a[0][0]["invoice_number"] == "INV-1" and a[0][0]["total"] == 110 and a[0][0]["currency"] == "USD"
    assert a[0][0]["invoice_date"] == "2024-05-01"
    b = table_invoices(tables[1])
    assert len(b) == 1 and len(b[0][0]["line_items"]) == 2 and b[0][2] == "sheet 'B' rows 2-3"


def test_xls_legacy(tmp_path):
    import xlwt
    wb = xlwt.Workbook()
    ws = wb.add_sheet("S")
    for j, h in enumerate(["Invoice No", "Supplier", "Total"]):
        ws.write(0, j, h)
    for j, v in enumerate(["X-100", "Acme", 99.5]):
        ws.write(1, j, v)
    p = tmp_path / "l.xls"
    wb.save(str(p))
    _, tables = ingest(p, "xls")
    inv = table_invoices(tables[0])[0][0]
    assert inv["invoice_number"] == "X-100" and inv["total"] == 99.5


def test_csv_semicolon_european_cp1252(tmp_path):
    p = tmp_path / "e.csv"
    p.write_bytes("Invoice No;Supplier;Total;Currency\nA-1;Société Générale;1.234,50;EUR\n".encode("cp1252"))
    _, tables = ingest(p, "csv")
    inv = table_invoices(tables[0])[0][0]
    assert inv["supplier_name"] == "Société Générale" and inv["total"] == 1234.5


def test_unrecognised_sheet_yields_no_invoices(tmp_path):
    p = tmp_path / "n.csv"
    p.write_text("Name,Age\nBob,3\n")
    _, tables = ingest(p, "csv")
    assert table_invoices(tables[0]) == []


def test_spreadsheet_without_table_fails(tmp_path):
    p = tmp_path / "e.csv"
    p.write_text("1\n2\n3\n")
    with pytest.raises(IngestError):
        ingest(p, "csv")
