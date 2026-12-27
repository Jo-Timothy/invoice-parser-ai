import logging
import os
import time
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from app.logging_config import get_logger, log_event
from app.schemas import InvoiceExtraction

load_dotenv()

logger = get_logger("invoice_parser.extractor")

SUPPORTED_MIME_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
}

EXTRACTION_PROMPT = """You are a high-precision supplier invoice data extractor.
Extract all fields from this invoice document (PDF or image) into the required JSON schema.

Strict rules:
1. Extract exact numeric values PRINTED on the invoice. Do NOT fix or recalculate arithmetic mistakes on the invoice, because downstream math guardrails validate the printed numbers.
2. Normalize invoice_date to YYYY-MM-DD format whenever possible.
3. Normalize currency to a 3-letter ISO code (e.g. USD, IDR, EUR, SGD). If Rp or IDR appears, use "IDR". If $ appears without another country qualifier, use "USD".
4. Parse numbers as pure floats without currency symbols or thousands separators (e.g. "Rp 1.500.000" -> 1500000.0, "$1,250.50" -> 1250.5).
5. Include every line item with description, quantity, unit_price, and line_total.
6. If tax is not present on the invoice, set tax to 0.0.
"""


def _is_retryable_error(exc: Exception) -> bool:
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        return code in (429, 500, 502, 503, 504)
    return isinstance(exc, (TimeoutError, ConnectionError))


def extract_invoice_from_bytes(
    file_bytes: bytes,
    mime_type: str,
    *,
    model: str | None = None,
    max_retries: int = 3,
    base_backoff: float = 2.0,
    correlation_id: str | None = None,
) -> InvoiceExtraction:
    """Extract structured InvoiceExtraction JSON from a PDF or image using Gemini Vision."""
    normalized_mime = mime_type.strip().lower()
    if normalized_mime not in SUPPORTED_MIME_TYPES:
        raise ValueError(
            f"Unsupported MIME type '{mime_type}'. Allowed: {sorted(SUPPORTED_MIME_TYPES)}"
        )

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not configured in .env or environment")

    target_model = model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    client = genai.Client(api_key=api_key)

    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        started = time.perf_counter()
        try:
            response = client.models.generate_content(
                model=target_model,
                contents=[
                    types.Part.from_bytes(data=file_bytes, mime_type=normalized_mime),
                    EXTRACTION_PROMPT,
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=InvoiceExtraction,
                    temperature=0.0,
                ),
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, InvoiceExtraction):
                result = parsed
            elif response.text:
                result = InvoiceExtraction.model_validate_json(response.text)
            else:
                raise RuntimeError("Gemini returned an empty response body")

            log_event(
                logger,
                logging.INFO,
                "Invoice extracted successfully",
                correlation_id=correlation_id,
                model=target_model,
                mime_type=normalized_mime,
                attempt=attempt,
                elapsed_ms=elapsed_ms,
                vendor_name=result.vendor_name,
                invoice_number=result.invoice_number,
                total=result.total,
                currency=result.currency,
            )
            return result
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries and _is_retryable_error(exc):
                delay = base_backoff * (2 ** (attempt - 1))
                log_event(
                    logger,
                    logging.WARNING,
                    "Transient Gemini error; retrying extraction",
                    correlation_id=correlation_id,
                    model=target_model,
                    attempt=attempt,
                    retry_in_seconds=delay,
                    error=str(exc),
                )
                time.sleep(delay)
                continue
            log_event(
                logger,
                logging.ERROR,
                "Invoice extraction failed",
                correlation_id=correlation_id,
                model=target_model,
                attempt=attempt,
                error=str(exc),
            )
            raise

    assert last_exc is not None
    raise last_exc
