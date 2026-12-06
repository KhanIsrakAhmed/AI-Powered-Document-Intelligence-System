"""Processing pipeline for one document: ingest -> segment -> extract -> validate -> index."""
import json
import time
import uuid
from pathlib import Path

from . import config, db, search
from .extract import extract_rules, split_invoices
from .ingest import IngestError, ingest
from .tables import table_invoices
from .validate import norm_invoice_number, review_status, validate


def _family(ft):
    return "sheet" if ft in ("xlsx", "xls", "csv") else "doc"


def find_duplicates(conn, data, invoice_id, document_id, file_type):
    num = norm_invoice_number(data.get("invoice_number"))
    if not num:
        return []
    rows = conn.execute(
        "SELECT i.id, i.document_id, i.invoice_number, i.supplier_name, d.filename, d.file_type "
        "FROM invoices i JOIN documents d ON d.id=i.document_id WHERE i.invoice_key = ? AND i.id != ?",
        (num, invoice_id)).fetchall()
    sup = "".join(c for c in (data.get("supplier_name") or "").lower() if c.isalnum())
    dups = []
    for r in rows:
        if norm_invoice_number(r["invoice_number"]) != num:
            continue
        rs = "".join(c for c in (r["supplier_name"] or "").lower() if c.isalnum())
        if sup and rs and sup != rs:
            continue          # same number, different supplier -> not a duplicate
        # the same invoice in a PDF and in the ERP spreadsheet is a cross-reference, not a duplicate
        if _family(r["file_type"]) != _family(file_type) and r["document_id"] != document_id:
            continue
        dups.append({"invoice_id": r["id"], "document_id": r["document_id"], "filename": r["filename"]})
    return dups


def extract_text_invoice(text):
    """Rules first; optional LLM refinement with grounding + field-level merge."""
    data, conf = extract_rules(text)
    extractor = "rules"
    if config.LLM_ENABLED:
        try:
            from .llm import llm_extract, merge
            ldata, lflags = llm_extract(text)
            data, conf = merge(data, conf, ldata, lflags)
            extractor = "rules+llm"
        except Exception as e:      # LLM outage never blocks processing
            data["_llm_error"] = str(e)[:200]
    return data, conf, extractor


def process_document(doc_id):
    conn = db.connect()
    doc = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    t0 = time.perf_counter()
    last = [0.0]

    def progress(frac, stage):
        # throttle DB writes for 1000-page documents
        if frac - last[0] >= 0.02 or frac >= 1:
            last[0] = frac
            conn.execute("UPDATE documents SET progress=?, stage=?, updated_at=? WHERE id=?",
                         (round(0.8 * frac, 3), stage, db.now(), doc_id))

    pages, tables = ingest(Path(doc["stored_path"]), doc["file_type"], progress)
    ocr_pages = sum(1 for p in pages if p.method == "ocr")
    conn.execute("UPDATE documents SET stage='extracting', progress=0.85 WHERE id=?", (doc_id,))

    records = []   # (data, conf, extractor, source_ref, text)
    if tables:
        for t in tables:
            for data, conf, ref in table_invoices(t):
                records.append((data, conf, "table", ref, json.dumps(data, default=str)))
    else:
        for g in split_invoices(pages):
            data, conf, ext = extract_text_invoice(g["text"])
            p0, p1 = g["pages"][0].page_no, g["pages"][-1].page_no
            records.append((data, conf, ext, f"page {p0}" if p0 == p1 else f"pages {p0}-{p1}", g["text"]))

    texts = [search.invoice_search_text(r[0], r[4]) for r in records]
    vectors = search.embed([search.embed_text(t) for t in texts]) if texts else []

    with db.tx() as c:
        c.execute("DELETE FROM pages WHERE document_id=?", (doc_id,))
        c.executemany("INSERT INTO pages(document_id, page_no, label, method, ocr_confidence, text) VALUES (?,?,?,?,?,?)",
                      [(doc_id, p.page_no, p.label, p.method, p.ocr_confidence, p.text) for p in pages])
        old = [r["id"] for r in c.execute("SELECT id FROM invoices WHERE document_id=?", (doc_id,))]
        for oid in old:
            c.execute("DELETE FROM search_fts WHERE invoice_id=?", (oid,))
        c.execute("DELETE FROM invoices WHERE document_id=?", (doc_id,))
        n_review = 0
        for (data, conf, ext, ref, text), vec, stext in zip(records, vectors, texts):
            inv_id = uuid.uuid4().hex
            dups = find_duplicates(c, data, inv_id, doc_id, doc["file_type"])
            issues = validate(data, conf, dups)
            status = review_status(issues, conf)
            n_review += status == "needs_review"
            save_invoice(c, inv_id, doc_id, ref, data, conf, ext, status, issues, vec, stext, new=True)
        elapsed = int((time.perf_counter() - t0) * 1000)
        c.execute("UPDATE documents SET status='done', progress=1, stage='done', page_count=?, error=NULL, "
                  "processing_ms=?, updated_at=? WHERE id=?", (len(pages), elapsed, db.now(), doc_id))
        db.log(c, doc_id, "done", {"invoices": len(records), "needs_review": n_review, "pages": len(pages),
                                   "ocr_pages": ocr_pages, "ms": elapsed})
    search.invalidate()


def save_invoice(c, inv_id, doc_id, ref, data, conf, extractor, status, issues, vec, stext, new=False):
    if isinstance(data.get("invoice_number"), str):
        data["invoice_number"] = data["invoice_number"].strip() or None
    cols = dict(invoice_key=norm_invoice_number(data.get("invoice_number")),
                invoice_number=data.get("invoice_number"), invoice_date=data.get("invoice_date"),
                supplier_name=data.get("supplier_name"), customer_name=data.get("customer_name"),
                subtotal=data.get("subtotal"), tax=data.get("tax"), total=data.get("total"),
                currency=data.get("currency"))
    blob = vec.astype("float32").tobytes() if vec is not None else None
    if new:
        c.execute("INSERT INTO invoices(id, document_id, source_ref, invoice_key, invoice_number, invoice_date, "
                  "supplier_name, customer_name, subtotal, tax, total, currency, data_json, confidence_json, "
                  "extractor, review_status, embedding, created_at, updated_at) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (inv_id, doc_id, ref, *cols.values(), json.dumps(data, default=str), json.dumps(conf),
                   extractor, status, blob, db.now(), db.now()))
    else:
        c.execute("UPDATE invoices SET invoice_key=?, invoice_number=?, invoice_date=?, supplier_name=?, customer_name=?, "
                  "subtotal=?, tax=?, total=?, currency=?, data_json=?, confidence_json=?, review_status=?, "
                  "embedding=COALESCE(?, embedding), updated_at=? WHERE id=?",
                  (*cols.values(), json.dumps(data, default=str), json.dumps(conf), status, blob, db.now(), inv_id))
    c.execute("DELETE FROM validation_issues WHERE invoice_id=?", (inv_id,))
    c.executemany("INSERT INTO validation_issues(invoice_id, field, code, severity, message) VALUES (?,?,?,?,?)",
                  [(inv_id, i["field"], i["code"], i["severity"], i["message"]) for i in issues])
    search.index_invoice(c, inv_id, doc_id, stext)
