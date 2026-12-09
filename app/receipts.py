"""Read receipts (photos or PDFs) with Claude and suggest an expense + category.

Suggestions only: the result pre-fills the expense form (or offers to attach the receipt to a matching
existing expense); a person confirms. The receipt image is sent to the Claude API to be read; a
compressed copy is kept on the server next to the expense.
"""
import base64
import io
import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path

from . import config

log = logging.getLogger("receipts")

MAX_UPLOAD = 15 * 1024 * 1024
MAX_SIDE = 1600            # px; plenty to read a receipt, keeps requests small
UNKNOWN = "UNKNOWN"

SYSTEM_PROMPT = """You read shop receipts for a family budget app in Indonesia and turn them into one expense.

Extract:
- merchant: the shop or restaurant name as printed (not the mall or the payment provider).
- date / time: when the purchase happened, as YYYY-MM-DD and HH:MM (24h). Indonesian receipts usually \
print dates day-first (dd/mm/yy). Use "" if not shown.
- total: the final amount paid, in whole rupiah, INCLUDING tax (PPN / PB1) and service charge. \
Indonesian receipts use "." as the thousands separator ("Rp 125.000" is 125000). Do not use the \
cash handed over ("Tunai", "Cash") or the change ("Kembali", "Change"). Use 0 if you can't read it.
- items: a short summary of what was bought (at most about 10 words), e.g. "2 coffees, 1 croissant".
- payment: how it was paid if printed (e.g. "QRIS", "Debit BCA", "Cash", "Credit card"), else "".
- category: the single best category from the family's list, or UNKNOWN if unclear.
- confidence and reason: how sure you are of the category, and one short sentence why.
Set readable to false if the image isn't a receipt or is too blurry to read the total."""


class ReceiptError(Exception):
    pass


def is_enabled() -> bool:
    return config.AI_SUGGESTIONS


def receipts_dir() -> Path:
    d = config.DATA_DIR / "receipts"
    d.mkdir(exist_ok=True)
    return d


def receipt_path(expense_id: int) -> Path:
    return receipts_dir() / f"{int(expense_id)}.jpg"


def temp_path(token: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{24}", token or ""):
        raise ReceiptError("invalid receipt reference")
    return receipts_dir() / f"tmp_{token}.jpg"


# ---------- file handling ----------

def prepare(data: bytes) -> tuple[bytes, str, bytes | None]:
    """Validate an upload. Returns (bytes_for_claude, media_type, jpeg_to_keep_or_None)."""
    if len(data) > MAX_UPLOAD:
        raise ReceiptError("that file is too large (over 15 MB)")
    if data.startswith(b"%PDF"):
        return data, "application/pdf", None
    head = data[:12]
    if b"ftypheic" in head or b"ftypheix" in head or b"ftypmif1" in head:
        raise ReceiptError("HEIC photos aren't supported. In your iPhone camera settings choose "
                           "'Most Compatible', or take a screenshot of the photo and upload that")
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)     # phone photos are often stored sideways
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        img = img.convert("RGB")
    except (UnidentifiedImageError, OSError) as exc:
        raise ReceiptError("that doesn't look like a photo or PDF of a receipt") from exc
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85, optimize=True)
    jpeg = out.getvalue()
    return jpeg, "image/jpeg", jpeg


def save_temp(jpeg: bytes | None) -> str:
    """Keep the compressed image until the expense is saved. Returns a token ("" for PDFs)."""
    if not jpeg:
        return ""
    for old in receipts_dir().glob("tmp_*.jpg"):       # tidy abandoned uploads (> 1 day old)
        if datetime.fromtimestamp(old.stat().st_mtime) < datetime.now() - timedelta(days=1):
            old.unlink(missing_ok=True)
    token = secrets.token_hex(12)
    temp_path(token).write_bytes(jpeg)
    return token


def attach(token: str, expense_id: int) -> bool:
    if not token:
        return False
    try:
        src = temp_path(token)
    except ReceiptError:
        return False
    if not src.exists():
        return False
    src.replace(receipt_path(expense_id))
    return True


# ---------- Claude ----------

def _schema(category_names: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "readable": {"type": "boolean"},
            "merchant": {"type": "string"},
            "date": {"type": "string"},
            "time": {"type": "string"},
            "total": {"type": "integer"},
            "items": {"type": "string"},
            "payment": {"type": "string"},
            "category": {"type": "string", "enum": category_names + [UNKNOWN]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            "reason": {"type": "string"},
        },
        "required": ["readable", "merchant", "date", "time", "total", "items", "payment",
                     "category", "confidence", "reason"],
        "additionalProperties": False,
    }


def make_client():
    import anthropic
    return anthropic.Anthropic()


def read_receipt(client, content: bytes, media_type: str, category_names: list[str]) -> dict:
    block_type = "document" if media_type == "application/pdf" else "image"
    source = {"type": "base64", "media_type": media_type, "data": base64.standard_b64encode(content).decode()}
    response = client.beta.messages.create(
        model=config.AI_MODEL,
        max_tokens=4000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": [
            {"type": block_type, "source": source},
            {"type": "text", "text": "Family categories: " + ", ".join(category_names)},
        ]}],
        output_config={"format": {"type": "json_schema", "schema": _schema(category_names)}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise ReceiptError("Claude declined to read this image")
    if response.stop_reason == "max_tokens":
        raise ReceiptError("the answer was cut off; please try again")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReceiptError("couldn't understand the answer; please try again") from exc
    if not data.get("readable") or not data.get("total"):
        raise ReceiptError("couldn't read a total on that receipt. Try a sharper, well-lit photo")
    return data


def when(data: dict) -> datetime:
    """Purchase time from the receipt; falls back to now if missing, unparseable or in the future."""
    try:
        d = date.fromisoformat(data.get("date", ""))
    except ValueError:
        return datetime.now().replace(second=0, microsecond=0)
    t = (0, 0)
    if m := re.fullmatch(r"(\d{1,2}):(\d{2})", data.get("time", "")):
        t = (min(int(m.group(1)), 23), min(int(m.group(2)), 59))
    dt = datetime(d.year, d.month, d.day, *t)
    return dt if dt <= datetime.now() + timedelta(days=1) else datetime.now().replace(second=0, microsecond=0)


def find_matches(db, amount: int, around: datetime, limit: int = 3):
    """Existing expenses this receipt probably belongs to (same amount, within a day)."""
    from sqlalchemy import select

    from .models import Expense
    return list(db.scalars(select(Expense).where(
        Expense.amount == amount,
        Expense.occurred_at >= around - timedelta(days=1, hours=12),
        Expense.occurred_at <= around + timedelta(days=1, hours=12),
    ).order_by(Expense.occurred_at.desc()).limit(limit)))
