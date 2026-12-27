import json
import logging
from datetime import datetime, timezone
from typing import Any
import httpx
import pytest
from fastapi.testclient import TestClient
from app import db, main, telegram_bot
from app.guardrails import run_invoice_guardrails
from app.logging_config import JsonFormatter
from app.schemas import GuardrailResult, InvoiceExtraction


class InMemoryInvoiceDB:
    """Deterministic in-memory stand-in for PostgreSQL tables invoices & invoice_line_items."""

    def __init__(self) -> None:
        self.invoices: dict[int, dict[str, Any]] = {}
        self._seq = 0

    def check_db_connection(self) -> bool:
        return True

    def find_invoice_by_sha256(self, file_sha256: str) -> dict[str, Any] | None:
        for inv in self.invoices.values():
            if inv["file_sha256"] == file_sha256:
                return dict(inv)
        return None

    def save_pending_invoice(
        self,
        *,
        file_sha256: str,
        filename: str,
        mime_type: str,
        extraction: InvoiceExtraction,
        guardrail: GuardrailResult,
    ) -> tuple[int, bool]:
        existing = self.find_invoice_by_sha256(file_sha256)
        if existing:
            return int(existing["id"]), True

        self._seq += 1
        inv_id = self._seq
        record = {
            "id": inv_id,
            "file_sha256": file_sha256,
            "filename": filename,
            "mime_type": mime_type,
            "vendor_name": extraction.vendor_name,
            "invoice_number": extraction.invoice_number,
            "invoice_date": extraction.invoice_date,
            "currency": extraction.currency.upper(),
            "subtotal": extraction.subtotal,
            "tax": extraction.tax,
            "total": extraction.total,
            "math_check_passed": guardrail.math_check_passed,
            "validation_warnings": list(guardrail.warnings),
            "raw_extraction": extraction.model_dump(mode="json"),
            "status": "pending_approval",
            "telegram_message_id": None,
            "reviewed_by": None,
            "reviewed_at": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "line_items": [item.model_dump() for item in extraction.line_items],
        }
        self.invoices[inv_id] = record
        return inv_id, False

    def get_invoice_by_id(self, invoice_id: int) -> dict[str, Any] | None:
        inv = self.invoices.get(invoice_id)
        return dict(inv) if inv else None

    def list_invoices(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        rows = list(self.invoices.values())
        if status:
            rows = [r for r in rows if r["status"] == status]
        return rows[:limit]

    def update_invoice_decision(
        self,
        invoice_id: int,
        decision: str,
        reviewed_by: str,
    ) -> dict[str, Any] | None:
        inv = self.invoices.get(invoice_id)
        if not inv or inv["status"] != "pending_approval":
            return None
        inv["status"] = decision
        inv["reviewed_by"] = reviewed_by
        inv["reviewed_at"] = datetime.now(timezone.utc).isoformat()
        return dict(inv)

    def set_telegram_message_id(self, invoice_id: int, message_id: int) -> None:
        if invoice_id in self.invoices:
            self.invoices[invoice_id]["telegram_message_id"] = message_id


def _sample_extraction(*, total: float = 165.0) -> InvoiceExtraction:
    return InvoiceExtraction(
        vendor_name="Nusantara Coffee Roasters LLC",
        invoice_number="INV-TEST-001",
        invoice_date="2026-12-27",
        currency="USD",
        line_items=[
            {"description": "Arabica Beans 5kg", "quantity": 2, "unit_price": 60.0, "line_total": 120.0},
            {"description": "Valve Bags", "quantity": 10, "unit_price": 3.0, "line_total": 30.0},
        ],
        subtotal=150.0,
        tax=15.0,
        total=total,
    )


@pytest.fixture()
def fake_db(monkeypatch: pytest.MonkeyPatch) -> InMemoryInvoiceDB:
    store = InMemoryInvoiceDB()
    monkeypatch.setattr(db, "check_db_connection", store.check_db_connection)
    monkeypatch.setattr(db, "find_invoice_by_sha256", store.find_invoice_by_sha256)
    monkeypatch.setattr(db, "save_pending_invoice", store.save_pending_invoice)
    monkeypatch.setattr(db, "get_invoice_by_id", store.get_invoice_by_id)
    monkeypatch.setattr(db, "list_invoices", store.list_invoices)
    monkeypatch.setattr(db, "update_invoice_decision", store.update_invoice_decision)
    monkeypatch.setattr(db, "set_telegram_message_id", store.set_telegram_message_id)
    return store


@pytest.fixture()
def client(fake_db: InMemoryInvoiceDB) -> TestClient:
    return TestClient(main.app)


# 1. Guardrails pass on valid USD and IDR invoices
def test_guardrails_pass_on_valid_usd_and_idr_invoice() -> None:
    usd_res = run_invoice_guardrails(_sample_extraction(total=165.0))
    assert usd_res.math_check_passed is True
    assert usd_res.warnings == []

    idr_invoice = InvoiceExtraction(
        vendor_name="PT Sumber Makmur",
        invoice_number="INV-IDR-01",
        invoice_date="2026-12-27",
        currency="IDR",
        line_items=[
            {"description": "Kopi Robusta 10kg", "quantity": 2, "unit_price": 850000, "line_total": 1700000},
        ],
        subtotal=1700000,
        tax=187000,
        total=1887000,
    )
    idr_res = run_invoice_guardrails(idr_invoice)
    assert idr_res.math_check_passed is True
    assert idr_res.warnings == []


# 2. Guardrails catch line-item and grand-total math discrepancies
def test_guardrails_catch_line_item_and_total_mismatch() -> None:
    bad = InvoiceExtraction(
        vendor_name="CV Salah Hitung",
        invoice_number="INV-BAD-01",
        invoice_date="27/12/2026",
        currency="USD",
        line_items=[
            {"description": "Server Rack", "quantity": 2, "unit_price": 100.0, "line_total": 250.0},
        ],
        subtotal=250.0,
        tax=25.0,
        total=300.0,
    )
    res = run_invoice_guardrails(bad)
    assert res.math_check_passed is False
    assert len(res.warnings) == 3


# 3. Upload endpoint extracts, validates, saves pending_approval, and triggers Telegram notification
def test_parse_invoice_endpoint_returns_201_and_notifies_telegram(
    client: TestClient,
    fake_db: InMemoryInvoiceDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ai_calls = 0
    tg_calls = 0

    def mock_extract(**_kwargs: Any) -> InvoiceExtraction:
        nonlocal ai_calls
        ai_calls += 1
        return _sample_extraction(total=165.0)

    def mock_send_tg(invoice: dict[str, Any]) -> int:
        nonlocal tg_calls
        tg_calls += 1
        fake_db.set_telegram_message_id(invoice["id"], 9901)
        return 9901

    monkeypatch.setattr(main, "extract_invoice_from_bytes", mock_extract)
    monkeypatch.setattr(telegram_bot, "send_approval_request", mock_send_tg)

    resp = client.post(
        "/invoices/parse",
        files={"file": ("sample.pdf", b"%PDF-1.4 fake-content-001", "application/pdf")},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "pending_approval"
    assert body["math_check_passed"] is True
    assert body["telegram_notified"] is True
    assert ai_calls == 1
    assert tg_calls == 1
    assert "X-Correlation-ID" in resp.headers


# 4. Uploading identical file twice returns 200 duplicate without re-calling Gemini API
def test_parse_invoice_duplicate_sha256_skips_ai_call(
    client: TestClient,
    fake_db: InMemoryInvoiceDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ai_calls = 0

    def mock_extract(**_kwargs: Any) -> InvoiceExtraction:
        nonlocal ai_calls
        ai_calls += 1
        return _sample_extraction(total=165.0)

    monkeypatch.setattr(main, "extract_invoice_from_bytes", mock_extract)
    monkeypatch.setattr(telegram_bot, "send_approval_request", lambda _inv: None)

    raw_pdf = b"%PDF-1.4 identical-invoice-bytes"
    first = client.post("/invoices/parse", files={"file": ("inv.pdf", raw_pdf, "application/pdf")})
    second = client.post("/invoices/parse", files={"file": ("inv_copy.pdf", raw_pdf, "application/pdf")})

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert second.json()["invoice_id"] == first.json()["invoice_id"]
    assert ai_calls == 1
    assert len(fake_db.invoices) == 1


# 5. Unsupported file types and empty uploads are rejected cleanly
def test_parse_invoice_rejects_unsupported_mime_and_empty_file(client: TestClient) -> None:
    r_bad_mime = client.post(
        "/invoices/parse",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert r_bad_mime.status_code == 415

    r_empty = client.post(
        "/invoices/parse",
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert r_empty.status_code == 400


# 6. Decision API endpoint enforces idempotent transitions (no double-approval)
def test_decision_endpoint_is_idempotent(
    client: TestClient,
    fake_db: InMemoryInvoiceDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main, "extract_invoice_from_bytes", lambda **_kw: _sample_extraction())
    monkeypatch.setattr(telegram_bot, "send_approval_request", lambda _inv: None)

    created = client.post("/invoices/parse", files={"file": ("a.pdf", b"%PDF-decision", "application/pdf")})
    inv_id = created.json()["invoice_id"]

    r1 = client.post(f"/invoices/{inv_id}/decision", json={"decision": "approved", "reviewed_by": "owner"})
    assert r1.status_code == 200
    assert r1.json()["status"] == "approved"

    r2 = client.post(f"/invoices/{inv_id}/decision", json={"decision": "rejected", "reviewed_by": "owner"})
    assert r2.status_code == 409


# 7. Telegram inline Approve button updates DB and locks buttons idempotently
def test_telegram_callback_approve_updates_db_and_locks_buttons(
    fake_db: InMemoryInvoiceDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "12345:fake-bot-token")
    extraction = _sample_extraction(total=165.0)
    guardrail = run_invoice_guardrails(extraction)
    inv_id, _ = fake_db.save_pending_invoice(
        file_sha256="abc123",
        filename="tg.pdf",
        mime_type="application/pdf",
        extraction=extraction,
        guardrail=guardrail,
    )

    recorded_methods: list[str] = []

    def mock_tg_api(request: httpx.Request) -> httpx.Response:
        recorded_methods.append(request.url.path.split("/")[-1])
        return httpx.Response(200, json={"ok": True, "result": True})

    callback = {
        "id": "cb-001",
        "data": f"approve:{inv_id}",
        "from": {"id": 42, "username": "jo_owner"},
        "message": {"message_id": 777, "chat": {"id": 999}},
    }

    with httpx.Client(transport=httpx.MockTransport(mock_tg_api)) as mock_client:
        first_res = telegram_bot.handle_callback_query(callback, client=mock_client)
        second_res = telegram_bot.handle_callback_query(callback, client=mock_client)

    assert first_res["status"] == "approved"
    assert first_res["reviewed_by"] == "@jo_owner"
    assert second_res["status"] == "already_decided"
    assert fake_db.invoices[inv_id]["status"] == "approved"
    assert "answerCallbackQuery" in recorded_methods
    assert "editMessageText" in recorded_methods


# 8. Structured JSON logger redacts sensitive keys
def test_json_logger_redacts_sensitive_keys() -> None:
    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="invoice_parser.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Checking redaction",
        args=(),
        exc_info=None,
    )
    record.extra_fields = {
        "correlation_id": "corr-99",
        "gemini_api_key": "AIzaSecret123",
        "telegram_bot_token": "99999:AAABBB",
        "invoice_id": 7,
    }
    raw_log = formatter.format(record)
    parsed = json.loads(raw_log)
    assert parsed["correlation_id"] == "corr-99"
    assert parsed["invoice_id"] == 7
    assert parsed["gemini_api_key"] == "[REDACTED]"
    assert parsed["telegram_bot_token"] == "[REDACTED]"
    assert "AIzaSecret123" not in raw_log
    assert "99999:AAABBB" not in raw_log


# 9. Health endpoint returns 200
def test_health_endpoint_returns_200(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "connected"}
