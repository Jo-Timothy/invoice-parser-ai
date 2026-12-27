from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str = Field(..., description="Nama barang atau jasa pada baris faktur")
    quantity: float = Field(..., description="Jumlah unit barang/jasa")
    unit_price: float = Field(..., description="Harga satuan sebelum subtotal")
    line_total: float = Field(..., description="Total harga untuk baris ini (quantity * unit_price)")


class InvoiceExtraction(BaseModel):
    vendor_name: str = Field(..., description="Nama perusahaan atau toko penerbit faktur")
    invoice_number: str = Field(..., description="Nomor unik faktur/nota")
    invoice_date: str = Field(..., description="Tanggal faktur dalam format YYYY-MM-DD")
    currency: str = Field(default="USD", description="Kode mata uang 3 huruf, misal USD atau IDR")
    line_items: list[LineItem] = Field(default_factory=list, description="Daftar item di faktur")
    subtotal: float = Field(..., description="Jumlah subtotal sebelum pajak")
    tax: float = Field(default=0.0, description="Nominal pajak (PPN/VAT/Tax), 0 jika tidak ada")
    total: float = Field(..., description="Total akhir yang harus dibayar (subtotal + tax)")
    notes: str = Field(default="", description="Catatan tambahan dari faktur jika ada")


class GuardrailResult(BaseModel):
    math_check_passed: bool
    warnings: list[str] = Field(default_factory=list)
    computed_items_sum: float
    computed_total: float
