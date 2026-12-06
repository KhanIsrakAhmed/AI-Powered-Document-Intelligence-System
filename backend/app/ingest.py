"""Document ingestion: type sniffing, PDF text/OCR, image OCR, spreadsheet parsing.

Produces a list of `Page` objects (text units) and, for spreadsheets, `Table` objects.
Corrupted / unsupported / encrypted files raise `IngestError` (permanent failure,
not retried).
"""
import io
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .layout import render_lines


class IngestError(Exception):
    """Permanent problem with the input file (corrupt, encrypted, wrong type...)."""


def _safe(e, path=None):
    """Library error text without server file-system paths (never leak paths to clients)."""
    import re
    msg = str(e)
    if path is not None:
        msg = msg.replace(str(path), "<file>").replace(str(path).replace("\\", "\\\\"), "<file>")
    return re.sub(r"[A-Za-z]:[\\/][^'\"]*|/(?:[\w.-]+/)+[\w.-]*", "<file>", msg)[:300]


@dataclass
class Page:
    page_no: int
    text: str
    method: str                 # text | ocr | table
    ocr_confidence: float | None = None
    label: str | None = None


@dataclass
class Table:
    sheet: str
    rows: list                  # list[dict] header->value
    columns: list = field(default_factory=list)


MAGIC = [
    (b"%PDF", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image"),
    (b"\xff\xd8\xff", "image"),
    (b"II*\x00", "image"),
    (b"MM\x00*", "image"),
    (b"PK\x03\x04", "xlsx"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "xls"),
]
EXT_TYPE = {".pdf": "pdf", ".jpg": "image", ".jpeg": "image", ".png": "image", ".tif": "image",
            ".tiff": "image", ".xlsx": "xlsx", ".xls": "xls", ".csv": "csv"}


def sniff_type(head: bytes, ext: str) -> str:
    """Validate that file *content* matches the extension (blocks disguised uploads)."""
    ext = ext.lower()
    if ext not in EXT_TYPE:
        raise IngestError(f"Unsupported file extension '{ext}'")
    expected = EXT_TYPE[ext]
    if expected == "csv":
        if b"\x00" in head[:4096]:
            raise IngestError("CSV file contains binary data")
        return "csv"
    # PDFs may have junk before the header (allowed by spec within first 1KB)
    if expected == "pdf" and b"%PDF" in head[:1024]:
        return "pdf"
    for magic, kind in MAGIC:
        if head.startswith(magic):
            if kind != expected:
                raise IngestError(f"File content is {kind} but extension is {ext}")
            return kind
    raise IngestError(f"File content does not look like a valid {ext} file (corrupted?)")


# --------------------------------------------------------------------------- PDF
def pdf_pages(path: Path, progress=None):
    import fitz
    try:
        doc = fitz.open(path)
    except Exception as e:
        raise IngestError(f"Cannot open PDF (corrupted): {_safe(e, path)}")
    if doc.needs_pass:
        raise IngestError("PDF is password protected")
    n = doc.page_count
    if n == 0:
        raise IngestError("PDF has no pages")
    if n > config.MAX_PDF_PAGES:
        raise IngestError(f"PDF has {n} pages; limit is {config.MAX_PDF_PAGES}")
    pages = []
    for i in range(n):
        try:
            page = doc.load_page(i)
            words = page.get_text("words")
            text = render_lines([(w[0], w[1], w[2], w[3], w[4]) for w in words])
            if len(text.strip()) >= config.MIN_TEXT_CHARS_PER_PAGE:
                pages.append(Page(i + 1, text, "text"))
            else:
                from PIL import Image
                from .ocr import ocr_image
                pix = page.get_pixmap(dpi=config.OCR_DPI)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                otext, conf = ocr_image(img)
                pages.append(Page(i + 1, otext, "ocr", conf))
        except IngestError:
            raise
        except Exception as e:  # one broken page must not kill a 1000-page file
            pages.append(Page(i + 1, "", "error", 0.0, label=f"page error: {_safe(e)}"[:200]))
        if progress:
            progress((i + 1) / n, f"page {i + 1}/{n}")
    doc.close()
    if not any(p.text.strip() for p in pages):
        raise IngestError("No text could be extracted from any page")
    return pages


# ------------------------------------------------------------------------ images
def image_pages(path: Path, progress=None):
    from PIL import Image, ImageSequence
    from .ocr import ocr_image
    try:
        img = Image.open(path)
        img.load()
    except Exception as e:
        raise IngestError(f"Cannot decode image (corrupted): {_safe(e, path)}")
    frames = [f.copy() for f in ImageSequence.Iterator(img)]   # multi-page TIFF
    pages = []
    for i, frame in enumerate(frames):
        text, conf = ocr_image(frame)
        pages.append(Page(i + 1, text, "ocr", conf))
        if progress:
            progress((i + 1) / len(frames), f"OCR frame {i + 1}/{len(frames)}")
    if not any(p.text.strip() for p in pages):
        raise IngestError("OCR found no text in image")
    return pages


# ------------------------------------------------------------------ spreadsheets
def _clean_frame(df):
    """Drop empty rows/cols and locate the real header row (first row with >=2 text cells)."""
    import pandas as pd
    df = df.dropna(how="all").dropna(axis=1, how="all")
    if df.empty:
        return None
    header_idx = None
    for idx, (_, row) in enumerate(df.head(15).iterrows()):
        texts = [v for v in row.tolist() if isinstance(v, str) and v.strip() and not _is_number(v)]
        if len(texts) >= 2 and len(texts) >= 0.5 * row.notna().sum():
            header_idx = idx
            break
    if header_idx is None:
        return None
    header = [str(c).strip() if pd.notna(c) else f"col{j}" for j, c in enumerate(df.iloc[header_idx])]
    body = df.iloc[header_idx + 1:].copy()
    body.columns = header
    body = body.dropna(how="all")
    return body


def _is_number(v):
    try:
        float(str(v).replace(",", ""))
        return True
    except ValueError:
        return False


def _frame_to_table(name, df):
    import pandas as pd
    rows = []
    for _, r in df.iterrows():
        d = {}
        for k, v in r.items():
            if pd.isna(v):
                d[k] = None
            elif hasattr(v, "isoformat"):
                d[k] = v.isoformat()[:10]
            else:
                d[k] = v.item() if hasattr(v, "item") else v
        rows.append(d)
    return Table(str(name), rows, [str(c) for c in df.columns])


def spreadsheet(path: Path, kind: str):
    """Returns (pages, tables). Each sheet becomes one Page (text for search) + one Table."""
    import pandas as pd
    try:
        if kind == "csv":
            raw = path.read_bytes()
            text = None
            for enc in ("utf-8-sig", "cp1252", "latin-1"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            sheets = {"csv": pd.read_csv(io.StringIO(text), sep=None, engine="python", header=None,
                                         skip_blank_lines=True, on_bad_lines="skip", dtype=object)}
        else:
            engine = "openpyxl" if kind == "xlsx" else "xlrd"
            sheets = pd.read_excel(path, sheet_name=None, header=None, engine=engine)
    except Exception as e:
        raise IngestError(f"Cannot parse spreadsheet (corrupted?): {_safe(e, path)}")
    pages, tables = [], []
    for i, (name, df) in enumerate(sheets.items()):
        body = _clean_frame(df)
        if body is None or body.empty:
            pages.append(Page(i + 1, "", "table", label=str(name)))
            continue
        table = _frame_to_table(name, body)
        tables.append(table)
        text = body.to_csv(index=False)
        pages.append(Page(i + 1, text[:200_000], "table", label=str(name)))
    if not tables:
        raise IngestError("Spreadsheet contains no tabular data")
    return pages, tables


def ingest(path: Path, kind: str, progress=None):
    if kind == "pdf":
        return pdf_pages(path, progress), []
    if kind == "image":
        return image_pages(path, progress), []
    if kind in ("xlsx", "xls", "csv"):
        return spreadsheet(path, kind)
    raise IngestError(f"Unsupported type {kind}")
