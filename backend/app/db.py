"""SQLite persistence layer (WAL mode, FTS5 keyword index, embedding blobs).

SQLite was chosen so the whole system runs with zero external services. The schema
uses only portable SQL types; moving to PostgreSQL (+pgvector, tsvector) is a
mechanical change in this one module.
"""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS documents (
    id            TEXT PRIMARY KEY,
    filename      TEXT NOT NULL,
    stored_path   TEXT NOT NULL,
    file_type     TEXT NOT NULL,            -- pdf | image | xlsx | xls | csv
    mime          TEXT,
    size_bytes    INTEGER NOT NULL,
    sha256        TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'queued',   -- queued|processing|done|failed
    progress      REAL NOT NULL DEFAULT 0,          -- 0..1
    stage         TEXT,
    page_count    INTEGER,
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    processing_ms INTEGER,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_documents_status ON documents(status, created_at);
CREATE INDEX IF NOT EXISTS ix_documents_sha ON documents(sha256);

CREATE TABLE IF NOT EXISTS pages (
    document_id   TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_no       INTEGER NOT NULL,         -- 1-based; for spreadsheets = sheet index
    label         TEXT,                     -- sheet name for spreadsheets
    method        TEXT NOT NULL,            -- text | ocr | table
    ocr_confidence REAL,
    text          TEXT NOT NULL,
    PRIMARY KEY (document_id, page_no)
);

CREATE TABLE IF NOT EXISTS invoices (
    id             TEXT PRIMARY KEY,
    document_id    TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    source_ref     TEXT,                    -- "pages 3-4" or "sheet Q1 rows 2-5"
    invoice_key    TEXT,                    -- normalised invoice number (dedupe / cross-verification)
    invoice_number TEXT,
    invoice_date   TEXT,                    -- ISO yyyy-mm-dd
    supplier_name  TEXT,
    customer_name  TEXT,
    subtotal       REAL,
    tax            REAL,
    total          REAL,
    currency       TEXT,
    data_json      TEXT NOT NULL,           -- full structured result incl. line items
    confidence_json TEXT NOT NULL,          -- per-field confidence 0..1
    extractor      TEXT NOT NULL,           -- rules | llm | rules+llm | table
    review_status  TEXT NOT NULL,           -- ok | needs_review | corrected
    embedding      BLOB,                    -- float32 vector for semantic search
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_inv_doc ON invoices(document_id);
CREATE INDEX IF NOT EXISTS ix_inv_number ON invoices(invoice_number);
CREATE INDEX IF NOT EXISTS ix_inv_key ON invoices(invoice_key);
CREATE INDEX IF NOT EXISTS ix_inv_supplier ON invoices(supplier_name);
CREATE INDEX IF NOT EXISTS ix_inv_review ON invoices(review_status);

CREATE TABLE IF NOT EXISTS validation_issues (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id  TEXT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    field       TEXT,
    code        TEXT NOT NULL,
    severity    TEXT NOT NULL,              -- error | warning
    message     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_issue_inv ON validation_issues(invoice_id);

CREATE TABLE IF NOT EXISTS history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    invoice_id  TEXT,
    event       TEXT NOT NULL,              -- uploaded|started|ocr|extracted|validated|failed|retry|corrected|done
    detail      TEXT,
    ts          REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_hist_doc ON history(document_id, ts);

CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    invoice_id UNINDEXED, document_id UNINDEXED, content, tokenize='porter unicode61'
);
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialized = set()


def connect() -> sqlite3.Connection:
    """One connection per thread (SQLite connections are not thread-safe)."""
    path = str(config.DB_PATH)
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == path:
        return conn
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    with _init_lock:
        if path not in _initialized:
            conn.executescript(SCHEMA)
            _initialized.add(path)
    _local.conn, _local.path = conn, path
    return conn


@contextmanager
def tx():
    conn = connect()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def now() -> float:
    return time.time()


def log(conn, document_id, event, detail=None, invoice_id=None):
    conn.execute(
        "INSERT INTO history(document_id, invoice_id, event, detail, ts) VALUES (?,?,?,?,?)",
        (document_id, invoice_id, event, json.dumps(detail) if detail is not None else None, now()),
    )


def row_to_dict(row):
    return dict(row) if row is not None else None
