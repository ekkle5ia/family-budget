"""Parse myBCA transaction notification emails into expenses.

Supported (from real samples, English-language myBCA emails):
  * QRIS payments                 -> kind "qris"
  * Transfers to BCA Virtual Accounts (e-wallet top-ups, bills, marketplaces) -> kind "va_payment"
  * Transfers to other accounts / banks (BI FAST, online, etc.)             -> kind "transfer"

All three share the layout "Label <tab> : <tab> Value", one per line (some lines indented).
HTML emails are flattened to that same layout first, so both forms use the same code path.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from html.parser import HTMLParser

from .formatting import format_rupiah, parse_rupiah

MYBCA_MARKERS = ("transaction through mybca", "transaksi melalui mybca")
SUCCESS_WORDS = {"successful", "success", "berhasil", "sukses"}


@dataclass
class ParsedExpense:
    occurred_at: datetime
    amount: int
    merchant: str
    description: str
    kind: str
    reference: str

    @property
    def external_ref(self) -> str:
        return f"bca:{self.reference}"


class NotATransaction(Exception):
    """The email isn't a myBCA spending notification (or isn't a successful one)."""


# ---------- HTML -> text ----------

class _HTMLToText(HTMLParser):
    """Flatten HTML: table cells in a row are joined with tabs, rows/blocks become lines."""

    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "tbody"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.current: list[str] = []
        self.cell: list[str] | None = None
        self.skip = 0

    def _flush_line(self):
        if self.current:
            self.lines.append("\t".join(c for c in self.current))
        self.current = []

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip += 1
        elif tag in ("td", "th"):
            self.cell = []
        elif tag in self.BLOCK:
            self._flush_line()

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("td", "th"):
            if self.cell is not None:
                self.current.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag in self.BLOCK:
            self._flush_line()

    def handle_data(self, data):
        if self.skip:
            return
        if self.cell is not None:
            self.cell.append(data)
        elif data.strip():
            self.current.append(re.sub(r"\s+", " ", data).strip())

    def text(self) -> str:
        self._flush_line()
        return "\n".join(self.lines)


def html_to_text(html: str) -> str:
    p = _HTMLToText()
    p.feed(html)
    p.close()
    return unescape(p.text())


# ---------- field extraction ----------

_FIELD_RE = re.compile(r"^\s*([^:\t|\n]{2,60}?)\s*[\t|]*\s*:\s*[\t|]*\s*(.*?)\s*\|?\s*$")


def extract_fields(text: str) -> dict[str, str]:
    """Return {normalised label: value} for every "Label : Value" line. First occurrence wins."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        m = _FIELD_RE.match(line)
        if not m:
            continue
        label = re.sub(r"\s+", " ", m.group(1)).strip().lower().rstrip(".")
        label = label.replace("no.", "no").rstrip(".")
        value = re.sub(r"[\t ]+", " ", m.group(2)).strip()
        fields.setdefault(label, value)
    return fields


def _first(fields: dict[str, str], *labels: str) -> str:
    for label in labels:
        if fields.get(label):
            return fields[label]
    return ""


def _parse_date(value: str) -> datetime:
    for fmt in ("%d %b %Y %H:%M:%S", "%d %b %Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d %B %Y %H:%M:%S"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    raise NotATransaction(f"unrecognised transaction date: {value!r}")


_MONEY_RE = re.compile(r"(?:IDR|Rp\.?)\s*([\d][\d.,]*)", re.I)
_AMOUNT_WORDS = ("total", "amount", "nominal", "jumlah", "payment", "tagihan", "bayar")
_NOT_AMOUNT_WORDS = ("fee", "biaya", "charge", "admin", "pan", "no", "rrn", "account", "rekening")


def _money(value: str) -> int | None:
    """'IDR 1,250,000.00' / 'Rp 50.000' / a bare '50,000' -> int; anything else -> None."""
    value = value or ""
    m = _MONEY_RE.search(value)
    raw = m.group(1) if m else (value.strip() if re.fullmatch(r"\s*\d[\d.,]*\s*", value) else None)
    if raw is None:
        return None
    try:
        return parse_rupiah(raw)
    except ValueError:
        return None


def _find_amount(f: dict[str, str], text: str, labels: tuple[str, ...]) -> tuple[int, str]:
    """Find the transaction amount. Returns (amount, label it came from).

    1. the known labels for this email type, in order;
    2. any other label that looks like an amount (prefers ones with "total"), never fees/charges;
    3. last resort: the largest IDR/Rp figure anywhere in the email (the total is always the largest).
    """
    for label in labels:
        if (v := _money(f.get(label, ""))) is not None:
            return v, label
    found = []
    for label, value in f.items():
        words = re.split(r"[^a-z]+", label)
        if any(w in label for w in _AMOUNT_WORDS) and not any(w in words for w in _NOT_AMOUNT_WORDS):
            if _MONEY_RE.search(value) and (v := _money(value)) is not None:
                found.append(("total" not in label, label, v))
    if found:
        _, label, v = sorted(found)[0]
        return v, label
    figures = [parse_rupiah(m.group(1)) for m in _MONEY_RE.finditer(text)]
    figures = [x for x in figures if x > 0]
    if figures:
        return max(figures), "largest figure"
    raise NotATransaction("no amount found in the email")


# ---------- main entry point ----------

def parse_mybca_email(body: str, is_html: bool = False) -> ParsedExpense:
    """Parse one email body. Raises NotATransaction for anything that isn't a successful spend."""
    text = html_to_text(body) if is_html else body
    text = text.replace("\xa0", " ").replace("\u200b", "")
    # Collapse tabs/newlines/nbsp so formatting in the HTML (bold "myBCA", line breaks) can't hide the phrase.
    flat = re.sub(r"\s+", " ", text).lower()
    f = extract_fields(text)
    has_marker = any(m in flat for m in MYBCA_MARKERS)
    looks_like_txn = bool(_first(f, "reference no", "no referensi") and _first(f, "transaction date", "tanggal transaksi"))
    if not (has_marker or looks_like_txn):
        raise NotATransaction("not a myBCA transaction email")

    status = _first(f, "status").lower()
    if status and status not in SUCCESS_WORDS:
        raise NotATransaction(f"transaction status is {status!r}")

    reference = _first(f, "reference no", "no referensi")
    if not reference:
        raise NotATransaction("no reference number")
    occurred_at = _parse_date(_first(f, "transaction date", "tanggal transaksi"))

    txn_type = _first(f, "transaction type", "jenis transaksi")
    transfer_type = _first(f, "transfer type", "jenis transfer")
    notes: list[str] = []

    if "qris" in txn_type.lower():
        kind = "qris"
        merchant = _first(f, "payment to")
        amount, _ = _find_amount(f, text, ("total payment", "amount", "payment amount"))
        if loc := _first(f, "merchant location"):
            notes.append(loc)
    elif "virtual account" in transfer_type.lower():
        kind = "va_payment"
        merchant = _first(f, "company/product name", "name")
        amount, _ = _find_amount(f, text, ("total payment", "pay amount", "payment amount", "amount"))
        if desc := _first(f, "description"):
            notes.append(desc)
    elif transfer_type:
        kind = "transfer"
        merchant = _first(f, "beneficiary name", "name")
        amount, label = _find_amount(f, text, ("total payment", "total amount", "amount", "transfer amount", "nominal"))
        if "total" not in label and label != "largest figure":   # a base amount: add the fee
            fee = _money(_first(f, "fee", "transfer fee", "biaya")) or 0
            if fee:
                amount += fee
                notes.append(f"incl. {format_rupiah(fee)} fee")
        if remarks := _first(f, "remarks", "description"):
            notes.insert(0, remarks)
        method = _first(f, "transfer method")
        notes.append(f"{transfer_type} via {method}" if method else transfer_type)
    elif "flazz" in txn_type.lower():
        # BCA Flazz prepaid card top-up (toll roads, transit, parking, some shops)
        kind = "topup"
        merchant = "BCA Flazz top-up"
        amount, _ = _find_amount(f, text, ("top up amount", "total payment", "amount"))
    elif txn_type:
        # Any other myBCA transaction type (e-wallet top-ups, bill payments, ...): record it rather than
        # skip it. Merchant = the payee if the email names one, else the transaction type itself.
        kind = "other"
        # (never "customer name": that is the account holder, not the payee)
        merchant = _first(f, "payment to", "company/product name", "merchant name", "biller name",
                          "beneficiary name") or txn_type
        amount, _ = _find_amount(f, text, ("total payment", "top up amount", "payment amount", "amount"))
        if merchant != txn_type:
            notes.append(txn_type)
    else:
        raise NotATransaction("unsupported myBCA email: no transaction type")

    if amount <= 0:
        raise NotATransaction("zero amount")

    return ParsedExpense(
        occurred_at=occurred_at,
        amount=amount,
        merchant=merchant.strip() or "(unknown)",
        description=" · ".join(n for n in notes if n),
        kind=kind,
        reference=reference,
    )
