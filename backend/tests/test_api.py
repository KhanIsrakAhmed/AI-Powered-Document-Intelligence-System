"""REST API end to end: upload, status, results, search, corrections, reprocessing,
reconciliation and security controls."""
import io

import pandas as pd

from conftest import drain


def upload(client, *files):
    r = client.post("/api/documents", files=[("files", f) for f in files])
    assert r.status_code == 202
    return r.json()["documents"]


def test_upload_process_and_results(client, make_pdf, invoice):
    docs = upload(client, ("inv.pdf", make_pdf([invoice]), "application/pdf"))
    assert docs[0]["accepted"]
    did = docs[0]["id"]
    assert client.get(f"/api/documents/{did}/status").json()["status"] == "queued"
    drain()
    st = client.get(f"/api/documents/{did}/status").json()
    assert st["status"] == "done" and st["progress"] == 1
    d = client.get(f"/api/documents/{did}").json()
    assert "stored_path" not in d                       # no server paths leaked
    inv = d["invoices"][0]
    assert inv["invoice_number"] == invoice["invoice_number"]
    assert abs(inv["total"] - invoice["total"]) < 0.01
    assert {h["event"] for h in d["history"]} >= {"uploaded", "started", "done"}
    pages = client.get(f"/api/documents/{did}/pages").json()
    assert pages[0]["method"] == "text"


def test_multi_upload_mixed_types(client, make_pdf):
    import gen_dataset as G
    inv = G.make_invoice(77)
    buf = io.BytesIO()
    pd.DataFrame([{"Invoice No": inv["invoice_number"], "Supplier": inv["supplier_name"], "Total": inv["total"]}]
                 ).to_excel(buf, index=False)
    csv = b"invoice_number,supplier,total\nZ-1,Foo Ltd,10\n"
    docs = upload(client, ("a.pdf", make_pdf([G.make_invoice(78)]), "application/pdf"),
                  ("b.xlsx", buf.getvalue(), "application/octet-stream"), ("c.csv", csv, "text/csv"))
    assert all(d["accepted"] for d in docs)
    drain()
    for d in docs:
        assert client.get(f"/api/documents/{d['id']}/status").json()["status"] == "done"


def test_rejects_bad_files(client):
    docs = upload(client, ("x.exe", b"MZ\x90", "application/octet-stream"),
                  ("fake.pdf", b"hello", "application/pdf"), ("empty.png", b"", "image/png"))
    assert [d["accepted"] for d in docs] == [False, False, False]


def test_path_traversal_filename_is_neutralised(client, make_pdf, invoice):
    docs = upload(client, ("../../evil.pdf", make_pdf([invoice]), "application/pdf"))
    assert docs[0]["filename"] == "evil.pdf"


def test_corrupt_file_fails_and_reprocess(client, make_pdf, invoice):
    data = make_pdf([invoice])
    docs = upload(client, ("broken.pdf", data[: len(data) // 3], "application/pdf"))
    drain()
    did = docs[0]["id"]
    st = client.get(f"/api/documents/{did}/status").json()
    assert st["status"] == "failed" and st["error"] and st["attempts"] == 1   # permanent: not retried
    r = client.post("/api/jobs/reprocess-failed").json()
    assert did in r["requeued"]
    assert client.get(f"/api/documents/{did}/status").json()["status"] == "queued"
    drain()


def test_manual_correction_revalidates(client, make_pdf):
    import gen_dataset as G
    G.R.seed(3)
    inv = G.make_invoice(500, error="total")
    did = upload(client, ("wrong.pdf", make_pdf([inv]), "application/pdf"))[0]["id"]
    drain()
    i = client.get(f"/api/documents/{did}").json()["invoices"][0]
    assert i["review_status"] == "needs_review"
    assert "total_mismatch" in {x["code"] for x in i["issues"]}
    fixed = round(inv["subtotal"] + (inv["tax"] or 0), 2)
    r = client.patch(f"/api/invoices/{i['id']}", json={"total": fixed, "note": "checked paper copy"}).json()
    assert r["total"] == fixed and r["confidence"]["total"] == 1.0
    assert "total_mismatch" not in {x["code"] for x in r["issues"]}
    assert r["review_status"] in ("corrected", "ok")
    confirmed = client.patch(f"/api/invoices/{i['id']}",
                             json={"supplier_name": r["supplier_name"]}).json()
    assert confirmed["confidence"]["supplier_name"] == 1.0
    hist = client.get(f"/api/documents/{did}").json()["history"]
    assert any(h["event"] == "corrected" and h["detail"]["changes"]["total"]["new"] == fixed for h in hist)
    assert any(h["event"] == "corrected" and "supplier_name" in h["detail"]["verified_fields"] for h in hist)
    assert client.patch(f"/api/invoices/{i['id']}", json={"invoice_date": "15/03/2024"}).status_code == 422


def test_mark_reviewed_accepts_errors_and_normalizes_invoice_number(client, make_pdf):
    import gen_dataset as G
    inv = G.make_invoice(501, error="line")
    inv["invoice_number"] = f" {inv['invoice_number']} "
    did = upload(client, ("discounted.pdf", make_pdf([inv]), "application/pdf"))[0]["id"]
    drain()
    i = client.get(f"/api/documents/{did}").json()["invoices"][0]
    assert any(issue["severity"] == "error" for issue in i["issues"])

    r = client.patch(f"/api/invoices/{i['id']}", json={"mark_reviewed": True}).json()
    assert r["invoice_number"] == inv["invoice_number"].strip()
    assert r["data"]["invoice_number"] == inv["invoice_number"].strip()
    assert r["review_status"] == "corrected"
    assert any(issue["severity"] == "error" for issue in r["issues"])
    history = client.get(f"/api/documents/{did}").json()["history"]
    event = next(h for h in history if h["event"] == "corrected")
    assert event["detail"]["mark_reviewed"] is True
    assert event["detail"]["accepted_issues"]


def test_search_keyword_semantic_and_filters(client, make_pdf):
    import gen_dataset as G
    inv = G.make_invoice(900)
    inv["supplier_name"] = "Zebra Quantum Widgets Ltd"
    upload(client, ("z.pdf", make_pdf([inv]), "application/pdf"))
    drain()
    kw = client.get("/api/search", params={"q": "Zebra Quantum", "mode": "keyword"}).json()["results"]
    assert kw and kw[0]["supplier_name"] == "Zebra Quantum Widgets Ltd"
    sem = client.get("/api/search", params={"q": "zebra quantum widget", "mode": "semantic"}).json()["results"]
    assert sem[0]["supplier_name"] == "Zebra Quantum Widgets Ltd"
    flt = client.get("/api/search", params={"supplier": "zebra", "min_total": inv["total"] - 1,
                                            "max_total": inv["total"] + 1}).json()["results"]
    assert len(flt) == 1
    none = client.get("/api/search", params={"supplier": "zebra", "min_total": inv["total"] + 1}).json()
    assert none["results"] == []
    # FTS injection attempt is handled safely
    assert client.get("/api/search", params={"q": 'NEAR( " OR * -- ', "mode": "keyword"}).status_code == 200


def test_duplicate_and_cross_verification(client, make_pdf):
    import gen_dataset as G
    inv = G.make_invoice(321)
    pdf = make_pdf([inv])
    a = upload(client, ("orig.pdf", pdf, "application/pdf"))[0]["id"]
    drain()
    b = upload(client, ("copy.pdf", pdf, "application/pdf"))[0]
    assert b["duplicate_file_of"]["id"] == a                  # identical bytes detected at upload
    csv = (f"invoice_number,supplier_name,total\n{inv['invoice_number']},{inv['supplier_name']},"
           f"{inv['total'] + 5}\n").encode()
    upload(client, ("erp.csv", csv, "text/csv"))
    drain()
    copy_inv = client.get(f"/api/documents/{b['id']}").json()["invoices"][0]
    assert "duplicate_invoice" in {x["code"] for x in copy_inv["issues"]}
    rec = [r for r in client.get("/api/reconcile").json() if r["invoice_number"] == inv["invoice_number"]][0]
    assert rec["status"] == "mismatch" and "excel-pdf" == rec["pair_type"]
    assert any(d["field"] == "total" for d in rec["differences"])


def test_api_key_enforced(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "API_KEY", "s3cret")
    assert client.get("/api/documents").status_code == 401
    assert client.get("/api/documents", headers={"X-API-Key": "s3cret"}).status_code == 200


def test_upload_size_limit(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0)
    docs = upload(client, ("big.csv", b"a,b\n1,2\n", "text/csv"))
    assert not docs[0]["accepted"] and "limit" in docs[0]["error"]


def test_404s(client):
    assert client.get("/api/documents/nope").status_code == 404
    assert client.patch("/api/invoices/nope", json={}).status_code == 404
