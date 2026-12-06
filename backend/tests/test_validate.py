"""Validation rules: missing fields, numeric errors, arithmetic consistency, duplicates."""
from app.validate import review_status, validate

GOOD = {"invoice_number": "A-1", "invoice_date": "2024-03-01", "supplier_name": "Acme", "customer_name": "Beta",
        "subtotal": 100.0, "tax": 15.0, "total": 115.0, "currency": "USD",
        "line_items": [{"description": "x", "quantity": 2, "unit_price": 50.0, "amount": 100.0}]}
CONF = {k: 0.95 for k in GOOD}


def codes(data, conf=CONF, dups=None):
    return {i["code"] for i in validate(data, conf, dups)}


def test_clean_invoice_passes():
    issues = validate(GOOD, CONF)
    assert issues == [] and review_status(issues, CONF) == "ok"


def test_missing_required_fields():
    d = {**GOOD, "invoice_number": None, "total": None}
    issues = validate(d, CONF)
    assert {i["field"] for i in issues if i["code"] == "missing_field"} >= {"invoice_number", "total"}
    assert review_status(issues, CONF) == "needs_review"


def test_total_mismatch_detected_even_when_small():
    assert "total_mismatch" in codes({**GOOD, "total": 115.5})
    assert "total_mismatch" not in codes({**GOOD, "total": 115.01})      # rounding tolerance


def test_line_math_and_line_sum():
    d = {**GOOD, "line_items": [{"description": "x", "quantity": 2, "unit_price": 50.0, "amount": 90.0}]}
    assert {"line_math_error", "line_items_mismatch"} <= codes(d)


def test_invalid_numbers_and_negative():
    assert "invalid_number" in codes({**GOOD, "tax": "fifteen"})
    assert "negative_amount" in codes({**GOOD, "subtotal": -100.0, "tax": 0.0, "total": -100.0,
                                       "line_items": []})


def test_implausible_tax_and_dates():
    assert "implausible_tax_rate" in codes({**GOOD, "tax": 60.0, "total": 160.0})
    assert "future_date" in codes({**GOOD, "invoice_date": "2999-01-01"})
    assert "invalid_date" in codes({**GOOD, "invoice_date": "2024-13-45"})
    assert "unknown_currency" in codes({**GOOD, "currency": "XYZ"})


def test_duplicate_flagged():
    issues = validate(GOOD, CONF, [{"invoice_id": "1", "document_id": "d", "filename": "a.pdf"}])
    assert any(i["code"] == "duplicate_invoice" and i["severity"] == "error" for i in issues)


def test_low_confidence_routes_to_review():
    conf = {**CONF, "supplier_name": 0.4}
    issues = validate(GOOD, conf)
    assert "low_confidence" in {i["code"] for i in issues}
    assert review_status(issues, conf) == "needs_review"
