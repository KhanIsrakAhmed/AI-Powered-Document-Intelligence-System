"""OCR on clean, noisy, rotated and low-resolution images."""
import io

from PIL import Image

from app.extract import extract_rules
from app.ocr import _deskew, ocr_image, preprocess


def test_ocr_reads_invoice_fields(make_image, invoice):
    img = Image.open(io.BytesIO(make_image(invoice, level=0.0)))
    text, conf = ocr_image(img)
    data, _ = extract_rules(text)
    assert conf > 0.85
    assert data["invoice_number"] == invoice["invoice_number"]
    assert abs(data["total"] - invoice["total"]) < 0.01


def test_ocr_poor_quality_image(make_image, invoice):
    """110 dpi, JPEG q50, blur, noise, rotation: total must still be recovered."""
    img = Image.open(io.BytesIO(make_image(invoice, level=0.8, fmt="JPEG", dpi=110)))
    text, conf = ocr_image(img)
    data, _ = extract_rules(text)
    assert conf > 0.7
    assert data["total"] is not None and abs(data["total"] - invoice["total"]) < 0.01


def test_preprocess_upscales_small_images():
    small = Image.new("RGB", (400, 300), "white")
    assert max(preprocess(small).size) >= 1500


def test_deskew_corrects_rotation():
    from PIL import ImageDraw
    img = Image.new("L", (1200, 900), 255)
    d = ImageDraw.Draw(img)
    for y in range(100, 800, 40):
        d.rectangle([100, y, 1100, y + 12], fill=0)
    rotated = img.rotate(4, expand=True, fillcolor=255)
    fixed = _deskew(rotated)
    assert fixed.size != rotated.size     # a corrective rotation was applied


def test_blank_image_returns_empty():
    text, conf = ocr_image(Image.new("RGB", (800, 600), "white"))
    assert text == "" and conf == 0.0
