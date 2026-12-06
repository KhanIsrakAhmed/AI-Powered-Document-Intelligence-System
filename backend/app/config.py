"""Central configuration. Everything is overridable through environment variables."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent          # backend/
DATA_DIR = Path(os.getenv("DOCINTEL_DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = Path(os.getenv("DOCINTEL_DB", DATA_DIR / "docintel.db"))

# --- Security ---------------------------------------------------------------
API_KEY = os.getenv("DOCINTEL_API_KEY", "")                # empty = auth disabled (local dev)
MAX_UPLOAD_MB = int(os.getenv("DOCINTEL_MAX_UPLOAD_MB", "200"))
MAX_FILES_PER_REQUEST = int(os.getenv("DOCINTEL_MAX_FILES", "50"))
CORS_ORIGINS = [o for o in os.getenv("DOCINTEL_CORS", "http://localhost:5173").split(",") if o]
ALLOWED_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".xlsx", ".xls", ".csv"}

# --- Processing -------------------------------------------------------------
WORKERS = int(os.getenv("DOCINTEL_WORKERS", "2"))
MAX_ATTEMPTS = int(os.getenv("DOCINTEL_MAX_ATTEMPTS", "3"))
MIN_TEXT_CHARS_PER_PAGE = 25      # below this a PDF page is treated as scanned -> OCR
OCR_DPI = int(os.getenv("DOCINTEL_OCR_DPI", "200"))
MAX_PDF_PAGES = int(os.getenv("DOCINTEL_MAX_PDF_PAGES", "5000"))

# --- LLM (optional, free providers) -----------------------------------------
# Any OpenAI-compatible endpoint works:
#   Groq (free tier):  LLM_BASE_URL=https://api.groq.com/openai/v1  LLM_MODEL=llama-3.3-70b-versatile
#   Ollama (local):    LLM_BASE_URL=http://localhost:11434/v1       LLM_MODEL=qwen2.5:3b
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "llama-3.3-70b-versatile")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "60"))
LLM_ENABLED = bool(LLM_BASE_URL)

# --- Search -----------------------------------------------------------------
EMBED_MODEL = os.getenv("DOCINTEL_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
EMBEDDINGS_ENABLED = os.getenv("DOCINTEL_EMBEDDINGS", "1") == "1"

# --- Validation -------------------------------------------------------------
AMOUNT_TOLERANCE_ABS = 0.05     # rounding of printed cents
AMOUNT_TOLERANCE_REL = 0.0001   # 0.01%: money must add up
LOW_CONFIDENCE = 0.6

for d in (DATA_DIR, UPLOAD_DIR):
    d.mkdir(parents=True, exist_ok=True)
