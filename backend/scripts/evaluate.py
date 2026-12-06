"""End-to-end evaluation against the labeled dataset.

Runs every file through the real API + worker pipeline on a fresh database and measures:
field-level extraction accuracy (per field, per source type), hallucination rate,
line-item accuracy, invoice segmentation, validation-flag recall / false-flag rate,
cross-verification, processing time, document success rate and failure rate.

usage: python scripts/evaluate.py [--big]      (--big also times the 1000-page PDF)
Writes ../docs/EVALUATION.md and dataset/eval_results.json
"""
import json
import os
import re
import shutil
import statistics as st
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="docintel_eval_"))
os.environ["DOCINTEL_DATA_DIR"] = str(TMP)
os.environ["DOCINTEL_DB"] = str(TMP / "eval.db")
os.environ["DOCINTEL_NO_WORKERS"] = "1"
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app import config, worker  # noqa: E402
from app.main import app  # noqa: E402

DATA = ROOT / "dataset" / "eval"
FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]


def category(name):
    if name.endswith((".xlsx", ".xls", ".csv")):
        return "spreadsheet"
    if name.startswith("scanned"):
        return "scanned_pdf"
    if name.endswith(".pdf"):
        return "digital_pdf"
    return "image"


def norm(v):
    return re.sub(r"\s+", " ", str(v).strip().lower()) if v is not None else None


def same(field, pred, gt):
    if gt is None or pred is None:
        return pred is None and gt is None
    if field in ("subtotal", "tax", "total"):
        return abs(float(pred) - float(gt)) < 0.011
    return norm(pred) == norm(gt)


def run(big=False):
    client = TestClient(app)
    from app import search
    search.model_name()          # load the embedding model before timing starts
    labels = json.loads((DATA / "labels.json").read_text())
    names = sorted(labels)
    # keep the original before its re-sent copy so duplicate detection order is deterministic
    names.sort(key=lambda n: (n == "digital_resent_copy.pdf", n))
    t_upload = time.perf_counter()
    ids = {}
    rejected = {}
    for n in names:
        with open(DATA / n, "rb") as fh:
            r = client.post("/api/documents", files=[("files", (n, fh.read()))]).json()["documents"][0]
        if r["accepted"]:
            ids[n] = r["id"]
        else:
            rejected[n] = r["error"]
    t0 = time.perf_counter()
    worker.drain(timeout=1800)
    wall = time.perf_counter() - t0

    field_hits = defaultdict(lambda: [0, 0])          # field -> [correct, total]
    cat_hits = defaultdict(lambda: [0, 0])
    cat_field = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    halluc = [0, 0]                                    # [predicted-but-absent, absent-in-gt]
    items = {"invoices": 0, "count_ok": 0, "amounts_ok": 0}
    seg = {"expected": 0, "found": 0, "files_ok": 0, "files": 0}
    flags = {"expected": 0, "caught": 0, "clean": 0, "clean_flagged": 0}
    times = defaultdict(list)
    per_file = []
    doc_ok = doc_fail = expected_fail_ok = expected_fail_total = 0
    errors = []

    for n in names:
        lab = labels[n]
        if lab["expect_fail"]:
            expected_fail_total += 1
            if n in rejected:
                expected_fail_ok += 1
                per_file.append({"file": n, "status": "rejected at upload", "error": rejected[n]})
                continue
        if n in rejected:
            doc_fail += 1
            errors.append((n, rejected[n]))
            continue
        d = client.get(f"/api/documents/{ids[n]}").json()
        if lab["expect_fail"]:
            if d["status"] == "failed":
                expected_fail_ok += 1
            per_file.append({"file": n, "status": d["status"], "error": d["error"]})
            continue
        if d["status"] != "done":
            doc_fail += 1
            errors.append((n, d["error"]))
            per_file.append({"file": n, "status": d["status"], "error": d["error"]})
            continue
        doc_ok += 1
        cat = category(n)
        times[cat].append(d["processing_ms"])
        preds = d["invoices"]
        seg["files"] += 1
        seg["expected"] += len(lab["invoices"])
        seg["found"] += len(preds)
        seg["files_ok"] += len(preds) == len(lab["invoices"])
        by_num = {norm(p["invoice_number"]): p for p in preds if p["invoice_number"]}
        correct_fields = total_fields = 0
        for k, gt in enumerate(lab["invoices"]):
            p = by_num.get(norm(gt["invoice_number"])) or (preds[k] if k < len(preds) else None)
            pdata = p["data"] if p else {}
            for f in FIELDS:
                ok = same(f, pdata.get(f), gt[f])
                field_hits[f][0] += ok
                field_hits[f][1] += 1
                cat_hits[cat][0] += ok
                cat_hits[cat][1] += 1
                cat_field[cat][f][0] += ok
                cat_field[cat][f][1] += 1
                correct_fields += ok
                total_fields += 1
                if gt[f] is None:
                    halluc[1] += 1
                    halluc[0] += pdata.get(f) is not None
            if gt["line_items"]:
                items["invoices"] += 1
                pli = pdata.get("line_items") or []
                items["count_ok"] += len(pli) == len(gt["line_items"])
                items["amounts_ok"] += [round(i.get("amount") or 0, 2) for i in pli] == \
                    [round(i["amount"], 2) for i in gt["line_items"]]
            codes = {i["code"] for i in (p or {}).get("issues", [])}
            exp = set(gt["expected_issues"])
            if exp:
                flags["expected"] += 1
                flags["caught"] += bool(exp & codes) and (p or {}).get("review_status") == "needs_review"
            else:
                flags["clean"] += 1
                flags["clean_flagged"] += (p or {}).get("review_status") == "needs_review"
        per_file.append({"file": n, "category": cat, "status": "done", "ms": d["processing_ms"],
                         "pages": d["page_count"], "invoices": f"{len(preds)}/{len(lab['invoices'])}",
                         "field_accuracy": round(correct_fields / max(total_fields, 1), 3)})

    recon = client.get("/api/reconcile").json()
    pct = lambda a, b: round(100 * a / b, 1) if b else None  # noqa: E731
    valid_docs = len(names) - expected_fail_total
    res = {
        "llm": config.LLM_ENABLED and config.LLM_MODEL,
        "files": len(names), "valid_files": valid_docs, "corrupt_files": expected_fail_total,
        "document_success_rate": pct(doc_ok, valid_docs),
        "document_failure_rate": pct(doc_fail, valid_docs),
        "corrupt_files_rejected_gracefully": pct(expected_fail_ok, expected_fail_total),
        "overall_field_accuracy": pct(sum(v[0] for v in field_hits.values()), sum(v[1] for v in field_hits.values())),
        "field_accuracy": {f: pct(*field_hits[f]) for f in FIELDS},
        "accuracy_by_source": {c: pct(*v) for c, v in cat_hits.items()},
        "accuracy_by_source_field": {c: {f: pct(*v) for f, v in fv.items()} for c, fv in cat_field.items()},
        "hallucination_rate": pct(*halluc), "absent_fields": halluc[1],
        "line_items": {"invoices": items["invoices"], "count_accuracy": pct(items["count_ok"], items["invoices"]),
                       "exact_amounts_accuracy": pct(items["amounts_ok"], items["invoices"])},
        "segmentation": {**seg, "invoice_recall": pct(min(seg["found"], seg["expected"]), seg["expected"])},
        "validation": {"error_invoices": flags["expected"], "flag_recall": pct(flags["caught"], flags["expected"]),
                       "clean_invoices": flags["clean"],
                       "false_flag_rate": pct(flags["clean_flagged"], flags["clean"])},
        "cross_verification": {"groups": len(recon), "mismatches": sum(r["status"] == "mismatch" for r in recon),
                               "pairs": sorted({r["pair_type"] for r in recon})},
        "timing_ms": {c: {"n": len(v), "mean": round(st.mean(v)), "median": round(st.median(v)), "max": max(v)}
                      for c, v in times.items()},
        "queue_wall_clock_s": round(wall, 2), "workers": "1 (sequential drain)",
        "errors": errors, "per_file": per_file,
    }
    if big:
        res["big_pdf"] = bench_big(client)
    return res, recon


def bench_big(client):
    p = ROOT / "dataset" / "perf" / "big_1000_pages.pdf"
    if not p.exists():
        return None
    t = time.perf_counter()
    with open(p, "rb") as fh:
        doc_id = client.post("/api/documents", files=[("files", (p.name, fh.read()))]).json()["documents"][0]["id"]
    worker.drain(timeout=3600)
    total = time.perf_counter() - t
    d = client.get(f"/api/documents/{doc_id}").json()
    return {"pages": d["page_count"], "invoices_found": len(d["invoices"]), "status": d["status"],
            "seconds": round(total, 2), "pages_per_second": round(d["page_count"] / total, 1),
            "needs_review": sum(i["review_status"] == "needs_review" for i in d["invoices"])}


def report(res, recon):
    L = [f"# Evaluation report", "",
         f"_Generated by `backend/scripts/evaluate.py` on {time.strftime('%Y-%m-%d %H:%M')}. "
         f"All numbers below are measured, not estimated._", "",
         f"Extractor: **{'rules + LLM (' + res['llm'] + ')' if res['llm'] else 'rule-based (no LLM)'}**, "
         f"OCR: RapidOCR (ONNX, CPU), machine: local Windows PC, CPU only.", "",
         "## Dataset", "",
         f"{res['files']} files ({res['valid_files']} valid + {res['corrupt_files']} corrupted/fake), "
         f"{res['segmentation']['expected']} labeled invoices: digital PDFs in 3 layouts, a 10-invoice PDF, "
         "scanned PDFs at 6 degradation levels, PNG photos, low-quality JPEGs (110 dpi, q35, blur, noise), "
         "a 2-page TIFF, a multi-sheet XLSX (header row offset, row-level and line-level sheets), a legacy XLS "
         "and a CSV. Injected errors: wrong totals, line math errors, missing supplier/customer, a re-sent "
         "duplicate, and an ERP row whose total disagrees with the PDF.", "",
         "## Headline metrics", "", "| Metric | Value |", "|---|---|",
         f"| Document success rate (valid files) | **{res['document_success_rate']}%** |",
         f"| Document failure rate (valid files) | {res['document_failure_rate']}% |",
         f"| Corrupted files rejected gracefully | {res['corrupt_files_rejected_gracefully']}% |",
         f"| Overall field accuracy (8 header fields, exact match) | **{res['overall_field_accuracy']}%** |",
         f"| Hallucination rate (value returned where none printed) | {res['hallucination_rate']}% "
         f"of {res['absent_fields']} absent fields |",
         f"| Line items: correct count | {res['line_items']['count_accuracy']}% |",
         f"| Line items: all amounts exact | {res['line_items']['exact_amounts_accuracy']}% |",
         f"| Invoice segmentation (files with correct invoice count) | "
         f"{res['segmentation']['files_ok']}/{res['segmentation']['files']} |",
         f"| Validation: injected errors flagged for review | {res['validation']['flag_recall']}% "
         f"of {res['validation']['error_invoices']} |",
         f"| Validation: clean invoices wrongly flagged | {res['validation']['false_flag_rate']}% "
         f"of {res['validation']['clean_invoices']} |",
         f"| Cross-verification groups / mismatches found | {res['cross_verification']['groups']} / "
         f"{res['cross_verification']['mismatches']} ({', '.join(res['cross_verification']['pairs'])}) |",
         "", "## Field accuracy by source type", "",
         "| Field | " + " | ".join(res["accuracy_by_source_field"]) + " | All |",
         "|---|" + "---|" * (len(res["accuracy_by_source_field"]) + 1)]
    for f in FIELDS:
        L.append(f"| {f} | " + " | ".join(f"{v.get(f)}%" for v in res["accuracy_by_source_field"].values())
                 + f" | {res['field_accuracy'][f]}% |")
    L.append("| **all fields** | " + " | ".join(f"**{v}%**" for v in res["accuracy_by_source"].values())
             + f" | **{res['overall_field_accuracy']}%** |")
    L += ["", "## Processing time (per document, measured)", "", "| Source | Docs | Mean ms | Median ms | Max ms |",
          "|---|---|---|---|---|"]
    for c, t in res["timing_ms"].items():
        L.append(f"| {c} | {t['n']} | {t['mean']} | {t['median']} | {t['max']} |")
    L.append(f"\nWhole queue ({res['valid_files'] + res['corrupt_files']} files) drained in "
             f"{res['queue_wall_clock_s']} s with a single worker.")
    if res.get("big_pdf"):
        b = res["big_pdf"]
        L += ["", "## Large file: 1000-page PDF", "",
              f"{b['pages']} pages, {b['invoices_found']} invoices segmented, status `{b['status']}`, "
              f"**{b['seconds']} s end-to-end ({b['pages_per_second']} pages/s)** including extraction, "
              f"validation, embeddings and indexing. {b['needs_review']} invoices flagged for review."]
    L += ["", "## Per-file results", "", "| File | Type | Status | Invoices | Field acc. | ms |", "|---|---|---|---|---|---|"]
    for p in res["per_file"]:
        L.append(f"| {p['file']} | {p.get('category', '-')} | {p['status']}"
                 f"{(': ' + str(p.get('error'))[:70]) if p.get('error') else ''} | {p.get('invoices', '-')} | "
                 f"{p.get('field_accuracy', '-')} | {p.get('ms', '-')} |")
    L += ["", "## Cross-verification output", ""]
    for r in recon:
        L.append(f"- `{r['invoice_number']}` ({r['pair_type']}): **{r['status']}** "
                 + "; ".join(f"{d['field']}: {d['a']} vs {d['b']}" for d in r["differences"]))
    L += ["", "## Known errors and limits", "",
          "- Remaining OCR misses come from character-level misreads on the lowest-quality images "
          "(e.g. `Atlas` -> `Allias`, `£` not recognised so the currency is unknown). These are reported "
          "as missing/low-confidence and routed to review, never filled with a guess.",
          "- The dataset is synthetic (real invoices cannot be shared). It is varied on purpose (3 layouts, "
          "5 date formats, 4 currencies, noise/blur/rotation) but real-world accuracy on unseen layouts will "
          "be lower for the rule engine; enabling the LLM pass (see README) is the intended answer for that."]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    res, recon = run("--big" in sys.argv)
    (ROOT / "dataset" / "eval_results.json").write_text(json.dumps(res, indent=1, default=str))
    out = ROOT.parent / "docs" / "EVALUATION.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text(report(res, recon), encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k not in ("per_file", "accuracy_by_source_field")}, indent=1))
    shutil.rmtree(TMP, ignore_errors=True)
