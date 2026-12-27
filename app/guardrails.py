from datetime import datetime
from app.schemas import GuardrailResult, InvoiceExtraction


def run_invoice_guardrails(invoice: InvoiceExtraction) -> GuardrailResult:
    """Validate invoice math and basic business rules without crashing on anomalies."""
    warnings: list[str] = []
    math_ok = True

    # Toleransi pembulatan: Rp1 untuk IDR, $0.02 untuk mata uang desimal seperti USD/EUR
    currency = invoice.currency.strip().upper()
    tolerance = 1.0 if currency == "IDR" else 0.02

    # 1. Cek format tanggal YYYY-MM-DD
    try:
        datetime.strptime(invoice.invoice_date.strip(), "%Y-%m-%d")
    except ValueError:
        warnings.append(
            f"Format tanggal tidak standar: '{invoice.invoice_date}' (diharapkan YYYY-MM-DD)"
        )

    # 2. Cek kode mata uang 3 huruf
    if len(currency) != 3 or not currency.isalpha():
        warnings.append(f"Kode mata uang tidak valid: '{invoice.currency}'")

    # 3. Cek apakah ada minimal 1 baris item
    if not invoice.line_items:
        math_ok = False
        warnings.append("Tidak ada baris item (line_items kosong)")

    # 4. Cek perkalian tiap baris: quantity * unit_price == line_total
    items_sum = 0.0
    for idx, item in enumerate(invoice.line_items, start=1):
        expected_line = round(item.quantity * item.unit_price, 2)
        items_sum += item.line_total
        if abs(expected_line - item.line_total) > tolerance:
            math_ok = False
            warnings.append(
                f"Baris #{idx} ('{item.description}'): "
                f"{item.quantity} x {item.unit_price} = {expected_line:.2f}, "
                f"tetapi line_total tertulis {item.line_total:.2f}"
            )

    items_sum = round(items_sum, 2)

    # 5. Cek jumlah semua item == subtotal
    if invoice.line_items and abs(items_sum - invoice.subtotal) > tolerance:
        math_ok = False
        warnings.append(
            f"Jumlah line_items ({items_sum:.2f}) tidak sama dengan subtotal ({invoice.subtotal:.2f})"
        )

    # 6. Cek subtotal + tax == total
    computed_total = round(invoice.subtotal + invoice.tax, 2)
    if abs(computed_total - invoice.total) > tolerance:
        math_ok = False
        warnings.append(
            f"subtotal ({invoice.subtotal:.2f}) + tax ({invoice.tax:.2f}) = {computed_total:.2f}, "
            f"tetapi total tertulis {invoice.total:.2f}"
        )

    # 7. Cek nilai negatif / nol yang mencurigakan
    if invoice.total <= 0:
        math_ok = False
        warnings.append(f"Total faktur harus lebih dari 0 (tertulis {invoice.total:.2f})")
    if invoice.tax < 0:
        math_ok = False
        warnings.append(f"Pajak tidak boleh negatif (tertulis {invoice.tax:.2f})")

    return GuardrailResult(
        math_check_passed=math_ok,
        warnings=warnings,
        computed_items_sum=items_sum,
        computed_total=computed_total,
    )


if __name__ == "__main__":
    # Tes 1: Faktur benar -> math_check_passed harus True
    valid_invoice = InvoiceExtraction(
        vendor_name="PT Kopi Nusantara",
        invoice_number="INV-2026-001",
        invoice_date="2026-12-27",
        currency="USD",
        line_items=[
            {"description": "Arabica Beans 5kg", "quantity": 2, "unit_price": 50.0, "line_total": 100.0},
            {"description": "Packaging Box", "quantity": 10, "unit_price": 2.5, "line_total": 25.0},
        ],
        subtotal=125.0,
        tax=12.5,
        total=137.5,
    )

    # Tes 2: Faktur salah hitung -> math_check_passed harus False + muncul warnings
    bad_invoice = InvoiceExtraction(
        vendor_name="CV Salah Hitung",
        invoice_number="INV-2026-002",
        invoice_date="27/12/2026",
        currency="USD",
        line_items=[
            {"description": "Server Rack", "quantity": 2, "unit_price": 100.0, "line_total": 250.0},
        ],
        subtotal=250.0,
        tax=25.0,
        total=300.0,
    )

    r1 = run_invoice_guardrails(valid_invoice)
    r2 = run_invoice_guardrails(bad_invoice)

    print("=== TES 1 (Faktur Normal) ===")
    print(r1.model_dump_json(indent=2))
    print("\n=== TES 2 (Faktur Salah Hitung) ===")
    print(r2.model_dump_json(indent=2))
