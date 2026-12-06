# AI prompts and AI-assisted development disclosure

## 1. AI used inside the product

| Component | Model | Where it runs | Purpose |
|---|---|---|---|
| OCR | RapidOCR (PaddleOCR PP-OCR detection + recognition models, ONNX) | local CPU | Text from scanned pages and images |
| Embeddings | `BAAI/bge-small-en-v1.5` via fastembed (ONNX) | local CPU | Semantic search |
| Extraction LLM (optional, off by default) | any OpenAI-compatible endpoint; example configs (not run live in this submission): Groq free tier `llama-3.3-70b-versatile`, Ollama `qwen2.5:3b` | Groq API or local Ollama | Refine rule-based extraction on unseen layouts |

The submitted evaluation numbers were measured **with the LLM disabled** (rule-based extractor only), because no API
key was configured on the evaluation machine. The LLM code path is covered by automated tests with a mocked
endpoint (`tests/test_extract.py::test_llm_call_is_grounded`, `test_llm_grounding_drops_hallucinations`,
`tests/test_failures.py::test_llm_outage_falls_back_to_rules`). To measure it live, set the variables in the
README and run `python scripts/evaluate.py`. The report records which extractor was used.

### Extraction prompt (verbatim, `backend/app/llm.py`)

System:
```
You are a meticulous accounts-payable data extraction engine.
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
- tax = total tax amount (sum if several tax lines).
```

User:
```
Document text:
<<<
{layout-preserving text of the invoice pages, max 24,000 chars}
>>>
```

Call settings: `temperature=0`, `response_format={"type": "json_object"}`.

### Hallucination controls (not prompt-only)
1. **Grounding.** Each returned string must appear in the document text (normalised: case, spaces and punctuation
   ignored). Each amount must equal a number printed in the document. Each date must equal a date found in the
   document. Anything else is replaced with `null` before it is stored.
2. **Field-level merge with the rule extractor.** When both agree, confidence is 0.99. When they disagree, the
   confidence is 0.70 and the record is routed to human review.
3. **Validation** re-checks every number arithmetically (subtotal + tax = total, quantity × price = amount, Σ lines =
   subtotal).
4. **Failure isolation.** An LLM timeout or outage never fails a document; the rule result is used instead.

## 2. AI-assisted development

This project was built with an AI coding assistant (**Anthropic Claude, via Claude Code**) working in the
candidate's local environment. The assistant wrote most of the code, tests, dataset generator, evaluation
harness and documentation, following the candidate's instructions. It worked iteratively: it ran the test suite and
the evaluation, read real OCR output, and fixed issues they exposed.

Bugs found and fixed through that measured loop (to show the numbers are real):
- The total tolerance was 0.5% relative, which let a 10-unit error on a 3,375 invoice pass. It is now 0.01%.
- A greedy cell-splitting regex merged the quantity and unit-price columns. A lazy quantifier fixed it.
- "Unit Price" matched the quantity column pattern (`Unit…`). Pattern order fixed.
- OCR-specific robustness was added after reading real OCR output: fused words (`InvoiceDate`), `Bl To` / `aty` / `Lid`
  misreads, `3.372.58` thousands separators, unlabeled subtotal rows, unreadable table headers.
- Embedding full page text made a 1000-page PDF take 68 s. Embedding only the semantic summary brought it to ~18–21 s.
- Library error messages leaked server file paths to the UI. They are now scrubbed (with a regression test).
- A label bug in the synthetic dataset generator.

Main instructions given to the assistant (paraphrased): build the AI document-intelligence assignment end to end,
locally, using the simplest stack that meets every requirement; use a free LLM where one is needed; no git or
GitHub.
