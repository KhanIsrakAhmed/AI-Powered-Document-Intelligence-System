"""Document processing: type sniffing, digital PDF text, scanned PDF OCR fallback, images,
multi-page TIFF, corrupted and encrypted files."""
import io

import fitz
import pytest
from PIL import Image

from app.ingest import IngestError, ingest, sniff_type


def test_sniff_accepts_matching_types():
    assert sniff_type(b"%PDF-1.7 ...", ".pdf") == "pdf"
    assert sniff_type(b"\x89PNG\r\n\x1a\n....", ".png") == "image"
    assert sniff_type(b"\xff\xd8\xff\xe0", ".JPG") == "image"
    assert sniff_type(b"II*\x00", ".tiff") == "image"
    assert sniff_type(b"PK\x03\x04", ".xlsx") == "xlsx"
    assert sniff_type(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", ".xls") == "xls"
    assert sniff_type(b"a,b,c\n1,2,3", ".csv") == "csv"


@pytest.mark.parametrize("head,ext", [
    (b"just text", ".pdf"),                 # fake PDF
    (b"%PDF-1.4", ".png"),                  # disguised file
    (b"MZ\x90\x00", ".xlsx"),               # executable renamed
    (b"\x00\x01\x02", ".csv"),              # binary CSV
    (b"%PDF", ".exe"),                      # extension not allowed
])
def test_sniff_rejects_mismatch(head, ext):
    with pytest.raises(IngestError):
        sniff_type(head, ext)


def test_digital_pdf_uses_text_layer(tmp_path, make_pdf, invoice):
    p = tmp_path / "a.pdf"
    p.write_bytes(make_pdf([invoice]))
    pages, tables = ingest(p, "pdf")
    assert len(pages) == 1 and pages[0].method == "text" and not tables
    assert invoice["invoice_number"] in pages[0].text


def test_multipage_pdf(tmp_path, make_pdf):
    import gen_dataset as G
    invs = [G.make_invoice(i) for i in range(5)]
    p = tmp_path / "m.pdf"
    p.write_bytes(make_pdf(invs))
    pages, _ = ingest(p, "pdf")
    assert [pg.page_no for pg in pages] == [1, 2, 3, 4, 5]


def test_scanned_pdf_falls_back_to_ocr(tmp_path, make_image, invoice):
    img_bytes = make_image(invoice, level=0.2)
    doc = fitz.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=img_bytes)
    p = tmp_path / "scan.pdf"
    doc.save(p)
    pages, _ = ingest(p, "pdf")
    assert pages[0].method == "ocr" and pages[0].ocr_confidence > 0.8
    assert invoice["invoice_number"].replace("-", "") in pages[0].text.replace("-", "").replace(" ", "")


def test_multipage_tiff(tmp_path, make_image):
    import gen_dataset as G
    frames = [Image.open(io.BytesIO(make_image(G.make_invoice(i)))) for i in (1, 2)]
    p = tmp_path / "t.tiff"
    frames[0].save(p, save_all=True, append_images=frames[1:])
    pages, _ = ingest(p, "image")
    assert len(pages) == 2 and all(pg.method == "ocr" and pg.text for pg in pages)


@pytest.mark.parametrize("name,data,kind", [
    ("trunc.pdf", None, "pdf"),
    ("bad.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 300, "image"),
    ("bad.xlsx", b"PK\x03\x04" + b"\x00" * 300, "xlsx"),
    ("empty.csv", b"\n\n\n", "csv"),
])
def test_corrupted_files_raise(tmp_path, make_pdf, invoice, name, data, kind):
    if data is None:
        full = make_pdf([invoice])
        data = full[: len(full) // 3]
    p = tmp_path / name
    p.write_bytes(data)
    with pytest.raises(IngestError):
        ingest(p, kind)


def test_encrypted_pdf_rejected(tmp_path, make_pdf, invoice):
    doc = fitz.open(stream=make_pdf([invoice]), filetype="pdf")
    p = tmp_path / "enc.pdf"
    doc.save(p, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="secret")
    with pytest.raises(IngestError, match="password"):
        ingest(p, "pdf")


def test_errors_do_not_leak_server_paths(tmp_path):
    p = tmp_path / "secret_dir" / "x.pdf"
    p.parent.mkdir()
    p.write_bytes(b"%PDF-1.4 garbage")
    with pytest.raises(IngestError) as e:
        ingest(p, "pdf")
    assert "secret_dir" not in str(e.value) and str(tmp_path) not in str(e.value)
