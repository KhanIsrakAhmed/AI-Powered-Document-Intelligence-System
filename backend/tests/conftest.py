import io
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="docintel_test_")
os.environ["DOCINTEL_DATA_DIR"] = _TMP
os.environ["DOCINTEL_DB"] = str(Path(_TMP) / "test.db")
os.environ["DOCINTEL_NO_WORKERS"] = "1"          # tests drive the queue explicitly
os.environ["DOCINTEL_EMBEDDINGS"] = "0"          # deterministic hashed vectors, no model download
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pytest  # noqa: E402

import gen_dataset as G  # noqa: E402


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def invoice():
    G.R.seed(7)
    inv = G.make_invoice(1)
    inv["_layout"] = 0
    return inv


@pytest.fixture
def make_pdf():
    def _make(invs, layout=0):
        for i in invs:
            i["_layout"] = layout
        return G.pdf_bytes(invs)
    return _make


@pytest.fixture
def make_image():
    def _make(inv, level=0.2, fmt="PNG", dpi=150):
        inv["_layout"] = inv.get("_layout", 0)
        img = G.degrade(G.render(G.pdf_bytes([inv]), dpi=dpi), level)
        b = io.BytesIO()
        img.save(b, fmt, **({"quality": 50} if fmt == "JPEG" else {}))
        return b.getvalue()
    return _make


def drain():
    from app import worker
    worker.drain(timeout=300)
