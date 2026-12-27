import hashlib
import os
from pathlib import Path
from typing import Any
from dotenv import load_dotenv
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from app.schemas import GuardrailResult, InvoiceExtraction

load_dotenv()

SCHEMA_SQL_PATH = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"


def compute_file_sha256(file_bytes: bytes) -> str:
    return hashlib.sha256(file_bytes).hexdigest()


def get_connection() -> psycopg.Connection:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError("DATABASE_URL is not configured in .env or environment")
    return psycopg.connect(database_url, prepare_threshold=None)


def check_db_connection() -> bool:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1;")
            return cur.fetchone() == (1,)


def init_schema() -> None:
    """Apply sql/schema.sql idempotently (CREATE TABLE IF NOT EXISTS)."""
    ddl = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(ddl)


def _serialize_invoice_row(row: dict[str, Any], line_items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    data = dict(row)
    for num_col in ("subtotal", "tax", "total"):
        if data.get(num_col) is not None:
            data[num_col] = float(data[num_col])
    for ts_col in ("reviewed_at", "created_at"):
        if data.get(ts_col) is not None and hasattr(data[ts_col], "isoformat"):
            data[ts_col] = data[ts_col].isoformat()
    if line_items is not None:
        cleaned_items = []
        for item in line_items:
            item_dict = dict(item)
            for col in ("quantity", "unit_price", "line_total"):
                if item_dict.get(col) is not None:
                    item_dict[col] = float(item_dict[col])
            cleaned_items.append(item_dict)
        data["line_items"] = cleaned_items
    return data


def find_invoice_by_sha256(file_sha256: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT * FROM invoices WHERE file_sha256 = %s;", (file_sha256,))
            row = cur.fetchone()
            if not row:
                return None
            cur.execute(
                "SELECT id, description, quantity, unit_price, line_total "
                "FROM invoice_line_items WHERE invoice_id = %s ORDER BY id ASC;",
                (row["id"],),
            )
            items = cur.fetchall()
            return _serialize_invoice_row(row, items)


def save_pending_invoice(
    *,
    file_sha256: str,
    filename: str,
    mime_type: str,
    extraction: InvoiceExtraction,
    guardrail: GuardrailResult,
) -> tuple[int, bool]:
    """Persist an extracted invoice and its line items atomically.

    Returns (invoice_id, is_duplicate).
    """
    insert_invoice_sql = """
        INSERT INTO invoices (
            file_sha256, filename, mime_type,
            vendor_name, invoice_number, invoice_date, currency,
            subtotal, tax, total,
            math_check_passed, validation_warnings, raw_extraction, status
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending_approval')
        ON CONFLICT (file_sha256) DO NOTHING
        RETURNING id;
    """
    insert_item_sql = """
        INSERT INTO invoice_line_items (invoice_id, description, quantity, unit_price, line_total)
        VALUES (%s, %s, %s, %s, %s);
    """

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                insert_invoice_sql,
                (
                    file_sha256,
                    filename,
                    mime_type,
                    extraction.vendor_name.strip(),
                    extraction.invoice_number.strip(),
                    extraction.invoice_date.strip(),
                    extraction.currency.strip().upper()[:10],
                    extraction.subtotal,
                    extraction.tax,
                    extraction.total,
                    guardrail.math_check_passed,
                    Jsonb(guardrail.warnings),
                    Jsonb(extraction.model_dump(mode="json")),
                ),
            )
            row = cur.fetchone()
            if not row:
                cur.execute("SELECT id FROM invoices WHERE file_sha256 = %s;", (file_sha256,))
                existing = cur.fetchone()
                return int(existing[0]), True

            invoice_id = int(row[0])
            for item in extraction.line_items:
                cur.execute(
                    insert_item_sql,
                    (
                        invoice_id,
                        item.description.strip(),
                        item.quantity,
                        item.unit_price,
                        item.line_total,
                    ),
                )
            return invoice_id, False


def get_invoice_by_id(invoice_id: int) -> dict[str, Any] | None:
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT * FROM invoices WHERE id = %s;", (invoice_id,))
            row = cur.fetchone()
            if not row:
                return None
            cur.execute(
                "SELECT id, description, quantity, unit_price, line_total "
                "FROM invoice_line_items WHERE invoice_id = %s ORDER BY id ASC;",
                (invoice_id,),
            )
            items = cur.fetchall()
            return _serialize_invoice_row(row, items)


def list_invoices(status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            if status:
                cur.execute(
                    "SELECT * FROM invoices WHERE status = %s ORDER BY created_at DESC LIMIT %s;",
                    (status, limit),
                )
            else:
                cur.execute(
                    "SELECT * FROM invoices ORDER BY created_at DESC LIMIT %s;",
                    (limit,),
                )
            rows = cur.fetchall()
            return [_serialize_invoice_row(r) for r in rows]


def update_invoice_decision(
    invoice_id: int,
    decision: str,
    reviewed_by: str,
) -> dict[str, Any] | None:
    """Idempotently transition an invoice from pending_approval -> approved or rejected.

    Returns updated row dict if transitioned, or None if not found or already reviewed.
    """
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")

    sql = """
        UPDATE invoices
        SET status = %s,
            reviewed_by = %s,
            reviewed_at = NOW()
        WHERE id = %s
          AND status = 'pending_approval'
        RETURNING *;
    """
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, (decision, reviewed_by.strip(), invoice_id))
            row = cur.fetchone()
            return _serialize_invoice_row(row) if row else None


def set_telegram_message_id(invoice_id: int, message_id: int) -> None:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE invoices SET telegram_message_id = %s WHERE id = %s;",
                (message_id, invoice_id),
            )


if __name__ == "__main__":
    init_schema()
    ok = check_db_connection()
    print("Schema diterapkan & koneksi DB berhasil!" if ok else "Koneksi DB gagal.")
