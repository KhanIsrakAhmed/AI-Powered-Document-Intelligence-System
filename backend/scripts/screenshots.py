"""Capture UI screenshots of the running app (uses the installed Edge browser)."""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge")
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.goto(URL); pg.wait_for_selector("table.grid tbody tr"); pg.wait_for_timeout(800)
    pg.screenshot(path=OUT / "1_documents.png")
    pg.get_by_text("digital_03.pdf").first.click(); pg.wait_for_selector(".editor"); pg.wait_for_timeout(500)
    pg.screenshot(path=OUT / "2_invoice_review.png", full_page=True)
    pg.get_by_role("button", name="Extracted text").click(); pg.wait_for_timeout(700)
    pg.screenshot(path=OUT / "3_extracted_text.png")
    pg.get_by_role("button", name="Review queue").click(); pg.wait_for_timeout(800)
    pg.screenshot(path=OUT / "4_review_queue.png")
    pg.get_by_role("button", name="Search").first.click(); pg.wait_for_timeout(300)
    pg.fill("input.q", "printer toner and office paper"); pg.select_option("form.search select", "semantic")
    pg.get_by_role("button", name="Search").last.click(); pg.wait_for_timeout(900)
    pg.screenshot(path=OUT / "5_semantic_search.png")
    pg.get_by_role("button", name="Cross-verify").click(); pg.wait_for_timeout(800)
    pg.screenshot(path=OUT / "6_cross_verify.png")
    b.close()
print("saved to", OUT)
