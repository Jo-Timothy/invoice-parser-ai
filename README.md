# Automated Supplier Invoice Parser (`invoice-parser-ai`)

A production-oriented AI document extraction pipeline with **structured Pydantic v2 outputs**, **deterministic math guardrails**, **SHA-256 duplicate protection**, and a **Human-in-the-Loop Telegram Approval Gate** backed by **PostgreSQL (Supabase)**.

---

## Business Problem

Operations and finance teams lose hours every week manually re-typing supplier invoices (PDFs and photographed receipts) into spreadsheets or accounting tools. Naive LLM wrappers fail in production because:

1. **Unstructured outputs break downstream databases** when JSON keys or number formats drift.
2. **Silent arithmetic errors** slip into accounting ledgers if an OCR misreads a digit or a supplier's invoice doesn't add up.
3. **Duplicate uploads** cause double-recorded payables.
4. **Zero human oversight** makes finance teams reluctant to trust fully autonomous AI data entry.

**`invoice-parser-ai`** automates ~90% of manual invoice entry while keeping deterministic arithmetic verification and 1-click human approval in the loop.

---

## Architecture

```mermaid
flowchart LR
    Input["Upload PDF / Photo<br/>(FastAPI or Telegram Bot)"] --> Hash["SHA-256 File Hash<br/>(Anti-Duplicate Check)"]
    Hash -->|"Already Exists"| Dup["200 Duplicate<br/>(Skips AI Call)"]
    Hash -->|"New Document"| AI["Gemini Vision Structured Output<br/>(app/extractor.py + retry)"]
    AI --> Schema["Pydantic v2 Validation<br/>(app/schemas.py)"]
    Schema --> Guard["Deterministic Math Guardrails<br/>(app/guardrails.py)"]
    Guard --> DB[("PostgreSQL / Supabase:<br/>invoices & invoice_line_items")]
    DB --> TG["Telegram Approval Card<br/>[Approve] / [Reject]"]
    TG -->|"1-Click Review"| Decision["Idempotent Status Update<br/>(approved / rejected)"]
    Decision --> DB
```

---

## Key Capabilities

- **PDF & Image Vision Extraction (`app/extractor.py`)**: Uses the official `google-genai` SDK (`gemini-3.5-flash-lite`) with `response_schema=InvoiceExtraction` and automatic exponential backoff retries for transient `429` / `5xx` errors.
- **Deterministic Math & Format Guardrails (`app/guardrails.py`)**: Verifies `quantity × unit_price == line_total`, `sum(line_items) == subtotal`, `subtotal + tax == total` (currency-aware rounding tolerance for USD & IDR), and ISO date format. Discrepancies flag `math_check_passed = false` with explicit human-readable warnings instead of crashing or silently inserting bad numbers.
- **SHA-256 Duplicate Prevention (`app/db.py`, `app/main.py`)**: Computes the file hash before invoking Gemini — duplicate uploads return `200 duplicate` immediately without wasting AI quota or creating duplicate rows.
- **Telegram Human-in-the-Loop Approval Gate (`app/telegram_bot.py`)**:
  - Sends a formatted summary card with math check status, warnings, and inline **`[✅ Approve]` / `[❌ Reject]`** buttons.
  - Handles button clicks **idempotently** (`WHERE status = 'pending_approval'`), records reviewer & timestamp in PostgreSQL, and removes inline buttons after review.
  - Supports **direct PDF/photo uploads inside Telegram chat** in addition to the FastAPI REST endpoint.
- **Structured JSON Logging (`app/logging_config.py`)**: Emits JSON logs with `correlation_id` and automatic redaction for API keys, tokens, and database credentials.

---

## Benchmark Evaluation (25 Test Invoices)

Evaluated with [eval/run_eval.py](eval/run_eval.py) across a reproducible synthetic benchmark ([eval/generate_dataset.py](eval/generate_dataset.py)) of **25 supplier invoices** (17 PDFs + 8 PNGs including tilted scans, mixed USD & IDR currencies, and **4 intentionally miscalculated invoices**). Full per-document report: [eval/report.md](eval/report.md).

| Metric | Measured Score (`gemini-3.5-flash-lite`) |
| :--- | :--- |
| Parsed Without Error | **100.0%** (25/25; auto-recovered from 1 transient `503`) |
| Total Amount Exact Match | **100.0%** (25/25) |
| Subtotal & Tax Exact Match | **100.0%** (25/25) |
| Invoice Number & Date (`YYYY-MM-DD`) Exact Match | **100.0%** (25/25) |
| Line-Item Count Exact Match | **100.0%** (25/25) |
| Vendor Name Exact Match | **96.0%** (24/25; 1 diacritic OCR quirk on a tilted PNG scan) |
| Math Guardrail Overall Accuracy | **100.0%** (25/25) |
| Bad-Math Anomaly Catch Rate | **100.0%** (4/4 caught) |
| Average Processing Latency | **3.08s** / invoice (median **2.38s**) |

---

## Project Structure

```text
invoice-parser-ai/
├── app/
│   ├── main.py             # FastAPI endpoints (/health, /invoices/parse, /invoices, /decision)
│   ├── schemas.py          # Pydantic v2 LineItem, InvoiceExtraction & GuardrailResult
│   ├── extractor.py        # Gemini Vision/PDF Structured Output extractor + backoff retry
│   ├── guardrails.py       # Deterministic arithmetic & format validation
│   ├── db.py               # PostgreSQL/Supabase persistence & idempotent decision transitions
│   ├── telegram_bot.py     # Telegram approval cards, inline button handler & direct photo/PDF intake
│   └── logging_config.py   # Structured JSON logging with secret redaction
├── sql/
│   └── schema.sql          # PostgreSQL DDL for invoices & invoice_line_items
├── eval/
│   ├── generate_dataset.py # Reproducible 25-invoice benchmark generator (PDF + PNG + ground truth)
│   ├── run_eval.py         # Automated accuracy & latency benchmark runner
│   └── report.md           # Recorded benchmark evaluation report
├── tests/
│   └── test_invoice.py     # Isolated automated pytest suite (9 tests)
├── pyproject.toml
├── requirements.txt
├── .env.example
└── README.md
```

---

## Quick Start

### 1. Install dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure `.env`

```bash
cp .env.example .env
```

Set `DATABASE_URL`, `GEMINI_API_KEY`, `GEMINI_MODEL` (`gemini-3.5-flash-lite`), `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID`.

### 3. Initialize PostgreSQL tables

```bash
python -m app.db
```

### 4. Run API & Telegram Approval Bot

Open two terminals:

**Terminal 1 — FastAPI API**
```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

**Terminal 2 — Telegram Human-in-the-Loop Bot**
```bash
python -m app.telegram_bot
```

Upload an invoice via Swagger UI at `http://127.0.0.1:8000/docs` (`POST /invoices/parse`) or send a PDF/photo directly to your Telegram bot.

---

## Running Automated Tests & Evaluation

### Isolated `pytest` suite (no live API or DB calls required)

```bash
pytest -v
```

### Reproduce the 25-invoice benchmark

```bash
python -m eval.generate_dataset
python -m eval.run_eval --delay 1.5
```
