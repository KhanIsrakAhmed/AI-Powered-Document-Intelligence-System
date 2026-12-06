"""Map spreadsheet tables (any column naming) to invoice records.

Supports both layouts found in practice:
  * one row per invoice (header fields + totals in columns)
  * one row per line item, grouped by an invoice-number column
"""
import re

from .extract import parse_amount, parse_date

SYNONYMS = {
    "invoice_number": r"^(invoice|inv|bill|receipt)[\s_.]*(no|num|number|#|id|ref)?\.?$|^invoice$|^doc(ument)?[\s_]*(no|number)$",
    "invoice_date": r"^(invoice[\s_]*)?date$|^(issue|bill|invoice)[\s_]*date$|^date[\s_]*of[\s_]*issue$",
    "supplier_name": r"^(supplier|vendor|seller|from|company)([\s_]*name)?$",
    "customer_name": r"^(customer|client|buyer|bill[\s_]*to|sold[\s_]*to)([\s_]*name)?$",
    "subtotal": r"^(sub[\s_-]*total|net([\s_]*amount)?|amount[\s_]*(before|excl)[\s_.]*(tax|vat))$",
    "tax": r"^(tax|vat|gst|sales[\s_]*tax)([\s_]*amount)?$",
    "total": r"^(grand[\s_]*)?total([\s_]*amount)?$|^invoice[\s_]*total$|^amount[\s_]*due$|^total[\s_]*(incl|due).*$",
    "currency": r"^(currency|ccy|cur)$",
    "description": r"^(description|item|product|service|details|particulars)([\s_]*(name|description))?$",
    "quantity": r"^(qty|quantity|units|hours)$",
    "unit_price": r"^(unit[\s_]*(price|cost)|rate|price)$",
    "amount": r"^(amount|line[\s_]*(total|amount)|ext[\s_.]*price)$",
}
_RX = {k: re.compile(v, re.I) for k, v in SYNONYMS.items()}


def map_columns(columns):
    mapping = {}
    for col in columns:
        norm = re.sub(r"\s+", " ", str(col).strip().replace("_", " "))
        for field, rx in _RX.items():
            if field not in mapping and rx.match(norm):
                mapping[field] = col
                break
    return mapping


def _str(v):
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s or None


def _num(v):
    return parse_amount(v) if v is not None else None


def table_invoices(table):
    """Returns list of (data, confidence, source_ref). Empty if columns not recognised."""
    m = map_columns(table.columns)
    if "invoice_number" not in m and "total" not in m:
        return []
    line_level = "description" in m and ("amount" in m or "unit_price" in m)
    groups, order = {}, []
    for idx, row in enumerate(table.rows):
        key = _str(row.get(m["invoice_number"])) if "invoice_number" in m else f"row{idx}"
        if key is None:
            if line_level and order:        # continuation line of the previous invoice
                key = order[-1]
            else:
                continue
        if key not in groups:
            groups[key] = {"rows": [], "first": idx}
            order.append(key)
        groups[key]["rows"].append(row)
    out = []
    for key in order:
        rows = groups[key]["rows"]

        def first(field):
            if field not in m:
                return None
            for r in rows:
                if r.get(m[field]) not in (None, ""):
                    return r.get(m[field])
            return None

        data = {
            "invoice_number": _str(first("invoice_number")),
            "supplier_name": _str(first("supplier_name")),
            "customer_name": _str(first("customer_name")),
            "subtotal": _num(first("subtotal")),
            "tax": _num(first("tax")),
            "total": _num(first("total")),
            "currency": (_str(first("currency")) or "").upper() or None,
        }
        raw_date = first("invoice_date")
        data["invoice_date"] = parse_date(str(raw_date))[0] if raw_date is not None else None
        items = []
        if line_level:
            for r in rows:
                it = {"description": _str(r.get(m["description"])),
                      "quantity": _num(r.get(m.get("quantity"))) if "quantity" in m else None,
                      "unit_price": _num(r.get(m.get("unit_price"))) if "unit_price" in m else None,
                      "amount": _num(r.get(m.get("amount"))) if "amount" in m else None}
                if any(v is not None for v in it.values()):
                    items.append(it)
        data["line_items"] = items
        # structured source: a value present in a mapped column is near-certain
        conf = {k: (0.99 if data.get(k) not in (None, []) else 0.0) for k in data}
        start = groups[key]["first"] + 2
        ref = f"sheet '{table.sheet}' rows {start}-{start + len(rows) - 1}" if len(rows) > 1 \
            else f"sheet '{table.sheet}' row {start}"
        out.append((data, conf, ref))
    return out
