import logging
import uuid
from typing import Literal
from fastapi import FastAPI, File, Header, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from app import db, telegram_bot
from app.extractor import SUPPORTED_MIME_TYPES, extract_invoice_from_bytes
from app.guardrails import run_invoice_guardrails
from app.logging_config import get_logger, log_event

logger = get_logger("invoice_parser.api")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB

app = FastAPI(title="Automated Supplier Invoice Parser API", version="1.0.0")


class DecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reviewed_by: str = Field(..., min_length=1, max_length=120)


@app.get("/health")
def health_check():
    try:
        db_ok = db.check_db_connection()
    except Exception as exc:
        log_event(logger, logging.ERROR, "Health check failed", error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        )

    if not db_ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection failed",
        )

    return {"status": "ok", "database": "connected"}


@app.post("/invoices/parse")
async def parse_invoice(
    file: UploadFile = File(...),
    x_correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
):
    correlation_id = (x_correlation_id or str(uuid.uuid4())).strip()
    headers = {"X-Correlation-ID": correlation_id}

    content_type = (file.content_type or "").strip().lower()
    if content_type not in SUPPORTED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported file type '{content_type}'. Allowed: {sorted(SUPPORTED_MIME_TYPES)}",
        )

    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty",
        )
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
        )

    file_sha256 = db.compute_file_sha256(file_bytes)
    filename = (file.filename or "invoice").strip()

    # Check duplicate hash BEFORE invoking Gemini API to avoid redundant AI calls
    existing = db.find_invoice_by_sha256(file_sha256)
    if existing:
        log_event(
            logger,
            logging.INFO,
            "Duplicate invoice upload skipped",
            correlation_id=correlation_id,
            invoice_id=existing["id"],
            file_sha256=file_sha256,
            filename=filename,
        )
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            headers=headers,
            content={
                "status": "duplicate",
                "invoice_id": existing["id"],
                "file_sha256": file_sha256,
                "invoice": existing,
                "correlation_id": correlation_id,
            },
        )

    # Extract structured JSON via Gemini Vision/PDF
    try:
        extraction = extract_invoice_from_bytes(
            file_bytes=file_bytes,
            mime_type=content_type,
            correlation_id=correlation_id,
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "Gemini extraction failed during upload",
            correlation_id=correlation_id,
            filename=filename,
            error=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"AI extraction failed: {exc}",
        )

    # Run deterministic math & format guardrails
    guardrail = run_invoice_guardrails(extraction)

    # Persist as pending_approval
    invoice_id, is_duplicate = db.save_pending_invoice(
        file_sha256=file_sha256,
        filename=filename,
        mime_type=content_type,
        extraction=extraction,
        guardrail=guardrail,
    )

    saved = db.get_invoice_by_id(invoice_id)
    if is_duplicate:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            headers=headers,
            content={
                "status": "duplicate",
                "invoice_id": invoice_id,
                "file_sha256": file_sha256,
                "invoice": saved,
                "correlation_id": correlation_id,
            },
        )

    telegram_message_id: int | None = None
    if saved:
        try:
            telegram_message_id = telegram_bot.send_approval_request(saved)
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "Failed to send Telegram approval notification",
                correlation_id=correlation_id,
                invoice_id=invoice_id,
                error=str(exc),
            )

    log_event(
        logger,
        logging.INFO,
        "Invoice parsed and queued for human approval",
        correlation_id=correlation_id,
        invoice_id=invoice_id,
        vendor_name=extraction.vendor_name,
        invoice_number=extraction.invoice_number,
        total=extraction.total,
        math_check_passed=guardrail.math_check_passed,
        warnings_count=len(guardrail.warnings),
        telegram_notified=telegram_message_id is not None,
    )
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        headers=headers,
        content={
            "status": "pending_approval",
            "invoice_id": invoice_id,
            "math_check_passed": guardrail.math_check_passed,
            "warnings": guardrail.warnings,
            "telegram_notified": telegram_message_id is not None,
            "invoice": saved,
            "correlation_id": correlation_id,
        },
    )


@app.get("/invoices")
def get_invoices(
    status_filter: Literal["pending_approval", "approved", "rejected"] | None = Query(
        default=None, alias="status"
    ),
    limit: int = Query(default=50, ge=1, le=200),
):
    rows = db.list_invoices(status=status_filter, limit=limit)
    return {"count": len(rows), "invoices": rows}


@app.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int):
    row = db.get_invoice_by_id(invoice_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")
    return row


@app.post("/invoices/{invoice_id}/decision")
def decide_invoice(invoice_id: int, body: DecisionRequest):
    existing = db.get_invoice_by_id(invoice_id)
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invoice not found")

    if existing["status"] != "pending_approval":
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": f"Invoice #{invoice_id} already decided with status '{existing['status']}'",
                "invoice": existing,
            },
        )

    updated = db.update_invoice_decision(
        invoice_id=invoice_id,
        decision=body.decision,
        reviewed_by=body.reviewed_by,
    )
    if not updated:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Invoice #{invoice_id} was already reviewed concurrently",
        )

    log_event(
        logger,
        logging.INFO,
        "Invoice human review recorded",
        invoice_id=invoice_id,
        decision=body.decision,
        reviewed_by=body.reviewed_by,
    )
    return {"status": updated["status"], "invoice": updated}
