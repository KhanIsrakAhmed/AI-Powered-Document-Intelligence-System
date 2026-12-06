"""Cross-document verification (PDF<->PDF, PDF<->Excel/CSV, image<->spreadsheet...).

The same invoice often exists in several sources (the supplier's PDF, the scanned copy,
the ERP export spreadsheet). Records are matched on normalised invoice number and every
key field is compared; disagreements are reported field by field.
"""
from collections import defaultdict

from . import db
from .validate import _close, norm_invoice_number

COMPARE = ["invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]


def _same(field, a, b):
    if a is None or b is None:
        return None          # cannot compare
    if field in ("subtotal", "tax", "total"):
        return _close(float(a), float(b))
    na = "".join(ch for ch in str(a).lower() if ch.isalnum())
    nb = "".join(ch for ch in str(b).lower() if ch.isalnum())
    return na == nb or (len(na) > 4 and (na in nb or nb in na))


def reconcile(only_mismatches=False):
    rows = db.connect().execute(
        "SELECT i.*, d.filename, d.file_type FROM invoices i JOIN documents d ON d.id=i.document_id "
        "WHERE i.invoice_number IS NOT NULL").fetchall()
    groups = defaultdict(list)
    for r in rows:
        groups[norm_invoice_number(r["invoice_number"])].append(dict(r))
    out = []
    for key, recs in groups.items():
        if len({r["document_id"] for r in recs}) < 2:
            continue
        base = recs[0]
        diffs = []
        for other in recs[1:]:
            for f in COMPARE:
                s = _same(f, base[f], other[f])
                if s is False:
                    diffs.append({"field": f, "a": base[f], "b": other[f],
                                  "a_source": base["filename"], "b_source": other["filename"]})
        kinds = sorted({_family(r["file_type"]) for r in recs})
        item = {
            "invoice_number": base["invoice_number"],
            "pair_type": "-".join(kinds) if len(kinds) > 1 else f"{kinds[0]}-{kinds[0]}",
            "status": "mismatch" if diffs else "match",
            "sources": [{"invoice_id": r["id"], "document_id": r["document_id"], "filename": r["filename"],
                         "file_type": r["file_type"], "total": r["total"], "invoice_date": r["invoice_date"],
                         "supplier_name": r["supplier_name"]} for r in recs],
            "differences": diffs,
        }
        if not only_mismatches or diffs:
            out.append(item)
    out.sort(key=lambda x: (x["status"] != "mismatch", x["invoice_number"]))
    return out


def _family(file_type):
    return {"xlsx": "excel", "xls": "excel", "csv": "excel"}.get(file_type, file_type)
