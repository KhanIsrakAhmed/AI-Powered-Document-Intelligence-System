"""Rule-based invoice field extraction from layout text.

Deterministic, offline and fast (~1 ms / page). Values are only returned when they are
literally present in the text; anything not found is `None` (never invented). Each
field gets a confidence score so uncertain values can be routed to manual review.
An optional LLM pass (llm.py) can refine the result; see `extract_invoice`.
"""
import re
from datetime import date

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name",
          "subtotal", "tax", "total", "currency"]

CURRENCY_CODES = {"USD", "EUR", "GBP", "BDT", "INR", "JPY", "AUD", "CAD", "CHF", "CNY", "SGD",
                  "AED", "SAR", "NZD", "HKD", "SEK", "NOK", "DKK", "PKR", "MYR", "THB", "ZAR"}
SYMBOLS = {"€": "EUR", "£": "GBP", "৳": "BDT", "₹": "INR", "¥": "JPY", "$": "USD", "Tk": "BDT", "Rs": "INR"}

CELL_SPLIT = re.compile(r"\S(?:.*?\S)??(?=\s{3,}|$)")
AMOUNT_RE = re.compile(
    r"(?<![\d.,/-])(?<![A-Za-z]{2})\(?-?(?:[$€£¥₹৳]\s?)?(?:\d{1,3}(?:[,.']\d{3})+|\d+)(?:[.,]\d{1,2})?\)?(?![\w%/]|[.,]\d)")


# ----------------------------------------------------------------- primitives
def cells(line):
    """Split a layout line into (start, end, text) cells separated by 3+ spaces."""
    return [(m.start(), m.end(), m.group()) for m in CELL_SPLIT.finditer(line)]


def _ocr_digits(s):
    # common OCR confusions inside numeric tokens
    if sum(c.isdigit() for c in s) >= max(1, len(s) // 2):
        s = s.translate(str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1"}))
    return s


def parse_amount(s):
    """'$1,234.56' -> 1234.56 ; '1.234,56' -> 1234.56 ; '(12.00)' -> -12.0 ; junk -> None."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = _ocr_digits(str(s).strip())
    neg = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^\d,.']", "", s).replace("'", "")
    if not s or not any(c.isdigit() for c in s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    elif s.count(".") > 1:
        parts = s.split(".")
        s = "".join(parts[:-1]) + "." + parts[-1] if len(parts[-1]) in (1, 2) else "".join(parts)
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def amounts_in(text):
    out = []
    for m in AMOUNT_RE.finditer(_ocr_digits(text)):
        v = parse_amount(m.group())
        if v is not None:
            out.append(v)
    return out


MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
DATE_PATTERNS = [
    re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b"),
    re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b"),
    re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?[\s-]*([A-Za-z]{3,9})\.?,?[\s-]*(\d{4})\b"),
    re.compile(r"([A-Za-z]{3,9})\.?\s*(\d{1,2})(?:st|nd|rd|th)?[,.]?\s*(\d{4})\b"),
]


def parse_date(s, prefer_monthfirst=False):
    """Returns (iso_date, confidence) or (None, 0)."""
    for k, pat in enumerate(DATE_PATTERNS):
        m = pat.search(s)
        if not m:
            continue
        try:
            conf = 0.95
            if k == 0:
                y, mo, d = int(m[1]), int(m[2]), int(m[3])
            elif k == 1:
                a, b, y = int(m[1]), int(m[2]), int(m[3])
                y = y + 2000 if y < 100 else y
                if a > 12:
                    d, mo = a, b
                elif b > 12:
                    mo, d = a, b
                else:  # ambiguous dd/mm vs mm/dd
                    mo, d = (a, b) if prefer_monthfirst else (b, a)
                    conf = 0.6 if a != b else 0.95
            elif k == 2:
                d, mo, y = int(m[1]), MONTHS.get(m[2][:3].lower()), int(m[3])
            else:
                mo, d, y = MONTHS.get(m[1][:3].lower()), int(m[2]), int(m[3])
            if not mo:
                continue
            return date(y, mo, d).isoformat(), conf
        except (ValueError, TypeError):
            continue
    return None, 0.0


# --------------------------------------------------------------------- labels
INV_NO = re.compile(r"^(?:tax\s+)?(?:invoice|inv|bill|receipt)\s*\.?\s*(?:no\.?|number|num|#|id|ref(?:erence)?)?\s*[:#.\-]?\s*", re.I)
INV_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-/_.]*")
DATE_LABEL = re.compile(r"^(?:invoice\s*da[tl1]e|da[tl1]e\s*of\s*issue|issue\s*da[tl1]e|issued(?:\s*on)?|bill\s*da[tl1]e|da[tl1]e)\s*[:.\-]?\s*", re.I)
SUPPLIER_LABEL = re.compile(r"^(?:from|supplier(?:\s*name)?|vendor(?:\s*name)?|seller|sold\s*by|billed\s*by|issued\s*by)\s*[:.\-]?\s*", re.I)
CUSTOMER_LABEL = re.compile(r"^(?:b[il1|]{1,3}(?:ed)?\s*to|invoice\s*to|sold\s*to|customer(?:\s*name)?|client(?:\s*name)?|buyer)\s*[:.\-]?\s*", re.I)

SUBTOTAL_LABEL = re.compile(r"^(?:sub\s*-?\s*tota[l1]|net\s*(?:amount|total)|(?:total|amount)\s+(?:before|excl\.?|excluding)\s+(?:tax|vat))\b", re.I)
TAX_LABEL = re.compile(r"^(?:total\s+)?(?:sales\s+tax|tax(?:\s+amount)?|vat|gst|hst|cgst|sgst|igst)(?![a-z])(?!\s*(?:id|no\b|number|reg|invoice))", re.I)
TOTAL_LABEL = re.compile(r"^(grand\s+total|invoice\s+total|total\s+amount|total\s+due|total\s+payable|amount\s+payable|total(?:\s+\((?:incl|inc)[^)]*\)|\s+incl\.?[\w\s.]*)?|amount\s+due|balance\s+due)\b", re.I)
TOTAL_PRIORITY = {"grand": 3, "invoice": 3, "total amount": 3, "total due": 3, "total payable": 3,
                  "amount payable": 2, "total": 2, "amount due": 1, "balance due": 1}
TITLE_WORDS = re.compile(r"^(?:tax\s+)?(?:invoice|receipt|bill|statement|page\s+\d+|original|copy)\b", re.I)


def _value_after(cell_text, m, row_cells, ci):
    """Value of a label: rest of the cell, else the next cell on the right."""
    rest = cell_text[m.end():].strip()
    if rest:
        return rest
    if ci + 1 < len(row_cells):
        return row_cells[ci + 1][2]
    return ""


def _value_below(lines, li, start, end, max_down=2):
    for nxt in range(li + 1, min(li + 1 + max_down, len(lines))):
        for s, e, t in cells(lines[nxt]):
            if s < end + 4 and e > start - 4:
                return t
    return ""


def _scan(lines):
    """Yield (line_idx, cell_idx, start, end, text, row_cells) for every cell."""
    for li, line in enumerate(lines):
        rc = cells(line)
        for ci, (s, e, t) in enumerate(rc):
            yield li, ci, s, e, t, rc


def find_invoice_number(lines):
    for li, ci, s, e, t, rc in _scan(lines):
        m = INV_NO.match(t)
        if not m or (m.end() == 0):
            continue
        label = t[:m.end()].lower()
        if not re.search(r"no|number|num|#|id|ref|:", label) and "invoice" not in label:
            continue
        val = _value_after(t, m, rc, ci) or _value_below(lines, li, s, e)
        tok = INV_TOKEN.match(val.strip()) if val else None
        if tok and any(c.isdigit() for c in tok.group()) and not DATE_PATTERNS[0].fullmatch(tok.group()):
            v = tok.group().rstrip(".-/")
            if len(v) >= 3:
                return v, 0.95
    return None, 0.0


def find_date(lines, prefer_monthfirst=False):
    fallback = None
    for li, ci, s, e, t, rc in _scan(lines):
        low = t.lower()
        if re.match(r"^(due|delivery|order|ship|payment|period|print)", low):
            continue
        m = DATE_LABEL.match(t)
        if m:
            val = _value_after(t, m, rc, ci) or _value_below(lines, li, s, e)
            d, c = parse_date(val, prefer_monthfirst)
            if d:
                return d, c
        elif fallback is None and li < 25:
            d, c = parse_date(t, prefer_monthfirst)
            if d:
                fallback = (d, c * 0.7)
    return fallback or (None, 0.0)


def _clean_party(v):
    v = re.split(r"\s{3,}", v.strip())[0]
    v = re.sub(r"^[:\-\s]+", "", v).strip(" ,;")
    v = re.sub(r"\bL[il1]d\b\.?$", "Ltd", v)          # frequent OCR confusion
    if not re.search(r"[A-Za-z]{2,}", v) or len(v) > 80:
        return None
    if re.match(r"^[\w .#/]{1,25}:", v) or INV_NO.match(v) and any(c.isdigit() for c in v):
        return None  # another "Label: value" pair, not a name
    return v


def find_party(lines, label_re):
    for li, ci, s, e, t, rc in _scan(lines):
        m = label_re.match(t)
        if not m:
            continue
        # the label must be the whole cell or followed by a value on the same cell
        val = t[m.end():].strip() or _value_below(lines, li, s, e)
        v = _clean_party(val) if val else None
        if v and not label_re.match(v) and not CUSTOMER_LABEL.match(v) and not SUPPLIER_LABEL.match(v):
            return v, 0.9
    return None, 0.0


COMPANY_SUFFIX = re.compile(r"\b(ltd|limited|llc|inc|corp|corporation|co\.|company|gmbh|plc|pvt|s\.a\.|ag|bv|group|traders|enterprises|industries|solutions|services|organics|logistics|pharma)(?!\w)", re.I)


def guess_supplier(lines):
    """No supplier label: the issuer is normally the first prominent name on the page."""
    best, best_score = None, 0
    for li, line in enumerate(lines[:12]):
        for s, e, t in cells(line)[:1] if line.strip() else []:
            if TITLE_WORDS.match(t) or ":" in t or "@" in t or "www" in t.lower():
                continue
            if CUSTOMER_LABEL.match(t) or SUPPLIER_LABEL.match(t) or INV_NO.match(t) and any(c.isdigit() for c in t):
                continue
            if sum(c.isdigit() for c in t) > 3 or not re.search(r"[A-Za-z]{3,}", t):
                continue
            score = 1.0 + (2 if COMPANY_SUFFIX.search(t) else 0) - li * 0.1
            if score > best_score:
                best, best_score = t.strip(), score
    if best:
        return best, 0.75 if best_score >= 2.5 else 0.55
    return None, 0.0


def find_amounts(lines):
    found = {"subtotal": [], "tax": [], "total": []}
    for li, ci, s, e, t, rc in _scan(lines):
        for kind, rx in (("subtotal", SUBTOTAL_LABEL), ("total", TOTAL_LABEL), ("tax", TAX_LABEL)):
            m = rx.match(t)
            if not m:
                continue
            rest = t[m.end():]
            vals = amounts_in(rest)
            if not vals:
                for _, _, nt in rc[ci + 1:ci + 3]:
                    vals = amounts_in(nt)
                    if vals:
                        break
            if vals:
                prio = 0
                if kind == "total":
                    lab = m.group(1).lower()
                    prio = max((p for k, p in TOTAL_PRIORITY.items() if lab.startswith(k)), default=2)
                found[kind].append((vals[-1], prio, li))
            break  # one label per cell
    out, conf = {}, {}
    if found["subtotal"]:
        out["subtotal"], conf["subtotal"] = found["subtotal"][-1][0], 0.9
    if found["tax"]:
        # several tax lines (CGST+SGST, multiple VAT rates) are summed
        uniq = {li: v for v, _, li in found["tax"]}
        out["tax"], conf["tax"] = round(sum(uniq.values()), 2), 0.85
    if found["total"]:
        best = max(found["total"], key=lambda x: (x[1], x[2]))
        out["total"], conf["total"] = best[0], 0.9
    return out, conf


def find_currency(text):
    codes = re.findall(r"\b(" + "|".join(CURRENCY_CODES) + r")\b", text)
    if codes:
        return max(set(codes), key=codes.count), 0.95
    for sym in ("€", "£", "৳", "₹", "¥"):
        if sym in text:
            return SYMBOLS[sym], 0.9
    if re.search(r"\bTk\.?\s?\d", text):
        return "BDT", 0.8
    if re.search(r"\bRs\.?\s?\d", text):
        return "INR", 0.8
    if "$" in text:
        return "USD", 0.7      # '$' alone is ambiguous (AUD/CAD/SGD...)
    return None, 0.0


# ----------------------------------------------------------------- line items
COL_KIND = [
    ("unit_price", re.compile(r"^(unit\s*(price|cost|rate)|rate|price|each|u/?p)\b", re.I)),
    ("qty", re.compile(r"^([qa]ty|quantity|units?|hrs|hours|pcs|no\.? of)\b", re.I)),
    ("amount", re.compile(r"^(amount|line\s*tota[l1]|tota[l1]|ext\.?\s*price|net|value|subtotal)\b", re.I)),
    ("description", re.compile(r"^(description|item|product|service|particulars|details|article)", re.I)),
]


def find_line_items(lines):
    header_li, cols = None, []
    for li, line in enumerate(lines):
        rc = cells(line)
        kinds = []
        for s, e, t in rc:
            k = next((k for k, rx in COL_KIND if rx.match(t)), None)
            kinds.append((s, e, k))
        ks = {k for _, _, k in kinds}
        nums = ks & {"qty", "unit_price", "amount"}
        if ("description" in ks and nums & {"amount", "unit_price"} and len(rc) >= 2) or \
                (len(nums) >= 2 and len(rc) >= 3 and kinds[0][2] is None):
            if kinds[0][2] is None:
                kinds[0] = (kinds[0][0], kinds[0][1], "description")
            if "amount" not in nums and kinds[-1][2] is None:
                # last column header unreadable (OCR): the right-most column is the amount
                kinds[-1] = (kinds[-1][0], kinds[-1][1], "amount")
            header_li, cols = li, kinds
            break
    if header_li is None:
        return [], 0.0
    num_cols = [(s, e, k) for s, e, k in cols if k in ("qty", "unit_price", "amount")]
    items, blank = [], 0
    for line in lines[header_li + 1:]:
        if not line.strip():
            blank += 1
            if blank >= 3 and items:
                break
            continue
        blank = 0
        rc = cells(line)
        if rc and (SUBTOTAL_LABEL.match(rc[0][2]) or TOTAL_LABEL.match(rc[0][2]) or TAX_LABEL.match(rc[0][2])):
            break
        if any(SUBTOTAL_LABEL.match(t) or TOTAL_LABEL.match(t) for _, _, t in rc):
            break
        item = {"description": None, "quantity": None, "unit_price": None, "amount": None}
        desc_parts = []
        for s, e, t in rc:
            v = parse_amount(t) if AMOUNT_RE.fullmatch(_ocr_digits(t.strip())) else None
            if v is None or not num_cols:
                desc_parts.append(t)
                continue
            centre = (s + e) / 2
            # right-aligned numbers: nearest by right edge (or centre) works best
            k = min(num_cols, key=lambda c: min(abs(c[1] - e), abs((c[0] + c[1]) / 2 - centre)))[2]
            if item.get({"qty": "quantity"}.get(k, k)) is None:
                item[{"qty": "quantity"}.get(k, k)] = v
            else:
                desc_parts.append(t)
        has_num = any(item[k] is not None for k in ("quantity", "unit_price", "amount"))
        if has_num and not desc_parts and item["quantity"] is None and items and item["amount"] is not None \
                and _close(sum(i["amount"] or 0 for i in items), item["amount"]):
            break   # unlabeled subtotal row closing the table (label lost by OCR)
        desc = " ".join(desc_parts).strip() or None
        if has_num:
            item["description"] = desc
            if item["amount"] is None and item["quantity"] is not None and item["unit_price"] is not None:
                pass  # not computed: keep None rather than invent; validation flags it
            items.append(item)
        elif desc and items and len(desc) < 120:
            items[-1]["description"] = ((items[-1]["description"] or "") + " " + desc).strip()
    return items, (0.85 if items else 0.0)


# ------------------------------------------------------------------- top level
def extract_rules(text):
    lines = text.splitlines()
    data, conf = {}, {}
    data["currency"], conf["currency"] = find_currency(text)
    data["invoice_number"], conf["invoice_number"] = find_invoice_number(lines)
    data["invoice_date"], conf["invoice_date"] = find_date(lines, prefer_monthfirst=data["currency"] == "USD")
    data["supplier_name"], conf["supplier_name"] = find_party(lines, SUPPLIER_LABEL)
    if not data["supplier_name"]:
        data["supplier_name"], conf["supplier_name"] = guess_supplier(lines)
    data["customer_name"], conf["customer_name"] = find_party(lines, CUSTOMER_LABEL)
    if conf["supplier_name"] < 0.9 and data["supplier_name"] and data["customer_name"] and             data["supplier_name"].lower() == data["customer_name"].lower():
        data["supplier_name"], conf["supplier_name"] = None, 0.0   # the guess was the bill-to party
    amts, aconf = find_amounts(lines)
    for k in ("subtotal", "tax", "total"):
        data[k], conf[k] = amts.get(k), aconf.get(k, 0.0)
    data["line_items"], conf["line_items"] = find_line_items(lines)
    _consistency_boost(data, conf)
    return data, conf


def _close(a, b, tol=0.02):
    return a is not None and b is not None and abs(a - b) <= max(tol, abs(b) * 0.0001)


def _consistency_boost(data, conf):
    """Arithmetic agreement between independently extracted numbers raises confidence."""
    st, tx, tt = data.get("subtotal"), data.get("tax"), data.get("total")
    if st is not None and tt is not None and _close(st + (tx or 0), tt):
        for k in ("subtotal", "tax", "total"):
            if data.get(k) is not None:
                conf[k] = max(conf[k], 0.98)
    items = data.get("line_items") or []
    if items and st is not None and _close(sum(i["amount"] or 0 for i in items), st):
        conf["line_items"] = 0.97


def split_invoices(pages):
    """Group consecutive pages into invoices. A page that carries a *different* invoice
    number starts a new invoice; pages without one are continuation pages."""
    groups = []
    for p in pages:
        if not p.text.strip():
            if groups:
                groups[-1]["pages"].append(p)
            continue
        num, _ = find_invoice_number(p.text.splitlines()[:40])
        if not groups or (num and groups[-1]["number"] and num != groups[-1]["number"]) \
                or (num and not groups[-1]["number"] and groups[-1]["pages"]
                    and find_amounts(groups[-1]["text"].splitlines())[0].get("total") is not None):
            groups.append({"number": num, "pages": [p], "text": p.text})
        else:
            g = groups[-1]
            g["pages"].append(p)
            g["text"] += "\n\n" + p.text
            g["number"] = g["number"] or num
    return groups
