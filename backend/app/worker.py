"""Background job runner.

The `documents` table *is* the durable queue: a job is a row with status='queued'.
Worker threads claim jobs atomically (UPDATE ... RETURNING under BEGIN IMMEDIATE), so the
API stays responsive while OCR/AI run, jobs survive restarts (rows left in 'processing'
are re-queued at startup), and transient failures are retried with backoff.
For multi-machine scale the same contract maps 1:1 onto Redis/BullMQ or Celery.
"""
import threading
import time
import traceback

from . import config, db
from .ingest import IngestError
from .pipeline import process_document

_threads = []
_stop = threading.Event()
_wake = threading.Event()


def claim():
    with db.tx() as c:
        row = c.execute(
            "UPDATE documents SET status='processing', stage='starting', attempts=attempts+1, updated_at=? "
            "WHERE id = (SELECT id FROM documents WHERE status='queued' AND updated_at <= ? "
            "ORDER BY created_at LIMIT 1) RETURNING id, attempts", (db.now(), db.now())).fetchone()
        if row:
            db.log(c, row["id"], "started", {"attempt": row["attempts"]})
        return (row["id"], row["attempts"]) if row else (None, 0)


def run_one():
    doc_id, attempt = claim()
    if not doc_id:
        return False
    try:
        process_document(doc_id)
    except IngestError as e:            # permanent: corrupt/unsupported file
        _fail(doc_id, str(e), permanent=True, attempt=attempt)
    except Exception as e:              # transient: retry with backoff
        from .ingest import _safe
        _fail(doc_id, f"{type(e).__name__}: {_safe(e)}", permanent=False, attempt=attempt,
              tb=traceback.format_exc(limit=5))
    return True


def _fail(doc_id, msg, permanent, attempt, tb=None):
    with db.tx() as c:
        if not permanent and attempt < config.MAX_ATTEMPTS:
            delay = 2 ** attempt
            c.execute("UPDATE documents SET status='queued', stage='retry scheduled', error=?, updated_at=? "
                      "WHERE id=?", (msg, db.now() + delay, doc_id))
            db.log(c, doc_id, "retry", {"error": msg, "attempt": attempt, "delay_s": delay})
        else:
            c.execute("UPDATE documents SET status='failed', stage='failed', error=?, updated_at=? WHERE id=?",
                      (msg, db.now(), doc_id))
            db.log(c, doc_id, "failed", {"error": msg, "permanent": permanent, "trace": tb})


def _loop():
    while not _stop.is_set():
        try:
            if not run_one():
                _wake.wait(1.0)
                _wake.clear()
        except Exception:
            traceback.print_exc()
            time.sleep(1)


def notify():
    _wake.set()


def recover():
    with db.tx() as c:
        c.execute("UPDATE documents SET status='queued', stage='recovered after restart' WHERE status='processing'")


def start(n=None):
    recover()
    for _ in range(n or config.WORKERS):
        t = threading.Thread(target=_loop, daemon=True)
        t.start()
        _threads.append(t)


def stop():
    _stop.set()
    _wake.set()


def drain(timeout=600):
    """Process synchronously until the queue is empty (used by tests and evaluation)."""
    end = time.time() + timeout
    while time.time() < end:
        if run_one():
            continue
        pending = db.connect().execute(
            "SELECT COUNT(*) FROM documents WHERE status IN ('queued','processing')").fetchone()[0]
        if not pending:
            return
        time.sleep(0.2)
