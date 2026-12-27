"""Generate a reproducible 25-invoice synthetic benchmark dataset (PDF + PNG + ground_truth.json).

Includes:
- 15 clean PDF supplier invoices (USD & IDR, 1-5 line items, varied tax rates)
- 6 clean PNG scanned/photographed invoices (including slight rotation)
- 4 intentionally miscalculated invoices (2 PDF + 2 PNG) to test math guardrails
"""

import json
import random
from pathlib import Path
from typing import Any
from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont

DATASET_DIR = Path(__file__).resolve().parent / "dataset"

VENDORS = [
    ("Nusantara Coffee Roasters LLC", "USD", 0.10),
    ("CloudScale Hardware Supply", "USD", 0.08),
    ("Pacific Freight & Logistics Inc", "USD", 0.00),
    ("Metro Packaging Solutions", "USD", 0.10),
    ("Apex Office Tech Co", "USD", 0.07),
    ("PT Sumber Makmur Abadi", "IDR", 0.11),
    ("CV Sinar Jaya Elektronik", "IDR", 0.11),
    ("PT Karya Logistik Nusantara", "IDR", 0.00),
    ("UD Berkah Pangan Sejahtera", "IDR", 0.11),
    ("PT Prima Medika Alkes", "IDR", 0.11),
]

USD_CATALOG = [
    ("Arabica Specialty Beans 5kg", 58.0),
    ("Kraft Valve Coffee Bags (100pk)", 24.5),
    ("Cat6A Shielded Patch Cable", 14.0),
    ("24-Port Managed Switch", 240.0),
    ("Thermal Shipping Labels (Roll)", 18.75),
    ("Pallet Freight Handling", 115.0),
    ("Corrugated Carton Box L", 3.5),
    ("Barcode Scanner USB", 65.0),
    ("Cloud Backup Storage TB", 45.0),
    ("Ergonomic Monitor Stand", 72.5),
]

IDR_CATALOG = [
    ("Biji Kopi Robusta 10kg", 850000.0),
    ("Kardus Kemasan Tebal (50pcs)", 175000.0),
    ("Kertas Thermal 80mm (10 Roll)", 120000.0),
    ("Jasa Pengiriman Kargo Darat", 450000.0),
    ("Tinta Printer Pigment 100ml", 95000.0),
    ("Sarung Tangan Nitril Box", 65000.0),
    ("Gula Aren Cair 5 Liter", 140000.0),
    ("Plastik Vacuum Food Grade", 80000.0),
]


def _fmt_money(amount: float, currency: str) -> str:
    if currency == "IDR":
        return f"Rp {amount:,.0f}"
    return f"${amount:,.2f}"


def _build_invoice_spec(idx: int, rng: random.Random, *, file_format: str, bad_math: bool) -> dict[str, Any]:
    vendor_name, currency, tax_rate = VENDORS[(idx - 1) % len(VENDORS)]
    catalog = IDR_CATALOG if currency == "IDR" else USD_CATALOG
    num_items = rng.randint(1, 4)
    chosen = rng.sample(catalog, k=num_items)

    line_items = []
    subtotal = 0.0
    for desc, unit_price in chosen:
        qty = float(rng.randint(1, 5))
        line_total = round(qty * unit_price, 2)
        subtotal = round(subtotal + line_total, 2)
        line_items.append(
            {
                "description": desc,
                "quantity": qty,
                "unit_price": unit_price,
                "line_total": line_total,
            }
        )

    tax = round(subtotal * tax_rate, 0 if currency == "IDR" else 2)
    printed_total = round(subtotal + tax, 2)
    anomaly_note = ""

    if bad_math:
        # Introduce a clear arithmetic discrepancy on the printed invoice
        if idx % 2 == 0:
            delta = 50000.0 if currency == "IDR" else 35.0
            printed_total = round(printed_total + delta, 2)
            anomaly_note = "total_mismatch"
        else:
            delta = 25000.0 if currency == "IDR" else 20.0
            line_items[0]["line_total"] = round(line_items[0]["line_total"] + delta, 2)
            anomaly_note = "line_total_mismatch"

    day = rng.randint(1, 27)
    month = rng.randint(1, 12)
    invoice_date = f"2026-{month:02d}-{day:02d}"
    invoice_number = f"INV-2026-{idx:03d}"
    ext = "pdf" if file_format == "pdf" else "png"
    filename = f"invoice_{idx:02d}_{'badmath' if bad_math else 'clean'}.{ext}"

    return {
        "id": idx,
        "filename": filename,
        "mime_type": "application/pdf" if ext == "pdf" else "image/png",
        "vendor_name": vendor_name,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "currency": currency,
        "line_items": line_items,
        "subtotal": subtotal,
        "tax": tax,
        "total": printed_total,
        "expected_math_check_passed": not bad_math,
        "anomaly_type": anomaly_note,
    }


def _render_pdf(spec: dict[str, Any], out_path: Path) -> None:
    cur = spec["currency"]
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "SUPPLIER INVOICE", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 7, f"Vendor: {spec['vendor_name']}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 7, f"Invoice Number: {spec['invoice_number']}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 7, f"Invoice Date: {spec['invoice_date']}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 7, f"Currency: {cur}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(5)

    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(90, 8, "Description", border=1)
    pdf.cell(20, 8, "Qty", border=1, align="R")
    pdf.cell(40, 8, "Unit Price", border=1, align="R")
    pdf.cell(40, 8, "Line Total", border=1, align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "", 10)
    for item in spec["line_items"]:
        pdf.cell(90, 8, item["description"], border=1)
        pdf.cell(20, 8, f"{item['quantity']:g}", border=1, align="R")
        pdf.cell(40, 8, _fmt_money(item["unit_price"], cur), border=1, align="R")
        pdf.cell(
            40,
            8,
            _fmt_money(item["line_total"], cur),
            border=1,
            align="R",
            new_x="LMARGIN",
            new_y="NEXT",
        )

    pdf.ln(5)
    pdf.cell(150, 7, "Subtotal:", align="R")
    pdf.cell(40, 7, _fmt_money(spec["subtotal"], cur), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(150, 7, "Tax:", align="R")
    pdf.cell(40, 7, _fmt_money(spec["tax"], cur), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(150, 8, "Grand Total:", align="R")
    pdf.cell(40, 8, _fmt_money(spec["total"], cur), align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.output(str(out_path))


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/consola.ttf"):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default(size=size)


def _render_png(spec: dict[str, Any], out_path: Path, tilt_degrees: float = 0.0) -> None:
    cur = spec["currency"]
    img = Image.new("RGB", (920, 560), color=(252, 251, 247))
    draw = ImageDraw.Draw(img)
    title_font = _load_font(26)
    body_font = _load_font(18)
    bold_font = _load_font(20)

    y = 28
    draw.text((36, y), "SUPPLIER RECEIPT / INVOICE", fill=(20, 20, 20), font=title_font)
    y += 42
    for meta in (
        f"Vendor: {spec['vendor_name']}",
        f"Invoice No: {spec['invoice_number']}",
        f"Date: {spec['invoice_date']}",
        f"Currency: {cur}",
    ):
        draw.text((36, y), meta, fill=(35, 35, 35), font=body_font)
        y += 28

    y += 14
    draw.line([(36, y), (880, y)], fill=(120, 120, 120), width=2)
    y += 12
    draw.text((36, y), "Item", fill=(10, 10, 10), font=bold_font)
    draw.text((430, y), "Qty", fill=(10, 10, 10), font=bold_font)
    draw.text((515, y), "Unit Price", fill=(10, 10, 10), font=bold_font)
    draw.text((700, y), "Line Total", fill=(10, 10, 10), font=bold_font)
    y += 30
    draw.line([(36, y), (880, y)], fill=(180, 180, 180), width=1)
    y += 10

    for item in spec["line_items"]:
        draw.text((36, y), item["description"][:34], fill=(25, 25, 25), font=body_font)
        draw.text((435, y), f"{item['quantity']:g}", fill=(25, 25, 25), font=body_font)
        draw.text((515, y), _fmt_money(item["unit_price"], cur), fill=(25, 25, 25), font=body_font)
        draw.text((700, y), _fmt_money(item["line_total"], cur), fill=(25, 25, 25), font=body_font)
        y += 28

    y += 16
    draw.line([(36, y), (880, y)], fill=(120, 120, 120), width=2)
    y += 14
    draw.text((515, y), f"Subtotal: {_fmt_money(spec['subtotal'], cur)}", fill=(25, 25, 25), font=body_font)
    y += 28
    draw.text((515, y), f"Tax: {_fmt_money(spec['tax'], cur)}", fill=(25, 25, 25), font=body_font)
    y += 30
    draw.text((515, y), f"TOTAL: {_fmt_money(spec['total'], cur)}", fill=(0, 0, 0), font=bold_font)

    if tilt_degrees:
        img = img.rotate(tilt_degrees, expand=True, fillcolor=(245, 245, 245))

    img.save(out_path, format="PNG")


def generate_dataset() -> list[dict[str, Any]]:
    DATASET_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261227)

    # 15 clean PDFs, 6 clean PNGs, 2 bad-math PDFs, 2 bad-math PNGs = 25 invoices total
    plan: list[tuple[str, bool]] = (
        [("pdf", False)] * 15
        + [("png", False)] * 6
        + [("pdf", True)] * 2
        + [("png", True)] * 2
    )

    records: list[dict[str, Any]] = []
    for idx, (fmt, bad_math) in enumerate(plan, start=1):
        spec = _build_invoice_spec(idx, rng, file_format=fmt, bad_math=bad_math)
        out_path = DATASET_DIR / spec["filename"]
        if fmt == "pdf":
            _render_pdf(spec, out_path)
        else:
            tilt = rng.choice([-1.5, 0.0, 1.2, 2.0])
            _render_png(spec, out_path, tilt_degrees=tilt)
        records.append(spec)

    gt_path = DATASET_DIR / "ground_truth.json"
    gt_path.write_text(json.dumps(records, indent=2), encoding="utf-8")
    return records


if __name__ == "__main__":
    items = generate_dataset()
    clean_count = sum(1 for x in items if x["expected_math_check_passed"])
    bad_count = len(items) - clean_count
    print(f"Generated {len(items)} test invoices in {DATASET_DIR} ({clean_count} clean, {bad_count} bad-math).")
