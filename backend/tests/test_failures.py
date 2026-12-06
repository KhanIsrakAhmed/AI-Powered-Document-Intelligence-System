"""Failure scenarios: transient errors are retried with backoff, permanent errors are not,
crashes are recovered, LLM outages degrade gracefully, a bad page doesn't kill a file."""
import uuid

from app import config, db, pipeline, worker
from conftest import drain


def _insert_doc(path, kind="pdf"):
    did = uuid.uuid4().hex
    with db.tx() as c:
        c.execute("INSERT INTO documents(id, filename, stored_path, file_type, size_bytes, sha256, status, "
                  "created_at, updated_at) VALUES (?,?,?,?,?,?,'queued',?,?)",
                  (did, "t", str(path), kind, 1, uuid.uuid4().hex, db.now(), db.now()))
    return did


def _status(did):
    return dict(db.connect().execute("SELECT status, attempts, error FROM documents WHERE id=?", (did,)).fetchone())


def test_transient_error_retried_then_succeeds(tmp_path, make_pdf, invoice, monkeypatch):
    p = tmp_path / "a.pdf"
    p.write_bytes(make_pdf([invoice]))
    did = _insert_doc(p)
    real, calls = pipeline.process_document, {"n": 0}

    def flaky(doc_id):
        if doc_id == did:
            calls["n"] += 1
        if doc_id == did and calls["n"] == 1:
            raise TimeoutError("OCR worker timeout")
        return real(doc_id)

    monkeypatch.setattr(worker, "process_document", flaky)
    drain()
    s = _status(did)
    assert s["status"] == "done" and s["attempts"] == 2
    events = [r["event"] for r in db.connect().execute("SELECT event FROM history WHERE document_id=?", (did,))]
    assert "retry" in events


def test_transient_error_gives_up_after_max_attempts(tmp_path, monkeypatch):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"%PDF")
    did = _insert_doc(p)
    monkeypatch.setattr(config, "MAX_ATTEMPTS", 2)
    monkeypatch.setattr(worker, "process_document", lambda d: (_ for _ in ()).throw(RuntimeError("boom")))
    drain()
    s = _status(did)
    assert s["status"] == "failed" and s["attempts"] == 2 and "boom" in s["error"]


def test_recover_requeues_interrupted_jobs(tmp_path):
    did = _insert_doc(tmp_path / "x.pdf")
    with db.tx() as c:
        c.execute("UPDATE documents SET status='processing' WHERE id=?", (did,))
    worker.recover()
    assert _status(did)["status"] == "queued"
    with db.tx() as c:
        c.execute("DELETE FROM documents WHERE id=?", (did,))


def test_llm_outage_falls_back_to_rules(tmp_path, make_pdf, invoice, monkeypatch):
    from app import llm
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(llm, "llm_extract", lambda t: (_ for _ in ()).throw(ConnectionError("down")))
    p = tmp_path / "a.pdf"
    p.write_bytes(make_pdf([invoice]))
    did = _insert_doc(p)
    drain()
    row = db.connect().execute("SELECT extractor, invoice_number FROM invoices WHERE document_id=?", (did,)).fetchone()
    assert _status(did)["status"] == "done"
    assert row["extractor"] == "rules" and row["invoice_number"] == invoice["invoice_number"]


def test_bad_page_does_not_kill_document(tmp_path, make_pdf, monkeypatch):
    import gen_dataset as G
    from app import ingest
    p = tmp_path / "m.pdf"
    p.write_bytes(make_pdf([G.make_invoice(1), G.make_invoice(2)]))
    real = ingest.render_lines
    calls = {"n": 0}

    def broken_second_page(items):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("garbled page")
        return real(items)

    monkeypatch.setattr(ingest, "render_lines", broken_second_page)
    pages = ingest.pdf_pages(p)
    assert pages[0].method == "text" and pages[1].method == "error"
