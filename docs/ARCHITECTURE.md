# Architecture

## System overview

```mermaid
flowchart LR
    U[User / browser<br/>React + Vite UI] -->|multipart upload, polling, search, corrections| API
    EXT[Other systems] -->|REST + X-API-Key| API

    subgraph Server[FastAPI process]
        API[REST API<br/>app/main.py] -->|INSERT status=queued| DB
        W1[Worker thread 1] & W2[Worker thread N] -->|claim job atomically<br/>UPDATE ... RETURNING| DB
        subgraph Pipeline[Processing pipeline: app/pipeline.py]
            direction TB
            S[Type sniffing<br/>magic bytes vs extension] --> I{File type}
            I -->|PDF| P[PyMuPDF text layer<br/>per page]
            P -->|page has < 25 chars| O
            I -->|JPG/PNG/TIFF| O[RapidOCR<br/>denoise, upscale, deskew]
            I -->|XLSX/XLS/CSV| T[pandas + openpyxl/xlrd<br/>header detection, column synonyms]
            P & O --> L[Layout-preserving text]
            L --> SEG[Invoice segmentation<br/>multi-invoice PDFs]
            SEG --> RX[Rule extractor<br/>labels, columns, arithmetic]
            RX -.optional.-> LLM[Free LLM<br/>Groq / Ollama<br/>+ grounding check]
            T --> MAP[Column mapping<br/>row or line-level]
            RX & LLM & MAP --> V[Validation rules<br/>+ duplicate check]
            V --> E[Embeddings<br/>bge-small ONNX]
        end
        W1 & W2 --> Pipeline
    end

    Pipeline -->|pages, invoices, issues, history,<br/>FTS index, vectors| DB[(SQLite WAL<br/>FTS5 + vector blobs)]
    API -->|keyword: FTS5 BM25<br/>semantic: cosine in numpy| DB
    API --> CV[Cross-verification<br/>PDF↔PDF, PDF↔Excel]
    CV --> DB
    Pipeline --> FS[(Upload store<br/>server-generated names)]
```

**Request flow.** An upload returns `202 Accepted` right away with document ids. The file goes to disk under a
server-generated name, and the job row goes into SQLite. Worker threads claim queued rows atomically, run the
pipeline, and write results in one transaction. The UI polls `/api/documents` for progress, which is updated
every 2% of pages, so a 1000-page PDF reports smooth progress.

## Processing pipeline

| Stage | Implementation | Notes |
|---|---|---|
| Type check | `ingest.sniff_type` | The extension must be allowed **and** match the file's magic bytes, so disguised files are rejected at upload. |
| Digital PDF | PyMuPDF `get_text("words")` → `layout.render_lines` | Words are placed at character columns by x position, so table columns and label/value pairs survive. |
| Scanned page / image | RapidOCR (PaddleOCR models on ONNX Runtime) | Preprocessing: EXIF rotation, grayscale, upscale to ≥1500 px, median denoise, autocontrast, projection-profile deskew (±10°). Splits words the recogniser fused together. |
| Mixed PDFs | per page | Pages with a text layer use it; image-only pages are OCR'd. One broken page is recorded as `error` and the rest of the file is still processed. |
| Multi-page TIFF | Pillow `ImageSequence` | Each frame is a page. |
| Spreadsheets | pandas (openpyxl / xlrd / python CSV sniffer) | Every sheet is read. The header row is detected even below title rows. Column names are mapped through synonyms (`Inv #`, `Vendor Name`, `Net Amount`, `VAT`…). Supports one-row-per-invoice and one-row-per-line-item layouts. CSV encoding fallback: utf-8 → cp1252 → latin-1; delimiter auto-detected. |
| Segmentation | `extract.split_invoices` | A page with a new invoice number starts a new invoice; pages without one continue the current invoice. |
| Extraction | `extract.extract_rules` | Label-driven (`Invoice No`, `Bill To`, `Grand Total`, `VAT 15%`…) with OCR-tolerant regexes, a column-aware line-item parser, and multi-format date and amount parsing (`1.234,56`, `(12.00)`, `15Mar2024`…). Each field gets a confidence score; arithmetic agreement raises confidence. |
| LLM (optional) | `llm.py`, any OpenAI-compatible endpoint | Runs after the rules. Every returned value is **grounded**: it must literally appear in the document text, or it is set to `null`. Merge is per field: when both agree, confidence is 0.99; when they disagree, the LLM value is kept at lower confidence and the record goes to review. If the LLM call fails, the system falls back to the rules alone. |
| Validation | `validate.py` | See the rules below. |
| Indexing | `search.py` | The FTS5 row holds summary + full text. The embedding covers the summary (parties, items, amounts). |

### Validation rules

| Code | Severity | Rule |
|---|---|---|
| `missing_field` | error / warning | Missing invoice number, date, supplier, customer or total is an error; missing subtotal or currency is a warning. |
| `invalid_number`, `negative_amount`, `zero_total` | error / warning | Amounts must be numeric; negative amounts are flagged as possible credit notes. |
| `total_mismatch` | error | subtotal + tax ≠ total. Tolerance is max(0.05, 0.01%), so rounding passes but a 10-unit error on 3,375 is caught. |
| `total_below_subtotal` | error | Total is less than subtotal. |
| `line_math_error` | error | quantity × unit price ≠ line amount. |
| `line_items_mismatch` | error | Line amounts don't sum to the subtotal (or to the total when there is no tax). |
| `implausible_tax_rate` | warning | Tax is more than 35% of subtotal. |
| `future_date`, `implausible_date`, `invalid_date` | warning / error | Date sanity checks. |
| `unknown_currency` | warning | Not an ISO-4217 code from the supported list. |
| `duplicate_invoice` | error | Same normalised invoice number and supplier already exists in another document of the same kind (document vs spreadsheet). The same invoice in a PDF and in the ERP export is a *cross-reference*, shown in Cross-verify, not a duplicate. Byte-identical re-uploads are also reported at upload time (sha256). |
| `low_confidence` | warning → review | Any extracted field below 60% confidence. |

Any `error` or `low_confidence` issue sets `review_status = needs_review`. A manual correction re-runs every rule.
Corrected fields get confidence 1.0, and a reviewer can mark a record reviewed once no errors remain.

## Database schema

```mermaid
erDiagram
    documents ||--o{ pages : has
    documents ||--o{ invoices : contains
    documents ||--o{ history : logs
    invoices ||--o{ validation_issues : has
    invoices ||--|| search_fts : "indexed in"

    documents {
        text id PK
        text filename "original name (display only)"
        text stored_path "server-generated, never returned by API"
        text file_type "pdf|image|xlsx|xls|csv"
        int size_bytes
        text sha256 "duplicate-file detection"
        text status "queued|processing|done|failed (the job queue)"
        real progress "0..1"
        text stage
        int page_count
        int attempts "retry counter"
        text error
        int processing_ms
        real created_at
        real updated_at "also the retry not-before time"
    }
    pages {
        text document_id FK
        int page_no
        text label "sheet name"
        text method "text|ocr|table|error"
        real ocr_confidence
        text text "layout-preserving extracted text"
    }
    invoices {
        text id PK
        text document_id FK
        text source_ref "page 3-4 / sheet X rows 2-5"
        text invoice_key "normalised number (indexed)"
        text invoice_number
        text invoice_date "ISO"
        text supplier_name
        text customer_name
        real subtotal
        real tax
        real total
        text currency
        text data_json "full result incl. line_items"
        text confidence_json "per-field 0..1"
        text extractor "rules|rules+llm|table"
        text review_status "ok|needs_review|corrected"
        blob embedding "float32 vector"
    }
    validation_issues {
        int id PK
        text invoice_id FK
        text field
        text code
        text severity "error|warning"
        text message
    }
    history {
        int id PK
        text document_id FK
        text invoice_id
        text event "uploaded|started|retry|failed|done|corrected|reprocess_requested"
        text detail "JSON, e.g. correction old/new values"
        real ts
    }
    search_fts {
        text invoice_id
        text document_id
        text content "FTS5, porter stemming"
    }
```

Header fields are stored both as typed columns (for indexed filtering, sorting and reconciliation) and inside
`data_json` (the complete result with line items). DDL is in `backend/app/db.py`.

## Design decisions

| Decision | Why | Production path |
|---|---|---|
| **Python + FastAPI** backend instead of Node/NestJS | OCR, PDF and pandas libraries are Python-native. One language means no cross-process hops per page. | Unchanged |
| **SQLite (WAL) + FTS5** instead of PostgreSQL | Zero external services: it runs on any laptop. FTS5 gives BM25 keyword search. Only standard SQL types are used. | PostgreSQL with `tsvector` and `pgvector`. Only `db.py` and `search.py` change. |
| **DB-backed job queue + worker threads** instead of Redis/BullMQ | Jobs are durable (they survive restarts; interrupted jobs are re-queued at startup). Atomic claims, retries with exponential backoff (2s, 4s), and permanent vs transient errors are handled differently. | The same claim/retry contract maps onto Redis + RQ/Celery or BullMQ. Workers become separate processes on more machines. |
| **Vectors in SQLite + numpy cosine** instead of a vector DB | Exact search over 100k vectors takes a few ms. One store means no sync problems. | pgvector, Qdrant or FAISS above ~1M invoices. |
| **RapidOCR** instead of Tesseract | pip-installable (no system binary), PaddleOCR-quality models, CPU-friendly ONNX. | GPU ONNX runtime, or a managed OCR service for very high volume. |
| **Rules first, LLM optional** | Deterministic, free, offline, ~1 ms per page, and it never invents values. The LLM adds coverage of unseen layouts, and its output is grounded against the source text before use. | Turn on an LLM for long-tail layouts; route only low-confidence documents to it to control cost. |
| **Local embeddings** (bge-small, ONNX) | No API cost, documents never leave the machine, works offline. Falls back to hashed n-grams if the model can't load. | Same model on a GPU, or a hosted embedding API. |

## Performance

Measured on a CPU-only Windows PC (see [EVALUATION.md](EVALUATION.md)):
- Digital PDF: ~0.5 ms per page for text and extraction. A **1000-page PDF takes ~18 s end-to-end (≈57 pages/s)**,
  most of it embedding 1000 invoices.
- OCR: ~2–3 s per scanned page or image.
- 2% progress throttling, batch inserts, and one transaction per document keep write load low.
- Scaling out: raise `DOCINTEL_WORKERS`, or run more worker processes against a shared PostgreSQL + Redis. Each OCR
  page is independent, so OCR could also be split per page across workers.

## Security

- Optional API key (`DOCINTEL_API_KEY` → `X-API-Key` header) on every endpoint. CORS is limited to configured origins.
- Uploads: extension allowlist, magic-byte check (a renamed `.exe` → `.xlsx` is rejected), per-file size limit
  streamed in 1 MB chunks (no full-file buffering), maximum files per request, and empty files rejected.
- Files are stored under server-generated UUID names, so path traversal through file names is not possible. Server
  paths are never returned by the API or written into error messages.
- Every SQL statement is parameterised. Free-text search is converted into a quoted FTS5 query, so FTS syntax
  injection is neutralised.
- The global exception handler never returns stack traces. Responses get security headers (`nosniff`,
  `X-Frame-Options: DENY`, `no-referrer`).
- Password-protected and corrupt files fail safely with a clear message. They are not retried.
- With the LLM enabled, document text goes to the configured endpoint. Use local Ollama when documents must not
  leave the network.
