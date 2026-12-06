"""OCR with RapidOCR (PaddleOCR models on ONNX Runtime: pip-installable, no system deps).

Poor-quality input is cleaned before recognition: EXIF orientation, grayscale,
upscaling of small scans, denoising, contrast normalisation and deskew.
"""
import re
import threading

import numpy as np
from PIL import Image, ImageOps, ImageFilter

from .layout import render_lines

_engine = None
_lock = threading.Lock()


def _get_engine():
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                from rapidocr_onnxruntime import RapidOCR
                _engine = RapidOCR()
    return _engine


def preprocess(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("L", "RGB"):
        img = img.convert("RGB")
    gray = img.convert("L")
    # upscale small images: OCR models want roughly >= 1500px on the long side
    long_side = max(gray.size)
    if long_side < 1500:
        f = 1500 / long_side
        gray = gray.resize((int(gray.width * f), int(gray.height * f)), Image.LANCZOS)
    # remove salt-and-pepper noise, normalise contrast
    gray = gray.filter(ImageFilter.MedianFilter(3))
    gray = ImageOps.autocontrast(gray, cutoff=1)
    gray = _deskew(gray)
    return gray


def _deskew(gray: Image.Image) -> Image.Image:
    """Estimate small skew (+-10 deg) with a projection-profile search."""
    try:
        small = gray.copy()
        small.thumbnail((800, 800))
        arr = np.asarray(small) < 128
        if arr.mean() < 0.002:
            return gray
        best, best_angle = -1, 0.0
        for angle in np.arange(-10, 10.5, 0.5):
            rot = np.asarray(Image.fromarray(arr.astype(np.uint8) * 255).rotate(angle, fillcolor=0)) > 0
            score = np.var(rot.sum(axis=1))
            if score > best:
                best, best_angle = score, angle
        if abs(best_angle) < 0.25:
            return gray
        return gray.rotate(best_angle, expand=True, fillcolor=255, resample=Image.BICUBIC)
    except Exception:
        return gray


def ocr_image(img: Image.Image):
    """Returns (layout_text, mean_confidence)."""
    proc = preprocess(img)
    arr = np.asarray(proc.convert("RGB"))
    result, _ = _get_engine()(arr)
    if not result:
        return "", 0.0
    items, confs = [], []
    for box, text, score in result:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        # the recogniser often drops spaces between words: "InvoiceDate" -> "Invoice Date"
        text = re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", " ", text)
        items.append((min(xs), min(ys), max(xs), max(ys), text))
        confs.append(float(score))
    return render_lines(items), float(np.mean(confs))
