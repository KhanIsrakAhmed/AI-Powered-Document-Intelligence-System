"""Optional LLM extraction through any free OpenAI-compatible endpoint (Groq free tier,
local Ollama, OpenRouter free models...). Disabled when LLM_BASE_URL is unset.

Hallucination guard: every value the model returns is *grounded* against the source
text. Values that cannot be found in the document are dropped (set to None), so the
LLM can never invent an invoice number, a party name or an amount.
"""
import json
import re

import httpx

from . import config
from .extract import FIELDS, amounts_in, parse_amount, parse_date

SYSTEM_PROMPT = """You are a meticulous accounts-payable data extraction engine.
Extract invoice data from the OCR/PDF text the user gives you.

Rules:
- Return ONLY a JSON object with exactly these keys:
  invoice_number, invoice_date, supplier_name, customer_name, subtotal, tax, total,
  currency, line_items (array of {description, quantity, unit_price, amount}).
- Copy values exactly as printed. Never guess, compute or invent a value.
  If a field is not present in the text, use null.
- invoice_date: ISO format YYYY-MM-DD.
- Amounts: plain numbers without currency symbols or thousands separators.
- currency: ISO 4217 code (USD, EUR, GBP, BDT, INR...) only if a code or an
  unambiguous symbol is printed; otherwise null.
- supplier_name = the party issuing the invoice; customer_name = the party billed.
- tax = total tax amount (sum if several tax lines)."""

USER_TEMPLATE = "Document text:\n<<<\n{text}\n>>>"


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def _grounded(field, value, text, norm_text, text_amounts, text_dates):
    if value in (None, "", []):
        return False
    if field in ("subtotal", "tax", "total", "amount", "unit_price", "quantity"):
        v = parse_amount(value)
        return v is not None and any(abs(v - a) < 0.005 for a in text_amounts)
    if field == "invoice_date":
        return value in text_dates
    if field == "currency":
        return True  # validated against ISO list elsewhere; symbol mapping is not literal
    nv = _norm(value)
    return len(nv) >= 2 and nv in norm_text


def _text_dates(text):
    dates = set()
    for line in text.splitlines():
        for chunk in re.split(r"\s{2,}", line):
            for pref in (False, True):
                d, _ = parse_date(chunk, pref)
                if d:
                    dates.add(d)
    return dates


def llm_extract(text):
    """Returns (data, grounded_flags) or raises on transport error."""
    text = text[:24000]   # keep within free-tier context limits
    payload = {
        "model": config.LLM_MODEL,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": USER_TEMPLATE.format(text=text)}],
    }
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"} if config.LLM_API_KEY else {}
    r = httpx.post(config.LLM_BASE_URL.rstrip("/") + "/chat/completions", json=payload,
                   headers=headers, timeout=config.LLM_TIMEOUT)
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"]
    raw = json.loads(re.sub(r"^```(?:json)?|```$", "", content.strip()))
    return ground(raw, text)


def ground(raw, text):
    norm_text = _norm(text)
    text_amounts = amounts_in(text)
    text_dates = _text_dates(text)
    data, flags = {}, {}
    for f in FIELDS:
        v = raw.get(f)
        ok = _grounded(f, v, text, norm_text, text_amounts, text_dates)
        if f in ("subtotal", "tax", "total"):
            v = parse_amount(v) if v is not None else None
        data[f] = v if ok else None
        flags[f] = ok
    items = []
    for it in raw.get("line_items") or []:
        if not isinstance(it, dict):
            continue
        clean = {}
        for k in ("description", "quantity", "unit_price", "amount"):
            v = it.get(k)
            if k == "description":
                clean[k] = v if v and _grounded("description", v, text, norm_text, [], set()) else None
            else:
                clean[k] = parse_amount(v) if _grounded(k, v, text, norm_text, text_amounts, set()) else None
        if any(clean.values()):
            items.append(clean)
    data["line_items"] = items
    flags["line_items"] = bool(items)
    if data["currency"]:
        data["currency"] = str(data["currency"]).upper()[:3]
    return data, flags


def merge(rules, rconf, llm, lflags):
    """Field-level merge. Agreement -> high confidence. Disagreement -> grounded LLM value
    wins (it read the whole context) but confidence drops so a human checks it."""
    data, conf = {}, {}
    for f in FIELDS:
        rv, lv = rules.get(f), llm.get(f)
        if lv is not None and rv is not None:
            same = (abs(float(lv) - float(rv)) < 0.005) if f in ("subtotal", "tax", "total") \
                else _norm(lv) == _norm(rv)
            data[f] = lv
            conf[f] = 0.99 if same else 0.7
        elif lv is not None:
            data[f], conf[f] = lv, 0.8
        else:
            data[f], conf[f] = rv, rconf.get(f, 0.0)
    ri, li = rules.get("line_items") or [], llm.get("line_items") or []
    if li and (not ri or len(li) >= len(ri)):
        data["line_items"], conf["line_items"] = li, 0.9 if len(li) == len(ri) else 0.75
    else:
        data["line_items"], conf["line_items"] = ri, rconf.get("line_items", 0.0)
    return data, conf
