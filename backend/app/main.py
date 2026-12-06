"""REST API (FastAPI). Interactive docs at /docs."""
import hashlib
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, crossverify, db, search, worker
from .ingest import IngestError, sniff_type
from .pipeline import find_duplicates, save_invoice
from .validate import review_status, validate

FRONTEND_DIST = config.BASE_DIR.parent / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app):
    db.connect()
    if os.getenv("DOCINTEL_NO_WORKERS") != "1":
        import threading
        threading.Thread(target=search.model_name, daemon=True).start()   # warm the embedding model
        worker.start()
    yield
    worker.stop()


app = FastAPI(title="Document Intelligence API", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["*"],
                   allow_headers=["*"])


@app.middleware("http")
async def security_headers(request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def require_key(x_api_key: Optional[str] = Header(default=None)):
    if config.API_KEY and x_api_key != config.API_KEY:
        raise HTTPException(401, "Invalid or missing X-API-Key")


api = Depends(require_key)


def _doc_out(r):
    d = dict(r)
    d.pop("stored_path", None)       # never leak server paths
    return d


def _inv_out(r, with_issues=True):
    d = dict(r)
    d.pop("embedding", None)
    d["data"] = json.loads(d.pop("data_json"))
    d["data"].pop("_llm_error", None)
    d["confidence"] = json.loads(d.pop("confidence_json"))
    if with_issues:
        d["issues"] = [dict(i) for i in db.connect().execute(
            "SELECT field, code, severity, message FROM validation_issues WHERE invoice_id=? ORDER BY severity, id",
            (d["id"],))]
    return d


# ------------------------------------------------------------------ uploads
@app.post("/api/documents", status_code=202, dependencies=[api])
async def upload(files: list[UploadFile] = File(...)):
    if len(files) > config.MAX_FILES_PER_REQUEST:
        raise HTTPException(413, f"At most {config.MAX_FILES_PER_REQUEST} files per request")
    results = []
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    for f in files:
        name = Path(f.filename or "upload").name[:200]
        ext = Path(name).suffix.lower()
        doc_id = uuid.uuid4().hex
        dest = config.UPLOAD_DIR / f"{doc_id}{ext}"     # server-chosen name: no path traversal
        h, size, head = hashlib.sha256(), 0, b""
        try:
            if ext not in config.ALLOWED_EXT:
                raise IngestError(f"Unsupported file type '{ext}'")
            with open(dest, "wb") as out:
                while chunk := await f.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise IngestError(f"File exceeds {config.MAX_UPLOAD_MB} MB limit")
                    if len(head) < 4096:
                        head += chunk[:4096 - len(head)]
                    h.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise IngestError("File is empty")
            kind = sniff_type(head, ext)
        except IngestError as e:
            dest.unlink(missing_ok=True)
            results.append({"filename": name, "accepted": False, "error": str(e)})
            continue
        sha = h.hexdigest()
        with db.tx() as c:
            same = c.execute("SELECT id, filename FROM documents WHERE sha256=? LIMIT 1", (sha,)).fetchone()
            c.execute("INSERT INTO documents(id, filename, stored_path, file_type, mime, size_bytes, sha256, status, "
                      "progress, stage, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'queued',0,'queued',?,?)",
                      (doc_id, name, str(dest), kind, f.content_type, size, sha, db.now(), db.now()))
            db.log(c, doc_id, "uploaded", {"size": size, "sha256": sha,
                                           "same_file_as": same["id"] if same else None})
        results.append({"id": doc_id, "filename": name, "accepted": True, "file_type": kind,
                        "duplicate_file_of": dict(same) if same else None})
    worker.notify()
    return {"documents": results}


@app.get("/api/documents", dependencies=[api])
def list_documents(status: Optional[str] = None, limit: int = Query(200, le=1000), offset: int = 0):
    sql = ("SELECT d.*, (SELECT COUNT(*) FROM invoices i WHERE i.document_id=d.id) AS invoice_count, "
           "(SELECT COUNT(*) FROM invoices i WHERE i.document_id=d.id AND i.review_status='needs_review') "
           "AS review_count FROM documents d")
    args = []
    if status:
        sql += " WHERE d.status=?"
        args.append(status)
    sql += " ORDER BY d.created_at DESC LIMIT ? OFFSET ?"
    rows = db.connect().execute(sql, (*args, limit, offset)).fetchall()
    return [_doc_out(r) for r in rows]


def _get_doc(doc_id):
    r = db.connect().execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Document not found")
    return r


@app.get("/api/documents/{doc_id}/status", dependencies=[api])
def doc_status(doc_id: str):
    r = _get_doc(doc_id)
    return {k: r[k] for k in ("id", "status", "progress", "stage", "attempts", "error", "processing_ms", "page_count")}


@app.get("/api/documents/{doc_id}", dependencies=[api])
def get_document(doc_id: str):
    r = _get_doc(doc_id)
    conn = db.connect()
    invs = conn.execute("SELECT * FROM invoices WHERE document_id=? ORDER BY rowid", (doc_id,)).fetchall()
    hist = conn.execute("SELECT invoice_id, event, detail, ts FROM history WHERE document_id=? ORDER BY ts, id",
                        (doc_id,)).fetchall()
    return {**_doc_out(r), "invoices": [_inv_out(i) for i in invs],
            "history": [{**dict(h), "detail": json.loads(h["detail"]) if h["detail"] else None} for h in hist]}


@app.get("/api/documents/{doc_id}/pages", dependencies=[api])
def get_pages(doc_id: str, offset: int = 0, limit: int = Query(20, le=200)):
    _get_doc(doc_id)
    rows = db.connect().execute(
        "SELECT page_no, label, method, ocr_confidence, text FROM pages WHERE document_id=? "
        "ORDER BY page_no LIMIT ? OFFSET ?", (doc_id, limit, offset)).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/documents/{doc_id}/file", dependencies=[api])
def get_file(doc_id: str):
    r = _get_doc(doc_id)
    return FileResponse(r["stored_path"], filename=r["filename"])


@app.post("/api/documents/{doc_id}/reprocess", dependencies=[api])
def reprocess(doc_id: str):
    _get_doc(doc_id)
    with db.tx() as c:
        c.execute("UPDATE documents SET status='queued', progress=0, stage='queued', attempts=0, error=NULL, "
                  "updated_at=? WHERE id=?", (db.now(), doc_id))
        db.log(c, doc_id, "reprocess_requested")
    worker.notify()
    return {"id": doc_id, "status": "queued"}


@app.post("/api/jobs/reprocess-failed", dependencies=[api])
def reprocess_failed():
    with db.tx() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM documents WHERE status='failed'")]
        for i in ids:
            c.execute("UPDATE documents SET status='queued', progress=0, stage='queued', attempts=0, error=NULL, "
                      "updated_at=? WHERE id=?", (db.now(), i))
            db.log(c, i, "reprocess_requested", {"bulk": True})
    worker.notify()
    return {"requeued": ids}


@app.delete("/api/documents/{doc_id}", dependencies=[api])
def delete_document(doc_id: str):
    r = _get_doc(doc_id)
    with db.tx() as c:
        c.execute("DELETE FROM search_fts WHERE document_id=?", (doc_id,))
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
    Path(r["stored_path"]).unlink(missing_ok=True)
    search.invalidate()
    return {"deleted": doc_id}


# ----------------------------------------------------------------- invoices
@app.get("/api/invoices/{inv_id}", dependencies=[api])
def get_invoice(inv_id: str):
    r = db.connect().execute("SELECT * FROM invoices WHERE id=?", (inv_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Invoice not found")
    return _inv_out(r)


class LineItem(BaseModel):
    description: Optional[str] = None
    quantity: Optional[float] = None
    unit_price: Optional[float] = None
    amount: Optional[float] = None


class Correction(BaseModel):
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    supplier_name: Optional[str] = None
    customer_name: Optional[str] = None
    subtotal: Optional[float] = None
    tax: Optional[float] = None
    total: Optional[float] = None
    currency: Optional[str] = None
    line_items: Optional[list[LineItem]] = None
    mark_reviewed: bool = False      # reviewer accepts the record despite warnings
    note: Optional[str] = None


@app.patch("/api/invoices/{inv_id}", dependencies=[api])
def correct_invoice(inv_id: str, body: Correction):
    conn = db.connect()
    r = conn.execute("SELECT i.*, d.file_type FROM invoices i JOIN documents d ON d.id=i.document_id WHERE i.id=?",
                     (inv_id,)).fetchone()
    if not r:
        raise HTTPException(404, "Invoice not found")
    data, conf = json.loads(r["data_json"]), json.loads(r["confidence_json"])
    changes = body.model_dump(exclude_unset=True)
    mark, note = changes.pop("mark_reviewed", False), changes.pop("note", None)
    if isinstance(changes.get("invoice_number"), str):
        changes["invoice_number"] = changes["invoice_number"].strip() or None
    if "invoice_date" in changes and changes["invoice_date"]:
        from datetime import date
        try:
            date.fromisoformat(changes["invoice_date"])
        except ValueError:
            raise HTTPException(422, "invoice_date must be YYYY-MM-DD")
    if "currency" in changes and changes["currency"]:
        changes["currency"] = changes["currency"].upper().strip()[:3]
    diff = {}
    for k, v in changes.items():
        if k == "line_items" and v is not None:
            v = [dict(i) for i in v]
        if data.get(k) != v:
            diff[k] = {"old": data.get(k), "new": v}
            data[k] = v
        conf[k] = 1.0                     # explicitly submitted fields were human-verified
    if isinstance(data.get("invoice_number"), str):
        data["invoice_number"] = data["invoice_number"].strip() or None
    with db.tx() as c:
        dups = find_duplicates(c, data, inv_id, r["document_id"], r["file_type"])
        issues = validate(data, conf, dups)
        status = review_status(issues, conf)
        accepted_issues = [i for i in issues if i["severity"] == "error"] if mark else []
        if mark:
            status = "corrected"
        elif diff and status == "ok":
            status = "corrected"
        text = search.invoice_search_text(data)
        vec = search.embed([search.embed_text(text)])[0] if diff else None
        save_invoice(c, inv_id, r["document_id"], r["source_ref"], data, conf, r["extractor"], status, issues,
                     vec, text)
        db.log(c, r["document_id"], "corrected", {"changes": diff, "note": note, "status": status,
                                                    "verified_fields": list(changes),
                                                    "mark_reviewed": mark, "accepted_issues": accepted_issues},
               invoice_id=inv_id)
    search.invalidate()
    return get_invoice(inv_id)


# ------------------------------------------------------------------- search
@app.get("/api/search", dependencies=[api])
def search_invoices(q: Optional[str] = None, mode: str = Query("hybrid", pattern="^(keyword|semantic|hybrid)$"),
                    supplier: Optional[str] = None, customer: Optional[str] = None,
                    invoice_number: Optional[str] = None, currency: Optional[str] = None,
                    review_status: Optional[str] = None, file_type: Optional[str] = None,
                    date_from: Optional[str] = None, date_to: Optional[str] = None,
                    min_total: Optional[float] = None, max_total: Optional[float] = None,
                    limit: int = Query(50, le=500)):
    where, args = [], []
    for col, val in (("i.supplier_name", supplier), ("i.customer_name", customer),
                     ("i.invoice_number", invoice_number)):
        if val:
            where.append(f"{col} LIKE ?")
            args.append(f"%{val}%")
    for col, val in (("i.currency", currency), ("i.review_status", review_status), ("d.file_type", file_type)):
        if val:
            where.append(f"{col} = ?")
            args.append(val)
    for cond, val in (("i.invoice_date >= ?", date_from), ("i.invoice_date <= ?", date_to),
                      ("i.total >= ?", min_total), ("i.total <= ?", max_total)):
        if val is not None and val != "":
            where.append(cond)
            args.append(val)

    scores, snippets = {}, {}
    if q and q.strip():
        if mode in ("keyword", "hybrid"):
            kw = search.keyword(q, 200)
            mx = max((s for _, s, _ in kw), default=1) or 1
            for iid, s, snip in kw:
                scores[iid] = scores.get(iid, 0) + (s / mx if mode == "hybrid" else s)
                snippets[iid] = snip
        if mode in ("semantic", "hybrid"):
            for iid, s in search.semantic(q, 200):
                if mode == "semantic" or s > 0.5:
                    scores[iid] = scores.get(iid, 0) + s
        if not scores:
            return {"results": [], "mode": mode, "embedding_model": search.model_name()}
        where.append(f"i.id IN ({','.join('?' * len(scores))})")
        args.extend(scores.keys())
    sql = ("SELECT i.*, d.filename, d.file_type FROM invoices i JOIN documents d ON d.id=i.document_id"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY i.created_at DESC LIMIT 2000")
    rows = db.connect().execute(sql, args).fetchall()
    res = []
    for r in rows:
        d = _inv_out(r, with_issues=False)
        d["score"] = round(scores.get(r["id"], 0), 4)
        d["snippet"] = snippets.get(r["id"])
        res.append(d)
    if scores:
        res.sort(key=lambda x: -x["score"])
    return {"results": res[:limit], "mode": mode, "embedding_model": search.model_name() if q else None}


@app.get("/api/reconcile", dependencies=[api])
def reconcile(only_mismatches: bool = False):
    return crossverify.reconcile(only_mismatches)


@app.get("/api/stats", dependencies=[api])
def stats():
    c = db.connect()
    docs = {r["status"]: r["n"] for r in c.execute("SELECT status, COUNT(*) n FROM documents GROUP BY status")}
    invs = {r["review_status"]: r["n"] for r in
            c.execute("SELECT review_status, COUNT(*) n FROM invoices GROUP BY review_status")}
    avg = c.execute("SELECT AVG(processing_ms) FROM documents WHERE status='done'").fetchone()[0]
    return {"documents": docs, "invoices": invs, "avg_processing_ms": round(avg or 0),
            "llm_enabled": config.LLM_ENABLED, "llm_model": config.LLM_MODEL if config.LLM_ENABLED else None}


@app.get("/api/health")
def health():
    return {"ok": True}


@app.exception_handler(Exception)
async def unhandled(request, exc):
    # never leak stack traces to clients
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
