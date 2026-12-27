# Invoice Extraction Mini-Evaluation Report

- **Evaluated at (UTC):** `2026-12-27T15:05:27.864445+00:00`
- **Model:** `gemini-3.5-flash-lite`
- **Dataset:** 25 invoices (17 PDFs, 8 PNGs; includes 4 intentionally miscalculated invoices)

## Summary Metrics

| Metric | Score |
| :--- | :--- |
| Parsed Without Error | **100.0%** |
| Total Amount Exact Match | **100.0%** |
| Subtotal Exact Match | **100.0%** |
| Tax Exact Match | **100.0%** |
| Vendor Name Exact Match | **96.0%** |
| Invoice Number Exact Match | **100.0%** |
| Invoice Date (`YYYY-MM-DD`) Exact Match | **100.0%** |
| Line-Item Count Exact Match | **100.0%** |
| Math Guardrail Overall Accuracy | **100.0%** |
| Bad-Math Anomaly Catch Rate | **100.0%** (4/4) |
| Average Latency | **3.08s** / invoice (median 2.38s) |

## Per-Document Results

| # | File | Currency | Total | Items | Guardrail | Latency | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `invoice_01_clean.pdf` | USD | PASS | PASS | PASS | 2.87s | clean |
| 2 | `invoice_02_clean.pdf` | USD | PASS | PASS | PASS | 1.93s | clean |
| 3 | `invoice_03_clean.pdf` | USD | PASS | PASS | PASS | 2.17s | clean |
| 4 | `invoice_04_clean.pdf` | USD | PASS | PASS | PASS | 2.16s | clean |
| 5 | `invoice_05_clean.pdf` | USD | PASS | PASS | PASS | 1.38s | clean |
| 6 | `invoice_06_clean.pdf` | IDR | PASS | PASS | PASS | 2.45s | clean |
| 7 | `invoice_07_clean.pdf` | IDR | PASS | PASS | PASS | 2.26s | clean |
| 8 | `invoice_08_clean.pdf` | IDR | PASS | PASS | PASS | 1.87s | clean |
| 9 | `invoice_09_clean.pdf` | IDR | PASS | PASS | PASS | 6.76s | clean |
| 10 | `invoice_10_clean.pdf` | IDR | PASS | PASS | PASS | 1.67s | clean |
| 11 | `invoice_11_clean.pdf` | USD | PASS | PASS | PASS | 5.94s | clean |
| 12 | `invoice_12_clean.pdf` | USD | PASS | PASS | PASS | 2.88s | clean |
| 13 | `invoice_13_clean.pdf` | USD | PASS | PASS | PASS | 1.85s | clean |
| 14 | `invoice_14_clean.pdf` | USD | PASS | PASS | PASS | 2.31s | clean |
| 15 | `invoice_15_clean.pdf` | USD | PASS | PASS | PASS | 6.51s | clean |
| 16 | `invoice_16_clean.png` | IDR | PASS | PASS | PASS | 7.69s | clean |
| 17 | `invoice_17_clean.png` | IDR | PASS | PASS | PASS | 2.78s | clean |
| 18 | `invoice_18_clean.png` | IDR | PASS | PASS | PASS | 5.04s | clean |
| 19 | `invoice_19_clean.png` | IDR | PASS | PASS | PASS | 2.39s | clean |
| 20 | `invoice_20_clean.png` | IDR | PASS | PASS | PASS | 2.27s | clean |
| 21 | `invoice_21_clean.png` | USD | PASS | PASS | PASS | 2.44s | clean |
| 22 | `invoice_22_badmath.pdf` | USD | PASS | PASS | PASS | 2.17s | subtotal (359.00) + tax (28.72) = 387.72, tetapi total tertulis 422.72 |
| 23 | `invoice_23_badmath.pdf` | USD | PASS | PASS | PASS | 2.36s | Baris #1 ('Barcode Scanner USB'): 5.0 x 65.0 = 325.00, tetapi line_total tertulis 345.00 |
| 24 | `invoice_24_badmath.png` | USD | PASS | PASS | PASS | 2.38s | subtotal (553.50) + tax (55.35) = 608.85, tetapi total tertulis 643.85 |
| 25 | `invoice_25_badmath.png` | USD | PASS | PASS | PASS | 2.58s | Baris #1 ('Cat6A Shielded Patch Cable'): 1.0 x 14.0 = 14.00, tetapi line_total tertulis 34.00 |
