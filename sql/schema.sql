CREATE TABLE IF NOT EXISTS invoices (
    id SERIAL PRIMARY KEY,
    file_sha256 VARCHAR(64) NOT NULL UNIQUE,
    filename VARCHAR(255) NOT NULL,
    mime_type VARCHAR(100) NOT NULL,
    vendor_name VARCHAR(255) NOT NULL,
    invoice_number VARCHAR(120) NOT NULL,
    invoice_date VARCHAR(50) NOT NULL,
    currency VARCHAR(10) NOT NULL DEFAULT 'USD',
    subtotal NUMERIC(14, 2) NOT NULL,
    tax NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    total NUMERIC(14, 2) NOT NULL,
    math_check_passed BOOLEAN NOT NULL,
    validation_warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    raw_extraction JSONB NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'pending_approval',
    telegram_message_id BIGINT,
    reviewed_by VARCHAR(120),
    reviewed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_invoices_status_created
    ON invoices (status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_invoices_vendor_number
    ON invoices (vendor_name, invoice_number);

CREATE TABLE IF NOT EXISTS invoice_line_items (
    id SERIAL PRIMARY KEY,
    invoice_id INT NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    quantity NUMERIC(12, 4) NOT NULL,
    unit_price NUMERIC(14, 2) NOT NULL,
    line_total NUMERIC(14, 2) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_invoice_line_items_invoice_id
    ON invoice_line_items (invoice_id);
