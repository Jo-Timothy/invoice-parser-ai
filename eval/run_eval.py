"""Run accuracy & guardrail evaluation across the synthetic 25-invoice benchmark dataset.

Usage:
    python -m eval.run_eval
    python -m eval.run_eval --delay 1.5 --limit 25
"""

import argparse
import json
import os
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from dotenv import load_dotenv
from app.extractor import extract_invoice_from_bytes
from app.guardrails import run_invoice_guardrails
from eval.generate_dataset import DATASET_DIR, generate_dataset

load_dotenv()

EVAL_DIR = Path(__file__).resolve().parent


def _num_close(a: float, b: float, currency: str) -> bool:
    tol = 1.0 if currency.upper() == "IDR" else 0.02
    return abs(float(a) - float(b)) <= tol


def _norm_text(value: str) -> str:
    return " ".join(value.strip().lower().split())


def run_evaluation(*, delay_seconds: float = 1.2, limit: int | None = None) -> dict[str, Any]:
    gt_path = DATASET_DIR / "ground_truth.json"
    if not gt_path.exists():
        generate_dataset()

    ground_truth: list[dict[str, Any]] = json.loads(gt_path.read_text(encoding="utf-8"))
    if limit is not None:
        ground_truth = ground_truth[:limit]

    model_name = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    rows: list[dict[str, Any]] = []
    latencies: list[float] = []

    for i, expected in enumerate(ground_truth, start=1):
        file_path = DATASET_DIR / expected["filename"]
        file_bytes = file_path.read_bytes()
        started = time.perf_counter()

        try:
            extracted = extract_invoice_from_bytes(
                file_bytes=file_bytes,
                mime_type=expected["mime_type"],
                model=model_name,
                max_retries=4,
                base_backoff=3.0,
            )
            guardrail = run_invoice_guardrails(extracted)
            elapsed = round(time.perf_counter() - started, 2)
            latencies.append(elapsed)

            cur = expected["currency"]
            vendor_ok = _norm_text(extracted.vendor_name) == _norm_text(expected["vendor_name"])
            inv_no_ok = _norm_text(extracted.invoice_number) == _norm_text(expected["invoice_number"])
            date_ok = extracted.invoice_date.strip() == expected["invoice_date"]
            subtotal_ok = _num_close(extracted.subtotal, expected["subtotal"], cur)
            tax_ok = _num_close(extracted.tax, expected["tax"], cur)
            total_ok = _num_close(extracted.total, expected["total"], cur)
            items_count_ok = len(extracted.line_items) == len(expected["line_items"])
            guardrail_ok = guardrail.math_check_passed == expected["expected_math_check_passed"]

            row = {
                "id": expected["id"],
                "filename": expected["filename"],
                "mime_type": expected["mime_type"],
                "currency": cur,
                "expected_math_ok": expected["expected_math_check_passed"],
                "predicted_math_ok": guardrail.math_check_passed,
                "error": None,
                "elapsed_s": elapsed,
                "vendor_ok": vendor_ok,
                "inv_no_ok": inv_no_ok,
                "date_ok": date_ok,
                "subtotal_ok": subtotal_ok,
                "tax_ok": tax_ok,
                "total_ok": total_ok,
                "items_count_ok": items_count_ok,
                "guardrail_ok": guardrail_ok,
                "warnings": guardrail.warnings,
            }
            print(
                f"[{i:02d}/{len(ground_truth)}] {expected['filename']:<28} "
                f"total={'OK' if total_ok else 'MISS'} "
                f"items={'OK' if items_count_ok else 'MISS'} "
                f"guardrail={'OK' if guardrail_ok else 'MISS'} "
                f"({elapsed:.2f}s)"
            )
        except Exception as exc:
            elapsed = round(time.perf_counter() - started, 2)
            row = {
                "id": expected["id"],
                "filename": expected["filename"],
                "mime_type": expected["mime_type"],
                "currency": expected["currency"],
                "expected_math_ok": expected["expected_math_check_passed"],
                "predicted_math_ok": None,
                "error": str(exc),
                "elapsed_s": elapsed,
                "vendor_ok": False,
                "inv_no_ok": False,
                "date_ok": False,
                "subtotal_ok": False,
                "tax_ok": False,
                "total_ok": False,
                "items_count_ok": False,
                "guardrail_ok": False,
                "warnings": [],
            }
            print(f"[{i:02d}/{len(ground_truth)}] {expected['filename']:<28} ERROR: {exc}")

        rows.append(row)
        if i < len(ground_truth) and delay_seconds > 0:
            time.sleep(delay_seconds)

    total_docs = len(rows)
    parsed_ok = sum(1 for r in rows if r["error"] is None)
    bad_math_docs = [r for r in rows if not r["expected_math_ok"]]
    bad_math_caught = sum(1 for r in bad_math_docs if r["predicted_math_ok"] is False)

    def pct(count: int, denom: int) -> float:
        return round((count / denom) * 100.0, 1) if denom else 0.0

    summary = {
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": model_name,
        "total_documents": total_docs,
        "pdf_documents": sum(1 for r in rows if r["mime_type"] == "application/pdf"),
        "png_documents": sum(1 for r in rows if r["mime_type"] == "image/png"),
        "parsed_without_error_pct": pct(parsed_ok, total_docs),
        "vendor_accuracy_pct": pct(sum(1 for r in rows if r["vendor_ok"]), total_docs),
        "invoice_number_accuracy_pct": pct(sum(1 for r in rows if r["inv_no_ok"]), total_docs),
        "invoice_date_accuracy_pct": pct(sum(1 for r in rows if r["date_ok"]), total_docs),
        "subtotal_accuracy_pct": pct(sum(1 for r in rows if r["subtotal_ok"]), total_docs),
        "tax_accuracy_pct": pct(sum(1 for r in rows if r["tax_ok"]), total_docs),
        "total_exact_match_pct": pct(sum(1 for r in rows if r["total_ok"]), total_docs),
        "line_item_count_accuracy_pct": pct(sum(1 for r in rows if r["items_count_ok"]), total_docs),
        "guardrail_overall_accuracy_pct": pct(sum(1 for r in rows if r["guardrail_ok"]), total_docs),
        "bad_math_catch_rate_pct": pct(bad_math_caught, len(bad_math_docs)),
        "bad_math_caught": bad_math_caught,
        "bad_math_total": len(bad_math_docs),
        "avg_latency_s": round(statistics.mean(latencies), 2) if latencies else 0.0,
        "median_latency_s": round(statistics.median(latencies), 2) if latencies else 0.0,
    }

    report_json = {"summary": summary, "results": rows}
    (EVAL_DIR / "results.json").write_text(json.dumps(report_json, indent=2), encoding="utf-8")
    _write_markdown_report(summary, rows, EVAL_DIR / "report.md")
    return report_json


def _write_markdown_report(summary: dict[str, Any], rows: list[dict[str, Any]], out_path: Path) -> None:
    lines = [
        "# Invoice Extraction Mini-Evaluation Report",
        "",
        f"- **Evaluated at (UTC):** `{summary['evaluated_at_utc']}`",
        f"- **Model:** `{summary['model']}`",
        f"- **Dataset:** {summary['total_documents']} invoices ({summary['pdf_documents']} PDFs, {summary['png_documents']} PNGs; includes {summary['bad_math_total']} intentionally miscalculated invoices)",
        "",
        "## Summary Metrics",
        "",
        "| Metric | Score |",
        "| :--- | :--- |",
        f"| Parsed Without Error | **{summary['parsed_without_error_pct']}%** |",
        f"| Total Amount Exact Match | **{summary['total_exact_match_pct']}%** |",
        f"| Subtotal Exact Match | **{summary['subtotal_accuracy_pct']}%** |",
        f"| Tax Exact Match | **{summary['tax_accuracy_pct']}%** |",
        f"| Vendor Name Exact Match | **{summary['vendor_accuracy_pct']}%** |",
        f"| Invoice Number Exact Match | **{summary['invoice_number_accuracy_pct']}%** |",
        f"| Invoice Date (`YYYY-MM-DD`) Exact Match | **{summary['invoice_date_accuracy_pct']}%** |",
        f"| Line-Item Count Exact Match | **{summary['line_item_count_accuracy_pct']}%** |",
        f"| Math Guardrail Overall Accuracy | **{summary['guardrail_overall_accuracy_pct']}%** |",
        f"| Bad-Math Anomaly Catch Rate | **{summary['bad_math_catch_rate_pct']}%** ({summary['bad_math_caught']}/{summary['bad_math_total']}) |",
        f"| Average Latency | **{summary['avg_latency_s']}s** / invoice (median {summary['median_latency_s']}s) |",
        "",
        "## Per-Document Results",
        "",
        "| # | File | Currency | Total | Items | Guardrail | Latency | Notes |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in rows:
        note = r["error"] or ("; ".join(r["warnings"][:1]) if r["warnings"] else "clean")
        lines.append(
            f"| {r['id']} | `{r['filename']}` | {r['currency']} | "
            f"{'PASS' if r['total_ok'] else 'FAIL'} | "
            f"{'PASS' if r['items_count_ok'] else 'FAIL'} | "
            f"{'PASS' if r['guardrail_ok'] else 'FAIL'} | "
            f"{r['elapsed_s']:.2f}s | {note} |"
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run invoice parser benchmark evaluation.")
    parser.add_argument("--delay", type=float, default=1.2, help="Delay in seconds between Gemini requests")
    parser.add_argument("--limit", type=int, default=None, help="Optional max number of invoices to evaluate")
    args = parser.parse_args()
    result = run_evaluation(delay_seconds=args.delay, limit=args.limit)
    print("\n=== EVALUATION SUMMARY ===")
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
