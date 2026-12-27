import logging
import os
import signal
import time
from typing import Any
from dotenv import load_dotenv
import httpx
from app import db
from app.extractor import SUPPORTED_MIME_TYPES, extract_invoice_from_bytes
from app.guardrails import run_invoice_guardrails
from app.logging_config import get_logger, log_event

load_dotenv()

logger = get_logger("invoice_parser.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org"


def _get_bot_token() -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token == "diisi_pada_hari_6":
        return ""
    return token


def _get_default_chat_id() -> str:
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not chat_id or chat_id == "diisi_pada_hari_6":
        return ""
    return chat_id


def _api_url(token: str, method: str) -> str:
    return f"{TELEGRAM_API_BASE}/bot{token}/{method}"


def format_invoice_card(invoice: dict[str, Any], *, footer: str | None = None) -> str:
    currency = invoice.get("currency", "USD")
    math_ok = bool(invoice.get("math_check_passed", False))
    warnings = invoice.get("validation_warnings") or []
    items = invoice.get("line_items") or []

    math_line = "✅ Math Check: PASSED" if math_ok else "⚠️ Math Check: MISMATCH (Needs Review)"
    lines = [
        f"🧾 Invoice #{invoice['id']} — Pending Approval",
        f"Vendor: {invoice.get('vendor_name', '-')}",
        f"Invoice No: {invoice.get('invoice_number', '-')}",
        f"Date: {invoice.get('invoice_date', '-')}",
        "",
    ]

    if items:
        lines.append("Items:")
        for item in items[:6]:
            lines.append(
                f"• {item['description']} ({item['quantity']} x {item['unit_price']:,.2f} = {item['line_total']:,.2f})"
            )
        if len(items) > 6:
            lines.append(f"• ... +{len(items) - 6} more item(s)")
        lines.append("")

    lines.extend(
        [
            f"Subtotal: {currency} {float(invoice.get('subtotal', 0)):,.2f}",
            f"Tax: {currency} {float(invoice.get('tax', 0)):,.2f}",
            f"Total: {currency} {float(invoice.get('total', 0)):,.2f}",
            "",
            math_line,
        ]
    )

    if warnings:
        lines.append("Warnings:")
        for w in warnings[:5]:
            lines.append(f"- {w}")

    if footer:
        lines.extend(["", footer])

    return "\n".join(lines)


def send_approval_request(
    invoice: dict[str, Any],
    *,
    chat_id: str | None = None,
    client: httpx.Client | None = None,
) -> int | None:
    """Send an invoice summary card with inline Approve/Reject buttons to Telegram."""
    token = _get_bot_token()
    target_chat = (chat_id or _get_default_chat_id()).strip()
    if not token or not target_chat:
        log_event(
            logger,
            logging.WARNING,
            "Telegram notification skipped (missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID)",
            invoice_id=invoice.get("id"),
        )
        return None

    invoice_id = int(invoice["id"])
    payload = {
        "chat_id": target_chat,
        "text": format_invoice_card(invoice),
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "✅ Approve", "callback_data": f"approve:{invoice_id}"},
                    {"text": "❌ Reject", "callback_data": f"reject:{invoice_id}"},
                ]
            ]
        },
    }

    owns_client = client is None
    http_client = client or httpx.Client(timeout=15.0)
    try:
        resp = http_client.post(_api_url(token, "sendMessage"), json=payload)
        resp.raise_for_status()
        body = resp.json()
        message_id = int(body["result"]["message_id"])
        db.set_telegram_message_id(invoice_id, message_id)
        log_event(
            logger,
            logging.INFO,
            "Telegram approval card sent",
            invoice_id=invoice_id,
            telegram_message_id=message_id,
        )
        return message_id
    finally:
        if owns_client:
            http_client.close()


def handle_callback_query(
    callback: dict[str, Any],
    *,
    client: httpx.Client,
) -> dict[str, Any]:
    """Process an inline Approve/Reject button click idempotently."""
    token = _get_bot_token()
    callback_id = callback.get("id", "")
    data = (callback.get("data") or "").strip()
    sender = callback.get("from") or {}
    reviewer = (
        f"@{sender['username']}"
        if sender.get("username")
        else sender.get("first_name") or f"tg:{sender.get('id', 'unknown')}"
    )
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")

    if ":" not in data:
        return {"handled": False, "reason": "invalid_callback_data"}

    action, raw_id = data.split(":", 1)
    if action not in ("approve", "reject") or not raw_id.isdigit():
        return {"handled": False, "reason": "unsupported_action"}

    invoice_id = int(raw_id)
    decision = "approved" if action == "approve" else "rejected"

    existing = db.get_invoice_by_id(invoice_id)
    if not existing:
        if token and callback_id:
            client.post(
                _api_url(token, "answerCallbackQuery"),
                json={"callback_query_id": callback_id, "text": f"Invoice #{invoice_id} not found."},
            )
        return {"handled": True, "status": "not_found", "invoice_id": invoice_id}

    updated = db.update_invoice_decision(invoice_id, decision, reviewer)
    if updated is None:
        # Already decided earlier — keep idempotent and remove stale buttons
        status_now = existing["status"].upper()
        notice = f"Already {status_now} by {existing.get('reviewed_by') or 'reviewer'}"
        if token and callback_id:
            client.post(
                _api_url(token, "answerCallbackQuery"),
                json={"callback_query_id": callback_id, "text": notice},
            )
        if token and chat_id and message_id:
            client.post(
                _api_url(token, "editMessageText"),
                json={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": format_invoice_card(existing, footer=f"ℹ️ {notice}"),
                    "reply_markup": {"inline_keyboard": []},
                },
            )
        return {"handled": True, "status": "already_decided", "invoice_id": invoice_id}

    badge = "✅ APPROVED" if decision == "approved" else "❌ REJECTED"
    footer = f"{badge} by {reviewer}"
    refreshed = db.get_invoice_by_id(invoice_id) or updated

    if token and callback_id:
        client.post(
            _api_url(token, "answerCallbackQuery"),
            json={"callback_query_id": callback_id, "text": f"Invoice #{invoice_id} {decision}!"},
        )
    if token and chat_id and message_id:
        client.post(
            _api_url(token, "editMessageText"),
            json={
                "chat_id": chat_id,
                "message_id": message_id,
                "text": format_invoice_card(refreshed, footer=footer),
                "reply_markup": {"inline_keyboard": []},
            },
        )

    log_event(
        logger,
        logging.INFO,
        "Telegram approval decision recorded",
        invoice_id=invoice_id,
        decision=decision,
        reviewed_by=reviewer,
    )
    return {"handled": True, "status": decision, "invoice_id": invoice_id, "reviewed_by": reviewer}


def handle_incoming_message(message: dict[str, Any], *, client: httpx.Client) -> None:
    """Allow users to send a PDF or invoice photo directly to the Telegram bot."""
    token = _get_bot_token()
    chat_id = str((message.get("chat") or {}).get("id", ""))
    if not token or not chat_id:
        return

    text = (message.get("text") or "").strip()
    if text.startswith("/start") or text.startswith("/id"):
        client.post(
            _api_url(token, "sendMessage"),
            json={
                "chat_id": chat_id,
                "text": (
                    f"👋 Invoice Parser Bot aktif!\n"
                    f"Chat ID kamu: {chat_id}\n\n"
                    f"Kirim langsung foto nota atau file PDF faktur ke chat ini untuk diekstrak otomatis."
                ),
            },
        )
        return

    file_id: str | None = None
    filename = "telegram_invoice"
    mime_type = ""

    if message.get("document"):
        doc = message["document"]
        file_id = doc.get("file_id")
        filename = doc.get("file_name") or "invoice.pdf"
        mime_type = (doc.get("mime_type") or "").lower()
    elif message.get("photo"):
        # Pick highest-resolution photo variant
        photo = message["photo"][-1]
        file_id = photo.get("file_id")
        filename = f"photo_{photo.get('file_unique_id', 'invoice')}.jpg"
        mime_type = "image/jpeg"

    if not file_id:
        return

    if mime_type not in SUPPORTED_MIME_TYPES:
        client.post(
            _api_url(token, "sendMessage"),
            json={
                "chat_id": chat_id,
                "text": f"⚠️ Format file '{mime_type}' belum didukung. Kirim PDF, PNG, JPG, atau WEBP.",
            },
        )
        return

    client.post(
        _api_url(token, "sendMessage"),
        json={"chat_id": chat_id, "text": f"⏳ Membaca faktur '{filename}' dengan Gemini Vision..."},
    )

    try:
        file_info = client.get(_api_url(token, "getFile"), params={"file_id": file_id})
        file_info.raise_for_status()
        file_path = file_info.json()["result"]["file_path"]

        download = client.get(f"{TELEGRAM_API_BASE}/file/bot{token}/{file_path}")
        download.raise_for_status()
        file_bytes = download.content

        file_sha256 = db.compute_file_sha256(file_bytes)
        existing = db.find_invoice_by_sha256(file_sha256)
        if existing:
            client.post(
                _api_url(token, "sendMessage"),
                json={
                    "chat_id": chat_id,
                    "text": (
                        f"ℹ️ Faktur ini sudah pernah diproses sebelumnya "
                        f"(Invoice #{existing['id']}, status: {existing['status']})."
                    ),
                },
            )
            return

        extraction = extract_invoice_from_bytes(file_bytes=file_bytes, mime_type=mime_type)
        guardrail = run_invoice_guardrails(extraction)
        invoice_id, _ = db.save_pending_invoice(
            file_sha256=file_sha256,
            filename=filename,
            mime_type=mime_type,
            extraction=extraction,
            guardrail=guardrail,
        )
        saved = db.get_invoice_by_id(invoice_id)
        if saved:
            send_approval_request(saved, chat_id=chat_id, client=client)
    except Exception as exc:
        log_event(logger, logging.ERROR, "Failed to process Telegram invoice upload", error=str(exc))
        client.post(
            _api_url(token, "sendMessage"),
            json={"chat_id": chat_id, "text": f"❌ Gagal memproses faktur: {exc}"},
        )


def run_bot() -> None:
    token = _get_bot_token()
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is not configured in .env")

    running = True

    def _stop_handler(_signum: int, _frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop_handler)
    signal.signal(signal.SIGTERM, _stop_handler)

    offset = 0
    log_event(logger, logging.INFO, "Telegram approval bot started (long polling)")

    with httpx.Client(timeout=30.0) as client:
        while running:
            try:
                resp = client.get(
                    _api_url(token, "getUpdates"),
                    params={"offset": offset, "timeout": 20},
                )
                resp.raise_for_status()
                updates = resp.json().get("result", [])
                for update in updates:
                    offset = max(offset, int(update["update_id"]) + 1)
                    if "callback_query" in update:
                        handle_callback_query(update["callback_query"], client=client)
                    elif "message" in update:
                        handle_incoming_message(update["message"], client=client)
            except Exception as exc:
                log_event(logger, logging.ERROR, "Telegram polling error", error=str(exc))
                time.sleep(2.0)

    log_event(logger, logging.INFO, "Telegram approval bot stopped cleanly")


if __name__ == "__main__":
    run_bot()
