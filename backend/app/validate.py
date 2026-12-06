"""Business validation rules. Each rule returns issues; `error` severity (or low
confidence) routes the invoice to manual review."""
import re
from datetime import date

from . import config
from .extract import CURRENCY_CODES

REQUIRED = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "total"]
RECOMMENDED = ["subtotal", "currency"]   # tax may legitimately be absent (0% rate)


def _close(a, b):
    return abs(a - b) <= max(config.AMOUNT_TOLERANCE_ABS, abs(b) * config.AMOUNT_TOLERANCE_REL)


def norm_invoice_number(n):
    return re.sub(r"[^A-Z0-9]", "", str(n).upper()) if n else None


def validate(data, conf, duplicates=None):
    """duplicates: list of dicts {invoice_id, document_id, filename} of other records with
    the same normalised invoice number + supplier. Returns list of issue dicts."""
    issues = []

    def add(field, code, severity, message):
        issues.append({"field": field, "code": code, "severity": severity, "message": message})

    for f in REQUIRED:
        if data.get(f) in (None, ""):
            add(f, "missing_field", "error", f"Required field '{f}' was not found")
    for f in RECOMMENDED:
        if data.get(f) in (None, ""):
            add(f, "missing_field", "warning", f"Field '{f}' was not found")

    # numeric sanity
    for f in ("subtotal", "tax", "total"):
        v = data.get(f)
        if v is None:
            continue
        if not isinstance(v, (int, float)):
            add(f, "invalid_number", "error", f"'{f}' is not a number: {v!r}")
        elif v < 0:
            add(f, "negative_amount", "warning", f"'{f}' is negative ({v}); credit note?")
        elif f == "total" and v == 0:
            add(f, "zero_total", "warning", "Total amount is zero")

    def num(x):
        return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None

    st, tx, tt = num(data.get("subtotal")), num(data.get("tax")), num(data.get("total"))
    if st is not None and tt is not None:
        expected = st + (tx or 0)
        if not _close(expected, tt):
            add("total", "total_mismatch", "error",
                f"subtotal ({st:,.2f}) + tax ({(tx or 0):,.2f}) = {expected:,.2f} but total is {tt:,.2f}")
    if st is not None and tx is not None and st > 0:
        rate = tx / st
        if rate > 0.35:
            add("tax", "implausible_tax_rate", "warning", f"Tax rate {rate:.1%} looks implausible")
    if tt is not None and st is not None and tt < st - 0.01 and (tx or 0) >= 0:
        add("total", "total_below_subtotal", "error", "Total is smaller than subtotal")

    items = data.get("line_items") or []
    for i, it in enumerate(items, 1):
        q, u, a = it.get("quantity"), it.get("unit_price"), it.get("amount")
        if a is None:
            add(f"line_items[{i}].amount", "missing_line_amount", "warning", f"Line {i} has no amount")
        if q is not None and u is not None and a is not None and not _close(q * u, a):
            add(f"line_items[{i}]", "line_math_error", "error",
                f"Line {i}: {q:g} x {u:,.2f} = {q * u:,.2f} but amount is {a:,.2f}")
        if q is not None and q <= 0:
            add(f"line_items[{i}].quantity", "invalid_quantity", "warning", f"Line {i} quantity is {q}")
    amts = [it.get("amount") for it in items if it.get("amount") is not None]
    if amts:
        s = sum(amts)
        target, label = (st, "subtotal") if st is not None else (tt, "total") if tx in (None, 0) else (None, None)
        if target is not None and not _close(s, target):
            add("line_items", "line_items_mismatch", "error",
                f"Line items sum to {s:,.2f} but {label} is {target:,.2f}")

    d = data.get("invoice_date")
    if d:
        try:
            dd = date.fromisoformat(d)
            if dd > date.today():
                add("invoice_date", "future_date", "warning", f"Invoice date {d} is in the future")
            if dd.year < 1990:
                add("invoice_date", "implausible_date", "warning", f"Invoice date {d} is implausible")
        except ValueError:
            add("invoice_date", "invalid_date", "error", f"Invalid date {d!r}")

    cur = data.get("currency")
    if cur and cur not in CURRENCY_CODES:
        add("currency", "unknown_currency", "warning", f"Unknown currency code {cur!r}")

    for dup in duplicates or []:
        add("invoice_number", "duplicate_invoice", "error",
            f"Duplicate of invoice {data.get('invoice_number')} already in '{dup['filename']}'")

    for f, c in (conf or {}).items():
        if data.get(f) not in (None, "", []) and c < config.LOW_CONFIDENCE:
            add(f, "low_confidence", "warning", f"Low extraction confidence for '{f}' ({c:.0%})")
    return issues


def review_status(issues, conf):
    if any(i["severity"] == "error" for i in issues):
        return "needs_review"
    if any(i["code"] == "low_confidence" for i in issues):
        return "needs_review"
    return "ok"
