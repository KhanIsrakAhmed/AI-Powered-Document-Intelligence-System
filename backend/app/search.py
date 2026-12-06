"""Keyword search (SQLite FTS5, BM25) + semantic search (dense embeddings, cosine).

Embeddings: fastembed `bge-small-en-v1.5` (ONNX, CPU, ~70 MB, runs offline after the
first download). If the model cannot be loaded, a deterministic hashed char-n-gram
vectoriser is used so the feature degrades instead of breaking.
Vectors are stored as float32 blobs in the invoices table and searched with an in-memory
numpy matrix: exact search, a few ms for 100k vectors. Swap for pgvector/FAISS beyond that.
"""
import hashlib
import json
import re
import threading

import numpy as np

from . import config, db

_model = None
_model_lock = threading.Lock()
_model_name = None
HASH_DIM = 512


def _load_model():
    global _model, _model_name
    if _model is not None or _model_name == "hash":
        return
    with _model_lock:
        if _model is not None or _model_name == "hash":
            return
        if config.EMBEDDINGS_ENABLED:
            try:
                from fastembed import TextEmbedding
                _model = TextEmbedding(config.EMBED_MODEL, cache_dir=str(config.DATA_DIR / "models"))
                _model_name = config.EMBED_MODEL
                return
            except Exception:
                pass
        _model_name = "hash"


def _hash_embed(text):
    v = np.zeros(HASH_DIM, dtype=np.float32)
    t = " " + re.sub(r"\s+", " ", text.lower()) + " "
    for n in (3, 4):
        for i in range(len(t) - n + 1):
            h = int.from_bytes(hashlib.blake2b(t[i:i + n].encode(), digest_size=4).digest(), "little")
            v[h % HASH_DIM] += 1.0
    return v


def embed(texts, query=False):
    _load_model()
    if _model_name != "hash":
        # bge models expect an instruction prefix on short queries (query_embed adds it)
        gen = _model.query_embed(texts) if query else _model.embed(texts, batch_size=128)
        vecs = np.array(list(gen), dtype=np.float32)
    else:
        vecs = np.stack([_hash_embed(t) for t in texts])
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.maximum(norms, 1e-9)


def model_name():
    _load_model()
    return _model_name


def invoice_search_text(data, page_text=""):
    items = "; ".join(str(i.get("description") or "") for i in data.get("line_items") or [])
    head = (f"{items + '. ' if items else ''}Invoice {data.get('invoice_number') or ''} from "
            f"{data.get('supplier_name') or ''} to {data.get('customer_name') or ''} dated "
            f"{data.get('invoice_date') or ''}, total {data.get('total') or ''} {data.get('currency') or ''}.")
    return head + ("\n" + page_text if page_text else "")


def embed_text(search_text):
    """Only the compact semantic summary is embedded (~60 tokens): much faster than embedding
    full pages; the full text is still covered by the FTS keyword index."""
    return search_text.split("\n", 1)[0]


# ---------------------------------------------------------------- vector cache
_cache = {"ids": None, "matrix": None, "dirty": True}
_cache_lock = threading.Lock()


def invalidate():
    _cache["dirty"] = True


def _matrix():
    with _cache_lock:
        if _cache["dirty"]:
            rows = db.connect().execute(
                "SELECT id, embedding FROM invoices WHERE embedding IS NOT NULL").fetchall()
            if rows:
                _cache["ids"] = [r["id"] for r in rows]
                _cache["matrix"] = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
            else:
                _cache["ids"], _cache["matrix"] = [], None
            _cache["dirty"] = False
        return _cache["ids"], _cache["matrix"]


def semantic(query, limit=20):
    ids, mat = _matrix()
    if mat is None:
        return []
    q = embed([query], query=True)[0]
    if mat.shape[1] != q.shape[0]:
        return []
    scores = mat @ q
    top = np.argsort(-scores)[:limit]
    best = float(scores[top[0]])
    # relative cut-off: keep the band of results close to the best match
    return [(ids[i], float(scores[i])) for i in top if scores[i] >= best - 0.12]


def fts_query(q):
    """Turn free text into a safe FTS5 query (prefix match on each term)."""
    terms = re.findall(r"[\w\-]+", q)
    return " ".join('"' + t.replace('"', "") + '"*' for t in terms[:12])


def keyword(query, limit=50):
    fq = fts_query(query)
    if not fq:
        return []
    rows = db.connect().execute(
        "SELECT invoice_id, bm25(search_fts) AS score, snippet(search_fts, 2, '[', ']', ' … ', 12) AS snip "
        "FROM search_fts WHERE search_fts MATCH ? ORDER BY score LIMIT ?", (fq, limit)).fetchall()
    return [(r["invoice_id"], -float(r["score"]), r["snip"]) for r in rows]


def index_invoice(conn, invoice_id, document_id, text):
    conn.execute("DELETE FROM search_fts WHERE invoice_id=?", (invoice_id,))
    conn.execute("INSERT INTO search_fts(invoice_id, document_id, content) VALUES (?,?,?)",
                 (invoice_id, document_id, text))
