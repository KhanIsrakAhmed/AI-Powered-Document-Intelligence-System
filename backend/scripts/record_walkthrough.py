"""Record a captioned walkthrough video of the running application (Playwright + Edge).

usage: python scripts/record_walkthrough.py  (server must be running on :8000)
Output: docs/walkthrough.webm (+ .mp4 if ffmpeg is installed)
"""
import shutil
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "backend" / "dataset" / "eval"
OUT = ROOT / "docs"
URL = "http://127.0.0.1:8000"

CAPTION_JS = """(t) => {
  let el = document.getElementById('__cap');
  if (!el) { el = document.createElement('div'); el.id='__cap';
    el.style.cssText='position:fixed;left:50%;bottom:28px;transform:translateX(-50%);z-index:99999;'+
    'background:rgba(18,24,38,.94);color:#fff;font:600 19px system-ui,Segoe UI,sans-serif;padding:14px 22px;'+
    'border-radius:10px;max-width:1100px;text-align:center;box-shadow:0 8px 30px rgba(0,0,0,.3);line-height:1.4';
    document.body.appendChild(el); }
  el.textContent = t; }"""


def cap(pg, text, wait=2600):
    pg.evaluate(CAPTION_JS, text)
    pg.wait_for_timeout(wait)


def main():
    vid_dir = OUT / "_video_tmp"
    shutil.rmtree(vid_dir, ignore_errors=True)
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge")
        ctx = b.new_context(viewport={"width": 1440, "height": 900}, record_video_dir=str(vid_dir),
                            record_video_size={"width": 1440, "height": 900})
        pg = ctx.new_page()
        pg.goto(URL)
        pg.wait_for_selector("table.grid tbody tr")
        cap(pg, "DocIntel: AI document intelligence for invoices. PDFs, scans, images, Excel and CSV in one pipeline.", 3500)
        cap(pg, "1 · Upload several files at once: a scanned PDF, a low-quality JPEG, a PNG photo and a multi-sheet Excel file", 2500)
        pg.set_input_files("input[type=file]", [str(DATA / f) for f in
                                                 ("scanned_05.pdf", "lowq_04.jpg", "photo_04.png", "erp_export.xlsx")])
        cap(pg, "Files are queued and processed in the background (OCR + extraction). Progress updates live.", 4500)
        pg.wait_for_timeout(5000)
        cap(pg, "Each file shows status, pages, invoices found, records needing review and processing time", 3500)

        pg.get_by_text("digital_03.pdf").first.click()
        pg.wait_for_selector(".editor")
        cap(pg, "2 · Extracted invoice as structured fields, each with a confidence score", 3500)
        pg.hover(".issues")
        cap(pg, "3 · Validation caught an error: subtotal + tax does not equal the printed total, so it goes to manual review", 4500)
        inp = pg.locator(".fields label").nth(6).locator("input")   # Total
        inp.fill("")
        cap(pg, "4 · A reviewer checks the paper copy and corrects the total…", 1500)
        inp.type("1356.65", delay=90)
        pg.get_by_role("button", name="Save corrections").click()
        pg.wait_for_timeout(1200)
        cap(pg, "…the record is re-validated at once: error gone, status 'corrected', change kept in the history", 4000)
        pg.get_by_role("button", name="History").click()
        cap(pg, "Full processing history and audit trail: upload, processing, corrections with old and new values", 3500)
        pg.get_by_role("button", name="← Back").click()

        pg.get_by_text("scanned_01.pdf").first.click()
        pg.wait_for_selector(".editor")
        pg.get_by_role("button", name="Extracted text").click()
        cap(pg, "5 · Scanned pages are OCR'd (RapidOCR, after denoise and deskew). The layout is kept so table columns stay aligned", 4500)
        pg.get_by_role("button", name="← Back").click()

        pg.get_by_text("batch_10_invoices.pdf").first.click()
        pg.wait_for_selector(".invlist li")
        cap(pg, "6 · A multi-invoice PDF is split automatically: 10 pages, 10 invoices", 3500)

        pg.get_by_role("button", name="Review queue").click()
        pg.wait_for_timeout(800)
        cap(pg, "7 · Review queue: every invoice with errors, missing fields, duplicates or low-confidence values", 4000)

        pg.get_by_role("button", name="Search").first.click()
        pg.wait_for_timeout(600)
        pg.fill("input.q", "Globex")
        pg.select_option("form.search select", "keyword")
        pg.get_by_role("button", name="Search").last.click()
        cap(pg, "8 · Keyword search (SQLite FTS5 / BM25) over extracted text and fields", 3200)
        pg.fill("input.q", "")
        pg.type("input.q", "pharmaceutical supplies", delay=60)
        pg.select_option("form.search select", "semantic")
        pg.get_by_role("button", name="Search").last.click()
        cap(pg, "Semantic search with local bge-small embeddings: finds Contoso Pharma and Paracetamol without those words", 4500)
        pg.fill("input.q", "")
        pg.fill(".filters input[placeholder='Min total']", "10000")
        pg.get_by_role("button", name="Search").last.click()
        cap(pg, "Structured filters: supplier, status, source type, currency, date range, amount range", 3500)

        pg.get_by_role("button", name="Cross-verify").click()
        pg.wait_for_timeout(700)
        cap(pg, "9 · Cross-verification: the same invoice in a PDF and in the ERP Excel export is compared field by field", 4000)
        cap(pg, "A total that differs between the PDF and Excel is flagged as a mismatch", 3500)

        pg.goto(URL + "/docs")
        pg.wait_for_timeout(1500)
        cap(pg, "10 · REST API (OpenAPI): upload, status, results, search, corrections, reprocessing, reconcile", 4500)
        pg.goto(URL)
        pg.wait_for_selector("table.grid tbody tr")
        cap(pg, "Tested with 75 automated tests. Measured on the labeled set: 97.8% field accuracy, 0% hallucinated values", 4500)
        pg.close()
        ctx.close()
        b.close()
    webm = next(vid_dir.glob("*.webm"))
    final = OUT / "walkthrough.webm"
    shutil.move(str(webm), final)
    shutil.rmtree(vid_dir, ignore_errors=True)
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(final), "-c:v", "libx264", "-pix_fmt",
                        "yuv420p", "-crf", "23", "-movflags", "+faststart", str(OUT / "walkthrough.mp4")], check=False)
    print("saved", final)


if __name__ == "__main__":
    main()
