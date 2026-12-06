"""Generate a labeled evaluation dataset of synthetic invoices in every supported format.

Ground truth = the values printed on each document (labels.json). The set deliberately
contains: 3 PDF layouts, scanned/noisy/rotated pages, low-quality JPEGs, multi-page TIFF,
a multi-invoice PDF, multi-sheet XLSX, XLS, CSV, arithmetic errors, missing fields,
duplicates, PDF<->Excel copies (one with a disagreeing total) and corrupted files.

usage: python scripts/gen_dataset.py [out_dir] [--big]   (--big adds a 1000-page PDF)
"""
import io
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import fitz
import numpy as np
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

R = random.Random(42)
SUPPLIERS = ["Acme Supplies Ltd", "Northwind Traders", "Globex Corporation", "Bengal Steel Industries",
             "Dhaka Office Solutions", "Blue River Logistics LLC", "Contoso Pharma GmbH", "Initech Services Inc",
             "Sunrise Textiles Pvt Ltd", "Pioneer Electronics Co.", "Green Leaf Organics", "Atlas Engineering PLC"]
CUSTOMERS = ["Umbrella Retail Group", "Stark Industries", "Wayne Enterprises", "Meghna Foods Ltd",
             "Padma Construction", "Hooli Technologies", "Vandelay Imports", "Soylent Foods Inc",
             "Cyberdyne Systems", "Tyrell Corporation"]
PRODUCTS = [("A4 Copy Paper (box)", 24.5), ("Laser Toner Cartridge", 89.0), ("Office Chair Ergonomic", 215.0),
            ("Network Switch 24-port", 340.0), ("Consulting Services (hour)", 120.0), ("Steel Rod 12mm", 15.75),
            ("Cotton Fabric Roll", 62.4), ("Freight Charges", 450.0), ("Software License Annual", 1200.0),
            ("Paracetamol 500mg (pack)", 3.2), ("LED Panel Light", 28.9), ("Maintenance Visit", 95.0),
            ("USB-C Docking Station", 149.99), ("Packaging Boxes (100)", 38.0), ("Organic Rice 25kg", 41.5)]
CURRENCIES = [("USD", "$"), ("EUR", "€"), ("GBP", "£"), ("BDT", "Tk"), ("USD", "$")]
TAX_RATES = [0.05, 0.075, 0.10, 0.15, 0.20, 0.0]


def money(v):
    return f"{v:,.2f}"


def make_invoice(i, error=None, missing=None):
    cur, sym = R.choice(CURRENCIES)
    items = []
    for p, price in R.sample(PRODUCTS, R.randint(1, 6)):
        q = R.choice([1, 2, 3, 4, 5, 10, 12, 20, 25])
        items.append({"description": p, "quantity": float(q), "unit_price": price, "amount": round(q * price, 2)})
    subtotal = round(sum(it["amount"] for it in items), 2)
    rate = R.choice(TAX_RATES)
    tax = round(subtotal * rate, 2)
    total = round(subtotal + tax, 2)
    issues = []
    if error == "total":
        total = round(total + R.choice([10, 100, 55.5]), 2)
        issues.append("total_mismatch")
    if error == "line":
        items[0]["amount"] = round(items[0]["amount"] + 20, 2)
        issues.append("line_math_error")
        # keep subtotal = printed lines so only the line is wrong
        subtotal = round(sum(it["amount"] for it in items), 2)
        tax = round(subtotal * rate, 2)
        total = round(subtotal + tax, 2)
    d = date(2024, 1, 1) + timedelta(days=R.randint(0, 600))
    fmt = R.choice(["INV-{:05d}", "{:06d}", "BIL/2024/{:04d}", "INV{:04d}-A"])
    inv = {"invoice_number": fmt.format(1000 + i), "invoice_date": d.isoformat(),
           "supplier_name": R.choice(SUPPLIERS), "customer_name": R.choice(CUSTOMERS),
           "subtotal": subtotal, "tax": tax if rate else None, "total": total, "currency": cur,
           "line_items": items, "_symbol": sym, "_rate": rate, "_expected_issues": issues}
    if missing:
        inv[missing] = None
        inv["_expected_issues"].append("missing_field")
    return inv


def fmt_date(d, style, cur):
    dd = date.fromisoformat(d)
    if style == 0:
        return d
    if style == 1:
        return dd.strftime("%m/%d/%Y") if cur == "USD" else dd.strftime("%d/%m/%Y")
    if style == 2:
        return dd.strftime("%B %d, %Y")
    return dd.strftime("%d %b %Y")


# ------------------------------------------------------------------ PDF layouts
def draw(c, inv, layout):
    W, H = A4
    cur, sym = inv["currency"], inv["_symbol"]
    ds = fmt_date(inv["invoice_date"], R.randint(0, 3), cur)
    y = H - 60
    if layout == 0:
        c.setFont("Helvetica-Bold", 18)
        if inv["supplier_name"]:
            c.drawString(50, y, inv["supplier_name"])
        c.drawRightString(W - 50, y, "INVOICE")
        c.setFont("Helvetica", 9)
        c.drawString(50, y - 16, "12 Industrial Road, Dhaka 1207  |  accounts@example.com")
        c.setFont("Helvetica", 10)
        c.drawRightString(W - 50, y - 40, f"Invoice No: {inv['invoice_number']}")
        c.drawRightString(W - 50, y - 55, f"Date: {ds}")
        c.drawRightString(W - 50, y - 70, f"Due Date: {fmt_date(inv['invoice_date'], 0, cur)[:8]}28")
        c.setFont("Helvetica-Bold", 10)
        c.drawString(50, y - 40, "Bill To:")
        c.setFont("Helvetica", 10)
        if inv["customer_name"]:
            c.drawString(50, y - 55, inv["customer_name"])
        c.drawString(50, y - 70, "45 Harbour Street")
        cols, heads = [50, 330, 400, 480], ["Description", "Qty", "Unit Price", "Amount"]
        labels = ("Subtotal", f"Tax ({inv['_rate'] * 100:g}%)", "Total")
    elif layout == 1:
        c.setFont("Helvetica-Bold", 22)
        c.drawString(50, y, "Invoice")
        c.setFont("Helvetica", 10)
        c.drawString(50, y - 35, "From:")
        c.drawString(300, y - 35, "Bill To:")
        if inv["supplier_name"]:
            c.drawString(50, y - 50, inv["supplier_name"])
        if inv["customer_name"]:
            c.drawString(300, y - 50, inv["customer_name"])
        c.drawString(50, y - 65, "VAT No: GB123456789")
        c.drawString(50, y - 95, f"Invoice # {inv['invoice_number']}")
        c.drawString(300, y - 95, f"Issue Date: {ds}")
        c.drawString(50, y - 110, f"Currency: {cur}")
        cols, heads = [50, 320, 390, 470], ["Item", "Quantity", "Rate", "Line Total"]
        labels = ("Net Amount", f"VAT {inv['_rate'] * 100:g}%", "Grand Total")
        y -= 40
    else:
        c.setFont("Helvetica-Bold", 16)
        c.drawCentredString(W / 2, y, "TAX INVOICE")
        c.setFont("Helvetica", 10)
        if inv["supplier_name"]:
            c.drawString(50, y - 30, f"Supplier: {inv['supplier_name']}")
        if inv["customer_name"]:
            c.drawString(50, y - 45, f"Customer: {inv['customer_name']}")
        c.drawString(360, y - 30, f"Inv. No.: {inv['invoice_number']}")
        c.drawString(360, y - 45, f"Invoice Date: {ds}")
        c.drawString(360, y - 60, "Payment Terms: 30 days")
        cols, heads = [50, 330, 400, 480], ["Particulars", "Qty", "Unit Price", "Amount"]
        labels = ("Sub Total", "GST", "Amount Due")
    ty = y - 140
    c.setFont("Helvetica-Bold", 10)
    for x, h in zip(cols, heads):
        (c.drawString if x == 50 else c.drawRightString)(x if x == 50 else x + 60, ty, h)
    c.line(50, ty - 5, W - 50, ty - 5)
    c.setFont("Helvetica", 10)
    for it in inv["line_items"]:
        ty -= 18
        c.drawString(50, ty, it["description"])
        c.drawRightString(cols[1] + 60, ty, f"{it['quantity']:g}")
        c.drawRightString(cols[2] + 60, ty, money(it["unit_price"]))
        c.drawRightString(cols[3] + 60, ty, money(it["amount"]))
    ty -= 12
    c.line(300, ty, W - 50, ty)
    rows = [(labels[0], inv["subtotal"])]
    if inv["tax"] is not None:
        rows.append((labels[1], inv["tax"]))
    rows.append((labels[2], inv["total"]))
    for lab, val in rows:
        ty -= 18
        if val is None:
            continue
        c.setFont("Helvetica-Bold" if lab == labels[2] else "Helvetica", 10)
        c.drawString(330, ty, lab)
        txt = (f"{sym}{money(val)}" if sym != "Tk" else f"Tk {money(val)}") if lab == labels[2] else money(val)
        if lab == labels[2] and layout == 2:
            txt = f"{cur} {money(val)}"
        c.drawRightString(cols[3] + 60, ty, txt)
    c.setFont("Helvetica", 8)
    c.drawString(50, 60, "Thank you for your business. Please pay within 30 days.")


def pdf_bytes(invs, layout=None):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for inv in invs:
        draw(c, inv, inv.get("_layout", layout if layout is not None else R.randint(0, 2)))
        c.showPage()
    c.save()
    return buf.getvalue()


def degrade(img, level):
    """Simulate a scan/phone photo: rotation, blur, noise, low contrast."""
    img = img.convert("L")
    ang = R.uniform(-2.5, 2.5) * level
    img = img.rotate(ang, expand=True, fillcolor=255, resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(0.5 + 0.5 * level))
    arr = np.asarray(img).astype(np.float32)
    arr = arr * (0.85 - 0.1 * level) + 30 * level           # low contrast, grey paper
    arr += np.random.default_rng(R.randint(0, 9999)).normal(0, 6 + 6 * level, arr.shape)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def render(pdf, dpi=150, page=0):
    doc = fitz.open(stream=pdf, filetype="pdf")
    pix = doc.load_page(page).get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def clean(inv):
    return {k: v for k, v in inv.items() if not k.startswith("_")}


def main(out, big=False):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    labels = {}
    n = [0]

    def nxt(**kw):
        n[0] += 1
        inv = make_invoice(n[0], **kw)
        inv["_layout"] = n[0] % 3
        return inv

    def rec(name, invs, **extra):
        labels[name] = {"expect_fail": False, "invoices": [
            {**clean(i), "expected_issues": i["_expected_issues"]} for i in invs], **extra}

    # 1) digital single-invoice PDFs (with injected errors / missing fields)
    specials = {2: dict(error="total"), 5: dict(error="line"), 7: dict(missing="customer_name"),
                9: dict(error="total"), 11: dict(missing="supplier_name")}
    digital = []
    for k in range(12):
        inv = nxt(**specials.get(k, {}))
        digital.append(inv)
        name = f"digital_{k + 1:02d}.pdf"
        (out / name).write_bytes(pdf_bytes([inv]))
        rec(name, [inv])

    # 2) duplicate: same invoice re-sent as another PDF
    dup = dict(digital[0])
    dup["_expected_issues"] = ["duplicate_invoice"]
    (out / "digital_resent_copy.pdf").write_bytes(pdf_bytes([dup]))
    rec("digital_resent_copy.pdf", [dup])

    # 3) multi-invoice PDF (10 invoices, 10 pages)
    multi = [nxt() for _ in range(10)]
    (out / "batch_10_invoices.pdf").write_bytes(pdf_bytes(multi))
    rec("batch_10_invoices.pdf", multi)

    # 4) scanned PDFs (image-only pages), increasing degradation
    for k in range(6):
        inv = nxt()
        img = degrade(render(pdf_bytes([inv]), dpi=150), level=k / 5)
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        b = io.BytesIO()
        img.save(b, "JPEG", quality=70)
        page.insert_image(page.rect, stream=b.getvalue())
        name = f"scanned_{k + 1:02d}.pdf"
        doc.save(out / name)
        rec(name, [inv], quality=f"degradation {k / 5:.1f}")

    # 5) images: PNG, low-quality JPG, multi-page TIFF
    for k in range(4):
        inv = nxt()
        degrade(render(pdf_bytes([inv]), dpi=130), 0.3).save(out / f"photo_{k + 1:02d}.png")
        rec(f"photo_{k + 1:02d}.png", [inv])
    for k in range(4):
        inv = nxt()
        degrade(render(pdf_bytes([inv]), dpi=110), 0.6).save(out / f"lowq_{k + 1:02d}.jpg", quality=35)
        rec(f"lowq_{k + 1:02d}.jpg", [inv], quality="low (110dpi, jpeg q35, blur, noise)")
    tif_invs = [nxt(), nxt()]
    frames = [degrade(render(pdf_bytes([i]), dpi=150), 0.2) for i in tif_invs]
    frames[0].save(out / "scan_2pages.tiff", save_all=True, append_images=frames[1:], compression="tiff_lzw")
    rec("scan_2pages.tiff", tif_invs)

    # 6) spreadsheets. Some rows are the SAME invoices as PDFs (pdf<->excel cross verification)
    import pandas as pd
    xl_invs = [nxt() for _ in range(6)]
    cross = [dict(digital[1]), dict(digital[3]), dict(multi[0])]
    cross_mismatch = dict(digital[4])
    cross_mismatch["total"] = round(cross_mismatch["total"] + 99.0, 2)   # ERP total disagrees with PDF
    cross_mismatch["_expected_issues"] = ["total_mismatch"]
    for c_ in cross:
        c_["_expected_issues"] = []
    header_rows = xl_invs[:3] + cross + [cross_mismatch]
    df1 = pd.DataFrame([{"Invoice No": i["invoice_number"], "Invoice Date": i["invoice_date"],
                         "Supplier": i["supplier_name"], "Customer": i["customer_name"],
                         "Subtotal": i["subtotal"], "Tax": i["tax"], "Total": i["total"],
                         "Currency": i["currency"]} for i in header_rows])
    lines = []
    for i in xl_invs[3:]:
        for it in i["line_items"]:
            lines.append({"Invoice Number": i["invoice_number"], "Date": i["invoice_date"],
                          "Vendor": i["supplier_name"], "Client": i["customer_name"],
                          "Description": it["description"], "Qty": it["quantity"], "Unit Price": it["unit_price"],
                          "Amount": it["amount"], "Subtotal": i["subtotal"], "Tax": i["tax"],
                          "Grand Total": i["total"], "Currency": i["currency"]})
    df2 = pd.DataFrame(lines)
    with pd.ExcelWriter(out / "erp_export.xlsx", engine="openpyxl") as w:
        # title rows above the header to test header detection
        pd.DataFrame([["ERP export - Q2"], [None]]).to_excel(w, sheet_name="Invoices", index=False, header=False)
        df1.to_excel(w, sheet_name="Invoices", index=False, startrow=2)
        df2.to_excel(w, sheet_name="Line Items", index=False)
        pd.DataFrame({"Notes": ["generated", "test"]}).to_excel(w, sheet_name="Notes", index=False)
    lab_rows = header_rows + xl_invs[3:]
    for i in xl_invs[:3] + cross + [cross_mismatch]:
        i["line_items"] = []
    labels["erp_export.xlsx"] = {"expect_fail": False, "invoices": [
        {**clean(i), "expected_issues": i["_expected_issues"]} for i in lab_rows]}

    xls_invs = [nxt() for _ in range(4)]
    import xlwt
    wb = xlwt.Workbook()
    ws = wb.add_sheet("Sheet1")
    hdr = ["Inv #", "Date", "Vendor Name", "Customer Name", "Net Amount", "VAT", "Total Amount", "Currency"]
    for j, h in enumerate(hdr):
        ws.write(0, j, h)
    for r_, i in enumerate(xls_invs, 1):
        for j, v in enumerate([i["invoice_number"], i["invoice_date"], i["supplier_name"], i["customer_name"],
                               i["subtotal"], i["tax"], i["total"], i["currency"]]):
            if v is not None:
                ws.write(r_, j, v)
    wb.save(str(out / "legacy_ledger.xls"))
    for i in xls_invs:
        i["line_items"] = []
    rec("legacy_ledger.xls", xls_invs)

    csv_invs = [nxt() for _ in range(5)]
    csv_invs[2]["total"] = round(csv_invs[2]["total"] + 10, 2)
    csv_invs[2]["_expected_issues"] = ["total_mismatch"]
    pd.DataFrame([{"invoice_number": i["invoice_number"], "invoice_date": i["invoice_date"],
                   "supplier_name": i["supplier_name"], "customer_name": i["customer_name"],
                   "subtotal": i["subtotal"], "tax": i["tax"], "total": i["total"], "currency": i["currency"]}
                  for i in csv_invs]).to_csv(out / "payables.csv", index=False)
    for i in csv_invs:
        i["line_items"] = []
    rec("payables.csv", csv_invs)

    # 7) corrupted / invalid files -> must fail gracefully
    good = (out / "digital_01.pdf").read_bytes()
    (out / "corrupt_truncated.pdf").write_bytes(good[: len(good) // 3])
    (out / "corrupt_random.png").write_bytes(bytes(R.getrandbits(8) for _ in range(4000)))
    (out / "fake_pdf.pdf").write_bytes(b"This is just a text file pretending to be a PDF")
    (out / "corrupt_sheet.xlsx").write_bytes(b"PK\x03\x04" + bytes(500))
    for name in ("corrupt_truncated.pdf", "corrupt_random.png", "fake_pdf.pdf", "corrupt_sheet.xlsx"):
        labels[name] = {"expect_fail": True, "invoices": []}

    if big:
        invs = [make_invoice(5000 + k) for k in range(1000)]
        (out.parent / "perf").mkdir(exist_ok=True)
        (out.parent / "perf" / "big_1000_pages.pdf").write_bytes(pdf_bytes(invs))

    (out / "labels.json").write_text(json.dumps(labels, indent=1, default=str))
    total_inv = sum(len(v["invoices"]) for v in labels.values())
    print(f"wrote {len(labels)} files, {total_inv} labeled invoices -> {out}")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(args[0] if args else Path(__file__).resolve().parent.parent / "dataset" / "eval", "--big" in sys.argv)
