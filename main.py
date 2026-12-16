from fastapi import (
    FastAPI,
    File,
    UploadFile,
    HTTPException,
    Depends,
    Header,
    Request,
)
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from database import engine, get_db
import models
import os
import base64
import hashlib
import requests
import json
import uuid
import re
import hmac
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
import threading
from dotenv import load_dotenv
from contextlib import asynccontextmanager, contextmanager

# Memuat variabel environment
load_dotenv()

logger = logging.getLogger("rapikas.ai_engine")


def _safe_log_value(value) -> str:
    """Neutralize CR/LF (log-injection) in client-controlled strings."""
    return str(value).replace("\r", "_").replace("\n", "_")


# Shared secret protecting the engine API. When empty the API fails
# closed (503) unless AI_ENGINE_ALLOW_INSECURE opts into the old open
# trusted-network / local-dev mode.
AI_ENGINE_TOKEN = os.getenv("AI_ENGINE_TOKEN", "")
AI_ENGINE_TOKEN_HEADER = "X-AI-Engine-Token"
# Fail-closed by default: with no token configured the protected
# endpoints return 503 unless the operator explicitly opts into the
# old open (trusted-network / local-dev) mode.
AI_ENGINE_ALLOW_INSECURE = os.getenv("AI_ENGINE_ALLOW_INSECURE", "0") == "1"

# Fixed-window, per-client rate limits (in-process, per worker).
OCR_RATE_LIMIT_PER_MINUTE = int(os.getenv("OCR_RATE_LIMIT_PER_MINUTE", "60"))
LOOKUP_RATE_LIMIT_PER_MINUTE = int(os.getenv("LOOKUP_RATE_LIMIT_PER_MINUTE", "60"))
# Only trust X-Forwarded-For when the engine sits behind a reverse proxy
# you control; otherwise the header is client-controlled and spoofable.
AI_ENGINE_TRUST_PROXY = os.getenv("AI_ENGINE_TRUST_PROXY", "0") == "1"
_RATE_WINDOW_SECONDS = 60.0
# Hard cap on tracked buckets so a spoofed-header flood cannot grow the
# dict without bound; oldest windows are evicted first.
_RATE_STATE_MAX_ENTRIES = 4096
_rate_state: dict[str, tuple[float, int]] = {}
_rate_lock = threading.Lock()

# Upper bound on concurrent upstream OCR calls. Requests beyond the
# limit are rejected fast (503) instead of queueing and holding
# connections until the 30s upstream timeout.
OCR_MAX_CONCURRENCY = int(os.getenv("OCR_MAX_CONCURRENCY", "4"))
_ocr_semaphore = threading.BoundedSemaphore(max(1, OCR_MAX_CONCURRENCY))


def reset_ocr_rate_limiter() -> None:
    """Clear the rate-limit state (used by tests)."""
    with _rate_lock:
        _rate_state.clear()


@contextmanager
def _ocr_slot():
    """Non-blocking concurrency slot around the upstream OCR call."""
    if not _ocr_semaphore.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="OCR busy")
    try:
        yield
    finally:
        _ocr_semaphore.release()


def _client_key(request: Request) -> str:
    """Rate-limit bucket for a request.

    Behind a trusted proxy the leftmost X-Forwarded-For entry is the
    original client. Otherwise XFF is attacker-controlled, so the socket
    peer is the only trustworthy identity.
    """
    if AI_ENGINE_TRUST_PROXY:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    return request.client.host if request.client else "unknown"


def _evict_rate_state(now: float) -> None:
    """Drop expired buckets and cap the dict size (caller holds the lock)."""
    expired = [
        key
        for key, (window_start, _) in _rate_state.items()
        if now - window_start >= _RATE_WINDOW_SECONDS
    ]
    for key in expired:
        del _rate_state[key]

    overflow = len(_rate_state) - _RATE_STATE_MAX_ENTRIES
    if overflow > 0:
        oldest = sorted(_rate_state.items(), key=lambda item: item[1][0])
        for key, _ in oldest[:overflow]:
            del _rate_state[key]


def _check_rate_limit(request: Request, bucket: str, limit: int, detail: str) -> None:
    """Fixed-window limiter: exactly ``limit`` requests per window, then 429.

    A value of 0 (or negative) disables the limit. State is pruned on
    every check (expired windows, then an oldest-first cap).
    """
    if limit <= 0:
        return
    key = f"{bucket}:{_client_key(request)}"
    now = time.monotonic()
    with _rate_lock:
        window_start, count = _rate_state.get(key, (now, 0))
        if now - window_start >= _RATE_WINDOW_SECONDS:
            window_start, count = now, 0
        if count >= limit:
            raise HTTPException(status_code=429, detail=detail)
        _rate_state[key] = (window_start, count + 1)
        _evict_rate_state(now)


def _check_ocr_rate_limit(request: Request) -> None:
    _check_rate_limit(
        request,
        "ocr",
        OCR_RATE_LIMIT_PER_MINUTE,
        "Terlalu banyak permintaan OCR. Mohon coba lagi sebentar lagi.",
    )


def _check_lookup_rate_limit(request: Request) -> None:
    _check_rate_limit(
        request,
        "lookup",
        LOOKUP_RATE_LIMIT_PER_MINUTE,
        "Terlalu banyak permintaan pencarian pengguna. Mohon coba lagi sebentar lagi.",
    )


def require_engine_token(
    x_ai_engine_token: str | None = Header(default=None, alias=AI_ENGINE_TOKEN_HEADER),
) -> None:
    """Enforce the shared-secret header on protected endpoints.

    * Token configured: constant-time comparison (401 on mismatch).
    * Token unset: fail closed with 503 unless AI_ENGINE_ALLOW_INSECURE=1
      was explicitly set for trusted-network / local development.
    """
    if not AI_ENGINE_TOKEN:
        if AI_ENGINE_ALLOW_INSECURE:
            return
        raise HTTPException(
            status_code=503,
            detail="engine token not configured",
        )
    if not hmac.compare_digest(x_ai_engine_token or "", AI_ENGINE_TOKEN):
        raise HTTPException(
            status_code=401,
            detail="Token AI Engine tidak valid atau tidak disertakan.",
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not AI_ENGINE_TOKEN:
        if AI_ENGINE_ALLOW_INSECURE:
            logger.error(
                "AI_ENGINE_TOKEN is not set and AI_ENGINE_ALLOW_INSECURE=1: "
                "the AI engine API is UNAUTHENTICATED. Use only on a trusted "
                "network or loopback interface."
            )
        else:
            logger.error(
                "AI_ENGINE_TOKEN is not set: protected endpoints will return "
                "503 until it is configured (or AI_ENGINE_ALLOW_INSECURE=1 "
                "for local development)."
            )
    yield


# Interactive docs are disabled when the engine is token-protected so the
# API surface is not advertised on a deployment; local dev keeps them.
_DOCS_ENABLED = not AI_ENGINE_TOKEN
app = FastAPI(
    title="RapiKas AI Engine",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY")
if not NVIDIA_API_KEY:
    raise RuntimeError("NVIDIA_API_KEY belum dikonfigurasi di environment atau .env")

# Endpoint standar NVIDIA NIM untuk model vision/multimodal
NVIDIA_API_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

# Receipt images above this size are rejected before base64 encoding
# and the upstream OCR call (bounded read also caps memory use).
MAX_RECEIPT_IMAGE_BYTES = 10 * 1024 * 1024


def _sniff_image_mime(data: bytes) -> str | None:
    """Derive the real image MIME type from magic bytes.

    The Content-Type header is client-controlled, so a text file
    labelled image/jpeg would otherwise be forwarded to the vision
    model as a malformed image data-URL. The derived type (not the
    declared one) is what goes into the data-URL.
    """
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _has_known_image_signature(data: bytes) -> bool:
    """Backward-compatible boolean wrapper around ``_sniff_image_mime``."""
    return _sniff_image_mime(data) is not None


def normalize_ocr_payload(extracted_text: str) -> dict:
    cleaned_text = re.sub(r"```(?:json)?\n?|```", "", extracted_text).strip()
    try:
        parsed = json.loads(cleaned_text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    return {
        "raw_text": extracted_text,
        "items": [],
        "total_amount": None,
        "currency": "IDR",
    }


def normalize_numeric_token(token: str) -> float | None:
    if token is None:
        return None

    normalized = str(token).strip()
    if not normalized:
        return None

    normalized = re.sub(r"[^0-9,\.\-]", "", normalized)
    if not re.search(r"\d", normalized):
        return None

    normalized = normalized.replace(" ", "")
    comma_count = normalized.count(",")
    dot_count = normalized.count(".")

    if comma_count > 0 and dot_count > 0:
        if normalized.rfind(",") > normalized.rfind("."):
            normalized = normalized.replace(".", "")
            normalized = normalized.replace(",", ".")
        else:
            normalized = normalized.replace(",", "")
    elif comma_count > 0:
        parts = normalized.split(",")
        if comma_count > 1 or len(parts[-1]) == 3:
            normalized = normalized.replace(",", "")
        else:
            normalized = normalized.replace(",", ".")
    elif dot_count > 1:
        normalized = normalized.replace(".", "")
    elif dot_count == 1:
        parts = normalized.split(".")
        if len(parts[-1]) == 3:
            normalized = normalized.replace(".", "")

    try:
        return float(normalized)
    except ValueError:
        return None


def normalize_integer_token(token: str) -> int | None:
    value = normalize_numeric_token(token)
    if value is None:
        return None

    if not value.is_integer():
        return None

    return int(value)


# Digits with internal thousand/decimal separators of any group length
# (e.g. "15000", "15.000", "1.234.567", "1.234,56"). The old subpattern
# `\d+(?:[.,]\d{1,2})?` could not match thousand-grouped prices at all,
# so grouped prices fell through to the loose token fallback and were
# misparsed (e.g. "Kopi 2x15.000" -> quantity 1 @ 215000). Grouping vs
# decimal semantics are decided by normalize_numeric_token.
_PRICE_TOKEN = r"\d+(?:[.,]\d+)*"


def fallback_parse_items(payload: dict) -> list[dict]:
    items = payload.get("items")
    if isinstance(items, list) and items:
        return items

    raw_text = str(payload.get("raw_text") or "")
    if not raw_text:
        return []

    fallback_items = []
    skip_prefixes = (
        "total",
        "bayar",
        "kasir",
        "tanggal",
        "transaksi",
        "terima kasih",
        "thank you",
        "subtotal",
        "diskon",
        "ppn",
        "kembalian",
        "cash",
        "alfamart",
        "indomaret",
        "receipt",
        "member",
        "promo",
        "alamat",
        "store",
        "no.",
        "nomor",
    )

    for line in raw_text.splitlines():
        cleaned = re.sub(r"\s+", " ", line.strip())
        if not cleaned:
            continue

        cleaned = re.sub(r"^\d+\.\s*", "", cleaned)
        lower_line = cleaned.lower()
        if lower_line.startswith(skip_prefixes):
            continue

        if not any(char.isdigit() for char in cleaned):
            continue

        patterns = [
            rf"^(?P<name>.+?)\s+(?P<qty>\d+)\s*(?:x|X|@|\*)\s*(?P<price>{_PRICE_TOKEN})$",
            rf"^(?P<name>.+?)\s+(?P<qty>\d+)\s+(?P<price>{_PRICE_TOKEN})$",
            rf"^(?P<name>.+?)\s+(?P<price>{_PRICE_TOKEN})\s*(?:x|X|@|\*)\s*(?P<qty>\d+)$",
            rf"^(?P<name>.+?)\s+(?P<price>{_PRICE_TOKEN})$",
        ]

        match = None
        for pattern in patterns:
            match = re.match(pattern, cleaned, flags=re.IGNORECASE)
            if match:
                break

        if match:
            name = match.group("name").strip(" -:|")
            qty = match.groupdict().get("qty")
            price = match.groupdict().get("price")
            quantity = normalize_integer_token(qty) if qty else 1
            normalized_price = normalize_numeric_token(price or "0")

            if not quantity or quantity < 1:
                continue

            if name and normalized_price is not None and normalized_price >= 0:
                fallback_items.append(
                    {
                        "item": name,
                        "quantity": quantity,
                        "price": normalized_price,
                    }
                )
                continue

        parts = [part for part in re.split(r"\s+", cleaned) if part]
        numeric_tokens = []
        numeric_indexes = []
        for index, part in enumerate(parts):
            number = normalize_numeric_token(part)
            if number is not None:
                numeric_tokens.append(number)
                numeric_indexes.append(index)

        if len(parts) >= 2 and len(numeric_tokens) >= 2:
            first_num = numeric_tokens[0]
            second_num = numeric_tokens[-1]
            name_tokens = [
                part for index, part in enumerate(parts) if index not in numeric_indexes
            ]
            name = " ".join(name_tokens).strip(" -:|")

            if first_num <= 10 and second_num > 10:
                quantity = int(first_num) if first_num >= 1 else 1
                price = second_num
            elif second_num <= 10 and first_num > 10:
                quantity = int(second_num) if second_num >= 1 else 1
                price = first_num
            else:
                quantity = 1
                price = second_num

            if name and price >= 0 and quantity >= 1:
                fallback_items.append(
                    {
                        "item": name,
                        "quantity": quantity,
                        "price": price,
                    }
                )

        elif len(parts) >= 2 and len(numeric_tokens) == 1:
            price = numeric_tokens[0]
            name_tokens = [
                part for index, part in enumerate(parts) if index not in numeric_indexes
            ]
            name = " ".join(name_tokens).strip(" -:|")
            if name and price >= 0:
                fallback_items.append(
                    {
                        "item": name,
                        "quantity": 1,
                        "price": price,
                    }
                )

    deduped_items = []
    seen = set()
    for item in fallback_items:
        key = (item["item"].lower(), item["quantity"], item["price"])
        if key not in seen:
            seen.add(key)
            deduped_items.append(item)

    return deduped_items


# Top-level OCR fields the gateway and /transactions consumer actually read
# (receiptPayload.js + normalize_items_from_receipt_data). The vision model's
# JSON is untrusted input: spreading it wholesale let arbitrary keys (e.g.
# "admin": true or a huge nested blob) ride along in the API response, so the
# output is rebuilt from this explicit allowlist instead.
_OCR_TEXT_FIELDS = (
    "merchant_name",
    "category",
    "transaction_date",
    "payment_method",
    "notes",
    "raw_text",
)


def _build_ocr_output(
    payload: dict, normalized_items: list[dict], total_amount: float
) -> dict:
    """Construct the OCR response from an explicit field allowlist."""
    currency = payload.get("currency")
    if not isinstance(currency, str) or not currency.strip():
        currency = "IDR"

    output = {
        "items": normalized_items,
        "total_amount": total_amount,
        "currency": currency,
    }
    for key in _OCR_TEXT_FIELDS:
        value = payload.get(key)
        # Only pass through plain non-empty strings; a nested object or a
        # boolean under an allowed key is dropped rather than echoed back.
        if isinstance(value, str) and value.strip():
            output[key] = value.strip()
    return output


def validate_ocr_output(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=400, detail="OCR output harus berupa objek JSON."
        )

    items = payload.get("items")
    if not isinstance(items, list) or len(items) == 0:
        items = fallback_parse_items(payload)

    if not isinstance(items, list) or len(items) == 0:
        raise HTTPException(
            status_code=400,
            detail="Struk tidak terbaca jelas atau terpotong. Mohon kirimkan foto ulang yang lebih terang dan fokus.",
        )

    normalized_items = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail=f"Item ke-{index} tidak valid.")

        item_name = str(item.get("item") or item.get("name") or "").strip()
        quantity_value = (
            item.get("quantity")
            if item.get("quantity") is not None
            else item.get("qty")
        )
        price_value = (
            item.get("price") if item.get("price") is not None else item.get("amount")
        )

        if not item_name:
            item_name = f"item_{index}"
        if quantity_value is None:
            quantity_int = 1
        else:
            quantity_int = normalize_integer_token(quantity_value)
            if quantity_int is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Format quantity item '{item_name}' tidak valid.",
                )
        if price_value is None:
            price_float = 0.0
        else:
            price_float = normalize_numeric_token(price_value)
            if price_float is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Format price item '{item_name}' tidak valid.",
                )

        if quantity_int < 1:
            raise HTTPException(
                status_code=400,
                detail=f"Quantity item '{item_name}' harus lebih dari 0.",
            )
        if price_float < 0:
            raise HTTPException(
                status_code=400, detail=f"Price item '{item_name}' tidak boleh negatif."
            )

        normalized_items.append(
            {
                "item": item_name,
                "quantity": quantity_int,
                "price": price_float,
            }
        )

    total_amount = payload.get("total_amount")
    if total_amount is None:
        total_amount = sum(
            item["price"] * item["quantity"] for item in normalized_items
        )
    else:
        total_amount = normalize_numeric_token(total_amount)
        if total_amount is None:
            raise HTTPException(
                status_code=400, detail="total_amount harus berupa angka."
            )

    if total_amount < 0:
        raise HTTPException(status_code=400, detail="total_amount tidak boleh negatif.")

    return _build_ocr_output(payload, normalized_items, total_amount)


MAX_RECEIPT_DATA_BYTES = 65536


class TransactionItem(BaseModel):
    item: str = Field(..., min_length=1, max_length=200)
    quantity: int = Field(..., ge=1)
    price: float = Field(..., ge=0)


class SaveTransactionRequest(BaseModel):
    tenant_id: str
    user_id: str
    source: str = Field(default="whatsapp")
    # EXPENSE (receipt purchase, default) or INCOME (sale via /record-text).
    transaction_type: str = "EXPENSE"
    receipt_filename: str | None = None
    items: list[TransactionItem] | None = None
    total_amount: float | None = Field(default=None, ge=0)
    notes: str | None = Field(default=None, max_length=1000)
    merchant_name: str | None = None
    category: str | None = None
    transaction_date: str | None = None
    payment_method: str | None = None
    currency: str | None = "IDR"
    receipt_data: dict | None = None

    @field_validator("receipt_data")
    @classmethod
    def _receipt_data_within_limit(cls, value: dict | None) -> dict | None:
        """Bound the opaque OCR blob so one request cannot exhaust memory."""
        if value is None:
            return value
        serialized = json.dumps(value, default=str)
        if len(serialized.encode("utf-8")) > MAX_RECEIPT_DATA_BYTES:
            raise ValueError(
                f"receipt_data melebihi batas {MAX_RECEIPT_DATA_BYTES} byte."
            )
        return value


def _idempotency_payload_hash(payload: SaveTransactionRequest) -> str:
    """Stable fingerprint of a request payload for idempotency checks.

    Canonical JSON (sorted keys, no whitespace) makes the hash independent
    of field order; ``default=str`` keeps non-JSON values (e.g. Decimals)
    from raising.
    """
    canonical = json.dumps(
        payload.model_dump(),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _unit_price(line_item: dict, quantity: int) -> float:
    """Unit price for a receipt line item.

    Legacy items carry a per-unit ``price`` (line totals are
    price * quantity), but newer receipts expose ``line_total_net``,
    which is a line TOTAL. Using it as the unit price double-counts
    whenever quantity > 1. Prefer ``unit_price_effective``; otherwise
    derive the unit price from ``line_total_net / quantity``.
    """
    unit = normalize_numeric_token(line_item.get("unit_price_effective"))
    if unit is not None:
        return unit

    total = normalize_numeric_token(line_item.get("line_total_net"))
    if total is None:
        return 0.0

    return total / quantity if quantity > 0 else total


def normalize_items_from_receipt_data(
    receipt_data: dict | None,
) -> list[TransactionItem]:
    if not isinstance(receipt_data, dict):
        return []

    raw_items = receipt_data.get("items") or []
    normalized_items = []

    for item in raw_items:
        if not isinstance(item, dict):
            continue

        item_name = item.get("item") or item.get("name") or "Unknown Item"
        quantity_value = (
            item.get("quantity")
            if item.get("quantity") is not None
            else item.get("qty")
        )
        if quantity_value is None:
            quantity = 1
        else:
            quantity = normalize_integer_token(quantity_value)
            if quantity is None or quantity < 1:
                continue

        price_value = (
            item.get("price") if item.get("price") is not None else item.get("amount")
        )
        if price_value is None and (
            item.get("line_total_net") is not None
            or item.get("unit_price_effective") is not None
        ):
            price_value = _unit_price(item, quantity)

        if price_value is None:
            price = 0.0
        else:
            price = normalize_numeric_token(price_value)
            if price is None or price < 0:
                continue

        normalized_items.append(
            TransactionItem(
                item=str(item_name),
                quantity=quantity,
                price=price,
            )
        )

    return normalized_items


def normalize_phone(number: str) -> str:
    """Canonical Indonesian MSISDN: digits only, country code 62.

    ``0812...`` and the bare national ``812...`` both become ``62812...``.
    Storage is not yet canonicalized (follow-up migration); this is only
    used to widen lookups and detect ambiguity.
    """
    digits = re.sub(r"\D", "", str(number or ""))
    if not digits:
        return ""
    if digits.startswith("0"):
        return "62" + digits[1:]
    if not digits.startswith("62"):
        return "62" + digits
    return digits


@app.get("/")
def read_root():
    return {"message": "RapiKas AI Engine is running securely."}


@app.get("/users/by-whatsapp/{number}")
def get_user_by_whatsapp(
    number: str,
    request: Request,
    db: Session = Depends(get_db),
    _token: None = Depends(require_engine_token),
):
    _check_lookup_rate_limit(request)
    cleaned = re.sub(r"[^\d]", "", number)
    # Try the number as given, then the 62<->0 trunk variants, then the
    # bare national form (stored numbers are often registered without
    # either prefix, e.g. "81234567890"), then the canonical form.
    candidates = [cleaned]
    if cleaned.startswith("62"):
        candidates += ["0" + cleaned[2:], cleaned[2:]]
    elif cleaned.startswith("0"):
        candidates += ["62" + cleaned[1:], cleaned[1:]]
    canonical = normalize_phone(cleaned)
    if canonical:
        candidates.append(canonical)

    # Collect every match across the candidate variants: two rows that
    # represent the same subscriber under different prefixes are
    # ambiguous, and silently picking the first one could resolve to
    # the wrong tenant/user.
    matches: dict = {}
    for candidate in dict.fromkeys(candidates):
        for user in (
            db.query(models.User).filter(models.User.whatsapp_number == candidate).all()
        ):
            matches[user.id] = user

    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="ambiguous phone number")

    user = next(iter(matches.values()), None)
    if not user:
        raise HTTPException(
            status_code=404, detail="User tidak terdaftar dalam sistem."
        )

    return {
        "status": "success",
        "user_id": str(user.id),
        "tenant_id": str(user.tenant_id),
        "role": user.role,
    }


def _transaction_response(transaction: "models.Transaction") -> dict:
    """Response payload for a saved (or replayed) transaction."""
    return {
        "status": "success",
        "message": "Transaction berhasil disimpan.",
        "transaction": {
            "transaction_id": str(transaction.id),
            "tenant_id": str(transaction.tenant_id),
            "recorded_by": str(transaction.recorded_by),
            "amount": float(transaction.amount),
            "created_at": transaction.created_at.isoformat(),
        },
    }


def _normalize_product_name(name: str) -> str:
    return " ".join(str(name).lower().split())


def _apply_inventory(db: Session, tenant_id, items, sign: int = 1) -> None:
    """Add (sign=+1, purchase) or subtract (sign=-1, sale) quantities
    to per-tenant stock.

    Runs inside the caller's transaction: if the transaction commit
    fails (e.g. a losing idempotency race), the stock changes roll
    back with it instead of double-counting.
    """
    for item in items:
        normalized = _normalize_product_name(item.item)
        if not normalized:
            continue
        product = (
            db.query(models.Product)
            .filter(
                models.Product.tenant_id == tenant_id,
                models.Product.normalized_name == normalized,
            )
            .first()
        )
        if product is None:
            product = models.Product(
                tenant_id=tenant_id,
                name=str(item.item).strip(),
                normalized_name=normalized,
                unit=getattr(item, "unit", None) or "pcs",
                stock_qty=0,
            )
            db.add(product)
        product.stock_qty = float(product.stock_qty or 0) + sign * float(item.quantity)


@app.post("/transactions")
def save_transaction(
    payload: SaveTransactionRequest,
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _token: None = Depends(require_engine_token),
):
    try:
        try:
            tenant_id = uuid.UUID(payload.tenant_id)
            user_id = uuid.UUID(payload.user_id)
        except ValueError:
            raise HTTPException(
                status_code=400, detail="tenant_id atau user_id tidak valid."
            )

        txn_type_raw = (payload.transaction_type or "EXPENSE").upper()
        if txn_type_raw not in ("INCOME", "EXPENSE"):
            raise HTTPException(
                status_code=400,
                detail="transaction_type harus INCOME atau EXPENSE.",
            )
        txn_type = models.TransactionTypeEnum(txn_type_raw)

        tenant = db.query(models.Tenant).filter(models.Tenant.id == tenant_id).first()
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant tidak ditemukan.")

        user = db.query(models.User).filter(models.User.id == user_id).first()
        if not user:
            raise HTTPException(status_code=404, detail="User tidak ditemukan.")

        if user.tenant_id != tenant.id:
            raise HTTPException(
                status_code=400,
                detail="User tidak termasuk dalam tenant tersebut.",
            )

        # Idempotent replay: the same key for the same tenant returns the
        # original transaction instead of inserting a duplicate. Reusing a
        # key with a different payload is a client bug and returns 409.
        idempotency_hash = (
            _idempotency_payload_hash(payload) if idempotency_key else None
        )
        if idempotency_key:
            existing = (
                db.query(models.Transaction)
                .filter(
                    models.Transaction.tenant_id == tenant.id,
                    models.Transaction.idempotency_key == idempotency_key,
                )
                .first()
            )
            if existing:
                if existing.idempotency_hash != idempotency_hash:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Idempotency-Key sudah dipakai untuk permintaan "
                            "dengan payload berbeda."
                        ),
                    )
                return _transaction_response(existing)

        receipt_data = payload.receipt_data or {}
        normalized_items = payload.items or normalize_items_from_receipt_data(
            receipt_data
        )

        if not normalized_items:
            raise HTTPException(
                status_code=400,
                detail="Payload OCR harus berisi field items yang valid.",
            )

        total_amount = payload.total_amount
        if total_amount is None:
            total_amount = float(
                sum(item.price * item.quantity for item in normalized_items)
            )

        desc_parts = [
            f"{item.quantity}x {item.item} @ {item.price}" for item in normalized_items
        ]
        description = "\n".join(desc_parts)
        if payload.notes:
            description += f"\nNotes: {payload.notes}"
        merchant_name = payload.merchant_name or receipt_data.get("merchant_name")
        if merchant_name:
            description = f"Merchant: {merchant_name}\n" + description

        new_transaction = models.Transaction(
            tenant_id=tenant.id,
            recorded_by=user.id,
            type=txn_type,
            amount=total_amount,
            category=payload.category
            or receipt_data.get("category")
            or "Uncategorized",
            description=description,
            raw_image_url=payload.receipt_filename,
            idempotency_key=idempotency_key,
            idempotency_hash=idempotency_hash,
        )

        db.add(new_transaction)
        _apply_inventory(db, tenant.id, normalized_items, sign=-1 if txn_type == models.TransactionTypeEnum.INCOME else 1)
        try:
            db.commit()
        except IntegrityError:
            # Concurrent request with the same key won the race: return
            # the row it inserted instead of failing or duplicating.
            db.rollback()
            if idempotency_key is None:
                # No key means no legitimate duplicate-recovery lookup:
                # querying idempotency_key == None would return the first
                # unrelated NULL-key row for this tenant. Surface the
                # failure instead.
                raise
            existing = (
                db.query(models.Transaction)
                .filter(
                    models.Transaction.tenant_id == tenant.id,
                    models.Transaction.idempotency_key == idempotency_key,
                )
                .first()
            )
            if existing:
                if existing.idempotency_hash != idempotency_hash:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Idempotency-Key sudah dipakai untuk permintaan "
                            "dengan payload berbeda."
                        ),
                    )
                return _transaction_response(existing)
            raise
        db.refresh(new_transaction)

        return _transaction_response(new_transaction)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Gagal menyimpan transaksi")
        raise HTTPException(
            status_code=500,
            detail="Terjadi kesalahan internal saat menyimpan transaksi.",
        )



# ─────────────────────────────────────────────────────────────────────────────
# Simple text recording (graduated from rapikas-agent's parser patterns)
# ─────────────────────────────────────────────────────────────────────────────

def _parse_money_token(token: str) -> float | None:
    """Parse an Indonesian money token, handling rb/ribu/k and jt/juta."""
    cleaned = str(token).strip().lower()
    multiplier = 1.0
    for suffix, mult in (("juta", 1_000_000.0), ("jt", 1_000_000.0), ("ribu", 1000.0), ("rb", 1000.0), ("k", 1000.0)):
        if cleaned.endswith(suffix):
            multiplier = mult
            cleaned = cleaned[: -len(suffix)].strip()
            break
    value = normalize_numeric_token(cleaned)
    return value * multiplier if value is not None else None


# "2 kopi @15000" / "kopi 2 x 15000" / "listrik 500rb" (quantity defaults to 1)
_TEXT_QTY_FIRST = re.compile(r"^(\d+)\s*(?:x|pcs|unit)?\s+(.+?)\s*(?:x|@|\*)\s*(\S+)$", re.IGNORECASE)
_TEXT_QTY_MIDDLE = re.compile(r"^(.+?)\s+(\d+)\s*(?:x|@|\*)\s*(\S+)$", re.IGNORECASE)
_TEXT_NAME_AMOUNT = re.compile(r"^(.+?)\s+(\S+)$")
_TEXT_CATEGORY_HINTS = (
    ("Food", ("kopi", "makan", "nasi", "minum", "susu", "roti")),
    ("Utilities", ("listrik", "air", "pulsa", "kuota", "internet")),
    ("Supplies", ("gula", "beras", "bahan", "semen", "kertas")),
)


def parse_simple_text_transaction(text: str) -> dict | None:
    """Parse one-line WhatsApp text into {type, items, category} or None."""
    cleaned = " ".join(str(text or "").split()).strip(" .!")
    if not cleaned:
        return None

    txn_type = models.TransactionTypeEnum.EXPENSE
    match_verb = re.match(r"^(jual|beli|bayar|catat)\s+", cleaned, re.IGNORECASE)
    if match_verb:
        if match_verb.group(1).lower() == "jual":
            txn_type = models.TransactionTypeEnum.INCOME
        cleaned = cleaned[match_verb.end():]

    name = qty = price = None
    m = _TEXT_QTY_FIRST.match(cleaned) or _TEXT_QTY_MIDDLE.match(cleaned)
    if m:
        if m.re is _TEXT_QTY_FIRST:
            qty, name, price_token = int(m.group(1)), m.group(2), m.group(3)
        else:
            name, qty, price_token = m.group(1), int(m.group(2)), m.group(3)
        price = _parse_money_token(price_token)
    else:
        m = _TEXT_NAME_AMOUNT.match(cleaned)
        if not m:
            return None
        name, price = m.group(1), _parse_money_token(m.group(2))
        qty = 1

    name = " ".join(str(name or "").strip().split())
    if price is None or price <= 0 or qty is None or qty < 1 or len(name) < 2:
        return None
    if not any(ch.isalpha() for ch in name):
        return None

    lowered = name.lower()
    category = "Uncategorized"
    for label, keywords in _TEXT_CATEGORY_HINTS:
        if any(word in lowered for word in keywords):
            category = label
            break

    return {
        "type": txn_type,
        "items": [TransactionItem(item=name, quantity=qty, price=price)],
        "category": category,
    }


class RecordTextRequest(BaseModel):
    tenant_id: str
    user_id: str
    text: str = Field(..., min_length=3, max_length=1000)


@app.post("/record-text")
def record_text_transaction(
    payload: RecordTextRequest,
    db: Session = Depends(get_db),
    _token: None = Depends(require_engine_token),
):
    """Record a transaction from one plain WhatsApp text line.

    Deliberately deterministic (no LLM): patterns like
    "Beli 2 gula @12000", "Jual kopi 15000", "Bayar listrik 500rb".
    Ambiguous text is rejected with a format hint instead of guessed.
    """
    parsed = parse_simple_text_transaction(payload.text)
    if parsed is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Format tidak dikenali. Contoh: 'Beli 2 gula @12000' "
                "atau 'Jual kopi susu 15000'."
            ),
        )
    items = parsed["items"]
    request = SaveTransactionRequest(
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        source="whatsapp-text",
        items=items,
        total_amount=sum(i.price * i.quantity for i in items),
        category=parsed["category"],
        transaction_type=parsed["type"].value,
        notes=f"via text: {payload.text}",
    )
    result = save_transaction(request, db, idempotency_key=None, _token=None)
    return {
        **result,
        "parsed": {
            "type": parsed["type"].value,
            "category": parsed["category"],
            "items": [i.model_dump() for i in items],
        },
    }


@app.get("/products")
def list_products(
    tenant_id: str,
    db: Session = Depends(get_db),
    _token: None = Depends(require_engine_token),
):
    try:
        tenant_uuid = uuid.UUID(tenant_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="tenant_id tidak valid.")

    tenant = db.query(models.Tenant).filter(models.Tenant.id == tenant_uuid).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant tidak ditemukan.")

    products = (
        db.query(models.Product)
        .filter(models.Product.tenant_id == tenant.id)
        .order_by(models.Product.normalized_name)
        .all()
    )
    return {
        "tenant_id": str(tenant.id),
        "products": [
            {
                "id": str(product.id),
                "name": product.name,
                "unit": product.unit,
                "stock_qty": float(product.stock_qty or 0),
                "updated_at": product.updated_at.isoformat()
                if product.updated_at
                else None,
            }
            for product in products
        ],
    }


@app.post("/extract-receipt")
def extract_receipt(
    request: Request,
    file: UploadFile = File(...),
    _token: None = Depends(require_engine_token),
):
    _check_ocr_rate_limit(request)
    try:
        # 1. Membaca file gambar ke dalam buffer memori
        file_bytes = file.file.read(MAX_RECEIPT_IMAGE_BYTES + 1)
        if not file_bytes:
            raise HTTPException(status_code=400, detail="File gambar kosong.")
        if len(file_bytes) > MAX_RECEIPT_IMAGE_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Ukuran gambar melebihi batas 10 MB.",
            )
        content_type = (file.content_type or "").lower()
        if not content_type.startswith("image/"):
            raise HTTPException(
                status_code=415,
                detail="Format file tidak didukung. Kirimkan gambar (JPEG/PNG/WebP).",
            )
        derived_mime = _sniff_image_mime(file_bytes)
        if derived_mime is None:
            raise HTTPException(
                status_code=415,
                detail="Format file tidak didukung. Kirimkan gambar (JPEG/PNG/WebP) yang valid.",
            )

        # 2. Mengubah format biner gambar menjadi string Base64
        # (Wajib untuk transmisi payload JSON ke endpoint NVIDIA)
        base64_image = base64.b64encode(file_bytes).decode("utf-8")

        # 3. Menyiapkan header dan payload HTTP
        headers = {
            "Authorization": f"Bearer {NVIDIA_API_KEY}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        # Prompt Engineering: Memaksa model untuk mengembalikan data terstruktur
        payload = {
            "model": "nvidia/nemotron-ocr-v2",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": 'Anda adalah agen OCR RapiKas untuk struk Indonesia. Ekstrak data dari gambar struk/nota ini dan kembalikan JSON murni yang valid. Schema wajib: {"merchant_name": string, "category": string, "transaction_date": string|null, "items": [{"item": string, "quantity": integer, "price": number}], "total_amount": number, "payment_method": string|null, "currency": "IDR"}. Aturan: 1) gunakan bahasa yang umum dipakai di struk Indonesia, 2) item harus masuk ke array items, 3) quantity harus integer, 4) price harus angka numerik tanpa simbol mata uang, 5) total_amount harus angka numerik, 6) kalau quantity tidak tersedia, gunakan 1, 7) category HARUS disimpulkan dari nama item atau toko (misal: \'Food\', \'Supplies\', \'Transport\', \'Utilities\', \'Other\'), 8) jangan tambahkan teks penjelasan apa pun sebelum atau sesudah JSON.',
                        },
                        {
                            "type": "image_url",
                            "image_url": {
                                # Derived from magic bytes, never the
                                # client-supplied Content-Type.
                                "url": f"data:{derived_mime};base64,{base64_image}"
                            },
                        },
                    ],
                }
            ],
            "max_tokens": 1024,
            "temperature": 0.1,
        }

        # 4. Mengeksekusi request ke server NVIDIA
        logger.info(
            "Meneruskan task OCR ke NVIDIA untuk file: %s",
            _safe_log_value(file.filename),
        )
        try:
            with _ocr_slot():
                response = requests.post(
                    NVIDIA_API_URL, headers=headers, json=payload, timeout=30
                )
        except requests.exceptions.RequestException as req_err:
            logger.warning("Error koneksi ke NVIDIA: %s", req_err)
            raise HTTPException(
                status_code=502,
                detail="Koneksi ke server OCR gagal atau timeout. Mohon coba lagi nanti.",
            )

        # 5. Evaluasi dan Error Handling
        if response.status_code != 200:
            logger.warning(
                "Error response dari NVIDIA (%s): %s",
                response.status_code,
                response.text,
            )
            if response.status_code in (401, 403):
                raise HTTPException(
                    status_code=500, detail="Konfigurasi API Key OCR tidak valid."
                )
            elif response.status_code == 429:
                raise HTTPException(
                    status_code=503,
                    detail="Server OCR sedang sibuk, mohon coba beberapa saat lagi.",
                )
            else:
                raise HTTPException(
                    status_code=502,
                    detail=f"Server OCR sedang mengalami gangguan (Error {response.status_code}).",
                )

        try:
            response_data = response.json()
            # Mengekstrak teks dari struktur JSON balasan NVIDIA
            extracted_text = response_data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise HTTPException(
                status_code=502,
                detail="Response OCR tidak valid.",
            )
        normalized_data = normalize_ocr_payload(extracted_text)
        validated_ocr = validate_ocr_output(normalized_data)

        # 6. Mengembalikan hasil ke Node.js Gateway
        return {"filename": file.filename, "status": "success", "data": validated_ocr}

    except HTTPException:
        raise
    except Exception:
        logger.exception("Exception tak tertangani di AI engine")
        raise HTTPException(
            status_code=500, detail="Terjadi kesalahan internal server."
        )
