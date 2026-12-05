"""Read BCA monthly account statements ("Rekening Tahapan" PDF, a.k.a. e-Statement / mutasi rekening).

Catches what notification emails miss: debit-card and QR purchases, ATM withdrawals, bank fees, Flazz
top-ups, and transactions from before email import started. Only debits (spending) are returned;
credits (income) are counted for the checksum and otherwise ignored.

The PDF is read by column position (TANGGAL | KETERANGAN | CBG | MUTASI | SALDO), and the result is
checked against the statement's own summary ("MUTASI DB : <total> <count>").
"""
import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import date

MONTHS_ID = {"JANUARI": 1, "FEBRUARI": 2, "MARET": 3, "APRIL": 4, "MEI": 5, "JUNI": 6, "JULI": 7,
             "AGUSTUS": 8, "SEPTEMBER": 9, "OKTOBER": 10, "NOVEMBER": 11, "DESEMBER": 12}
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{2}")
_DDMM = re.compile(r"(\d{2})/(\d{2})")


class StatementError(Exception):
    """The file can't be read as a BCA statement (wrong file, wrong password, unknown layout)."""


@dataclass
class Row:
    date: str            # ISO date of the transaction
    amount: int          # whole rupiah
    merchant: str
    kind: str            # qris | card | va_payment | transfer | topup | atm | fee | other
    description: str = ""
    raw_type: str = ""
    external_ref: str = ""
    selected: bool = True
    duplicate_of: str = ""   # filled in by find_duplicates(): the existing expense this matches
    note: str = ""


@dataclass
class Statement:
    year: int
    month: int
    account_tail: str
    rows: list[Row] = field(default_factory=list)
    debit_total: int = 0          # parsed, before merging fees into transfers
    debit_count: int = 0
    summary_total: int | None = None
    summary_count: int | None = None
    credit_count: int = 0

    @property
    def checksum_ok(self) -> bool:
        return self.summary_total == self.debit_total and self.summary_count == self.debit_count

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Statement":
        rows = [Row(**r) for r in d.pop("rows")]
        return cls(rows=rows, **d)


def _money(text: str) -> int:
    return int(round(float(text.replace(",", ""))))


# ---------------------------------------------------------------- PDF -> raw rows

def _lines(words, min_top=0.0, tol=3.0):
    """Group pdfplumber words into lines (sorted by x)."""
    lines: list[list[dict]] = []
    for w in sorted((w for w in words if w["top"] > min_top), key=lambda w: (w["top"], w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _header(words) -> dict:
    """Column header words, taken from the header line only (the same words also occur in rows)."""
    for line in _lines(words):
        texts = [w["text"] for w in line]
        if "TANGGAL" in texts and "MUTASI" in texts and "SALDO" in texts:
            return {w["text"]: w for w in line}
    raise StatementError("this doesn't look like a BCA account statement (no TANGGAL/MUTASI columns)")


def _raw_rows(pdf):
    year = month = None
    account = ""
    summary: dict[str, tuple[int, int | None]] = {}
    raw: list[dict] = []
    cur = None
    for page in pdf.pages:
        words = page.extract_words()
        if not words:
            continue
        text_lines = [" ".join(w["text"] for w in line) for line in _lines(words)]
        if year is None:
            for t in text_lines:
                if m := re.search(r"PERIODE\s*:\s*([A-Z]+)\s+(\d{4})", t):
                    month, year = MONTHS_ID.get(m.group(1)), int(m.group(2))
                if m := re.search(r"NO\.\s*REKENING\s*:\s*(\d+)", t):
                    account = m.group(1)
        hdr = _header(words)
        x_type = hdr["TANGGAL"]["x1"] + 5                        # date | type
        x_detail = hdr["KETERANGAN"]["x0"] + 0.15 * (hdr["CBG"]["x0"] - hdr["KETERANGAN"]["x0"])
        x_cbg = hdr["CBG"]["x0"] - 15
        x_mut = hdr["CBG"]["x1"] + 5
        x_saldo = hdr["SALDO"]["x0"] - 25
        for line in _lines(words, min_top=hdr["TANGGAL"]["bottom"] + 2):
            txt = " ".join(w["text"] for w in line)
            if "Bersambung" in txt:
                continue
            if m := re.match(r"(SALDO AWAL|MUTASI CR|MUTASI DB|SALDO AKHIR)\s*:\s*([\d,]+\.\d{2})\s*(\d+)?", txt):
                summary[m.group(1)] = (_money(m.group(2)), int(m.group(3)) if m.group(3) else None)
                continue
            cols = {"date": [], "type": [], "detail": [], "cbg": [], "mut": []}
            for w in line:
                x = w["x0"]
                key = ("date" if x < x_type else "type" if x < x_detail else "detail" if x < x_cbg
                       else "cbg" if x < x_mut else "mut" if x < x_saldo else None)
                if key:
                    cols[key].append(w["text"])
            if cols["date"] and _DDMM.fullmatch(cols["date"][0]):
                cur = {"date": cols["date"][0], "type": [" ".join(cols["type"])], "detail": [],
                       "mut": cols["mut"], "cbg": cols["cbg"]}
                raw.append(cur)
            elif cur is None:
                continue
            else:
                if cols["type"]:
                    cur["type"].append(" ".join(cols["type"]))
                cur["mut"] += cols["mut"]
            if cur is not None and cols["detail"]:
                cur["detail"].append(" ".join(cols["detail"]))
    if not year or not month:
        raise StatementError("couldn't find the statement period (PERIODE)")
    return year, month, account, raw, summary


# ---------------------------------------------------------------- raw rows -> spending rows

def _when(ddmm: str, year: int, month: int) -> str:
    d, m = int(ddmm[:2]), int(ddmm[3:5])
    y = year - 1 if m > month + 1 else year   # e.g. "TGL: 31/12" on a January statement
    return date(y, m, d).isoformat()


def _clean(name: str) -> str:
    return re.sub(r"[\s,.;:-]+$", "", name).strip()


def _describe(r: dict, year: int, month: int) -> Row | None:
    """One raw debit row -> Row, or None for rows that aren't spending (opening balance)."""
    rtype = r["type"][0]
    detail = [d for d in r["detail"] if d and d != "-"]
    when = r["date"]
    for extra in r["type"][1:]:                     # "TANGGAL :03/11" = actual transaction date
        if m := re.search(r"TANGGAL\s*:\s*(\d{2}/\d{2})", extra):
            when = m.group(1)
    amount = _money(next(t for t in r["mut"] if _AMOUNT.fullmatch(t)))
    kind, merchant, notes = "other", "", []

    if rtype == "TRANSAKSI DEBIT":                  # QR (QRIS) payment
        kind = "qris"
        for d in detail:
            if m := re.match(r"TGL:\s*(\d{2}/\d{2})", d):
                when = m.group(1)
            elif m := re.match(r"\d+\.\d{2}(.+)", d):
                merchant = m.group(1)
    elif rtype == "KARTU DEBIT":                    # debit card at a shop
        kind, merchant = "card", detail[0] if detail else ""
    elif rtype == "DB DEBIT DOMESTIK":              # domestic debit network card payment
        kind, merchant = "card", detail[1] if len(detail) > 1 else (detail[0] if detail else "")
    elif rtype.startswith("TRSF E-BANKING DB"):
        ref = detail[0] if detail else ""
        if "/FTFVA/" in ref:                        # virtual account: e-wallet, marketplace, bills
            kind = "va_payment"
            merchant = detail[1].split("/", 1)[-1] if len(detail) > 1 else ""
        else:                                       # FTSCY etc.: transfer to a BCA account
            kind = "transfer"
            rest = [d for d in detail[1:] if not re.fullmatch(r"[\d.]+", d)]
            merchant = rest[-1] if rest else ""
            notes = rest[:-1]
    elif rtype == "BI-FAST DB":
        kind = "transfer"
        merchant = detail[2] if len(detail) > 2 else ""
        if detail and "BIAYA" in detail[0]:
            kind = "_fee_for_transfer"
    elif rtype == "SWITCHING DB":                   # interbank transfer (+ a separate fee line)
        kind = "transfer"
        name = detail[1] if len(detail) > 1 else ""
        merchant = name.split("-", 1)[1] if re.match(r"[A-Z0-9]+-", name) else name
        if detail and detail[0].startswith("TRANSFER KE"):
            kind = "_fee_for_transfer"
    elif rtype.startswith("FLAZZ"):
        kind, merchant = "topup", "BCA Flazz top-up"
    elif rtype == "TARIKAN ATM":
        kind, merchant = "atm", "ATM cash withdrawal"
    elif rtype == "BIAYA ADM":
        kind, merchant = "fee", "BCA account admin fee"
    else:
        merchant = " ".join([rtype] + detail[:1])

    return Row(date=_when(when, year, month), amount=amount, merchant=_clean(merchant) or rtype.title(),
               kind=kind, description=" · ".join(notes), raw_type=rtype)


def _merge_fees(rows: list[Row]) -> list[Row]:
    """BI-FAST and interbank transfers list the fee as its own line; fold it into the transfer, as the
    notification emails (and so the app) record transfer + fee as one amount."""
    out: list[Row] = []
    for row in rows:
        if row.kind == "_fee_for_transfer":
            target = next((o for o in reversed(out[-3:]) if o.kind == "transfer" and o.date == row.date
                           and o.merchant == row.merchant), None)
            if target is not None:
                target.amount += row.amount
                target.description = " · ".join(x for x in (target.description, f"incl. Rp {row.amount:,} fee".replace(",", ".")) if x)
                continue
            row.kind, row.merchant = "fee", f"Transfer fee {row.merchant}".strip()
        out.append(row)
    return out


def _refs(rows: list[Row], account: str) -> None:
    """Stable IDs so importing the same statement twice never duplicates anything."""
    seen: dict[str, int] = {}
    for row in rows:
        key = f"{account}|{row.date}|{row.amount}|{row.raw_type}|{row.merchant}"
        n = seen[key] = seen.get(key, 0) + 1
        row.external_ref = "stmt:" + hashlib.sha1(f"{key}|{n}".encode()).hexdigest()[:20]


def parse_statement(path_or_file, password: str = "") -> Statement:
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    try:
        pdf = pdfplumber.open(path_or_file, password=password or "")
    except PDFPasswordIncorrect as exc:
        raise StatementError("the PDF needs a password (or the password is wrong)") from exc
    except Exception as exc:
        raise StatementError(f"couldn't open the file as a PDF ({type(exc).__name__})") from exc
    with pdf:
        try:
            year, month, account, raw, summary = _raw_rows(pdf)
        except PDFPasswordIncorrect as exc:
            raise StatementError("the PDF needs a password (or the password is wrong)") from exc

    st = Statement(year=year, month=month, account_tail=account[-4:])
    if "MUTASI DB" in summary:
        st.summary_total, st.summary_count = summary["MUTASI DB"]
    rows = []
    for r in raw:
        if not any(_AMOUNT.fullmatch(t) for t in r["mut"]):
            continue                                   # opening balance etc.
        if "DB" not in r["mut"]:
            st.credit_count += 1
            continue                                   # money in: not tracked
        row = _describe(r, year, month)
        st.debit_total += row.amount
        st.debit_count += 1
        rows.append(row)
    rows = _merge_fees(rows)
    for row in rows:
        if row.kind == "atm":
            row.selected = False
            row.note = "Cash withdrawal: left unticked so cash you record by hand isn't counted twice."
    _refs(rows, account)
    st.rows = rows
    return st


# ---------------------------------------------------------------- matching against what's recorded

def find_duplicates(db, st: Statement) -> None:
    """Untick rows that are already recorded: same statement row imported before (by reference), or an
    existing expense with the same amount within a day (e.g. from a myBCA email). One-to-one."""
    from datetime import datetime, timedelta

    from sqlalchemy import select

    from .models import Expense

    start = datetime(st.year, st.month, 1) - timedelta(days=3)
    end = datetime(st.year + (st.month == 12), st.month % 12 + 1, 1) + timedelta(days=3)
    existing = list(db.scalars(select(Expense).where(Expense.occurred_at >= start, Expense.occurred_at < end)))
    by_ref = {e.external_ref: e for e in existing if e.external_ref}
    used: set[int] = set()
    for row in st.rows:
        if row.external_ref in by_ref:
            e = by_ref[row.external_ref]
            used.add(e.id)
            row.selected, row.duplicate_of = False, "imported from a statement before"
            continue
        d = date.fromisoformat(row.date)
        match = next((e for e in existing if e.id not in used and e.amount == row.amount
                      and abs((e.occurred_at.date() - d).days) <= 1), None)
        if match:
            used.add(match.id)
            row.selected = False
            row.duplicate_of = f"{match.merchant or 'an expense'} ({match.occurred_at:%d %b})"
