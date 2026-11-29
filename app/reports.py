"""Report queries. Every figure excludes categories marked "not in totals"."""
import calendar
import math
from decimal import ROUND_HALF_UP, Decimal
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Category, Expense

MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def add_months(y: int, m: int, delta: int) -> tuple[int, int]:
    idx = y * 12 + (m - 1) + delta
    return idx // 12, idx % 12 + 1


def month_bounds(y: int, m: int, upto_day: int | None = None) -> tuple[datetime, datetime]:
    """[start, end) of a month, optionally cut after day `upto_day` (for fair month-to-date comparisons)."""
    start = datetime(y, m, 1)
    last = calendar.monthrange(y, m)[1]
    end_day = min(upto_day, last) if upto_day else last
    return start, datetime(y, m, end_day) + timedelta(days=1)


def _counted():
    return func.coalesce(Category.exclude_from_totals, False).is_(False)


def _base(*cols):
    return select(*cols).select_from(Expense).outerjoin(Category, Expense.category_id == Category.id).where(_counted())


def total_between(db: Session, start: datetime, end: datetime) -> int:
    q = _base(func.coalesce(func.sum(Expense.amount), 0)).where(Expense.occurred_at >= start, Expense.occurred_at < end)
    return db.scalar(q) or 0


# ---------- 1. monthly totals ----------

def monthly_totals(db: Session, y: int, m: int, n: int = 12) -> list[dict]:
    out = []
    for back in range(n - 1, -1, -1):
        yy, mm = add_months(y, m, -back)
        start, end = month_bounds(yy, mm)
        out.append({"y": yy, "m": mm, "key": f"{yy}-{mm:02d}", "label": MONTHS_SHORT[mm - 1],
                    "long": f"{calendar.month_name[mm]} {yy}", "total": total_between(db, start, end)})
    return out


# ---------- 2. category trends (small multiples) ----------

def category_trends(db: Session, y: int, m: int, n: int = 6) -> list[dict]:
    months = [add_months(y, m, -back) for back in range(n - 1, -1, -1)]
    start, _ = month_bounds(*months[0])
    _, end = month_bounds(y, m)
    month_key = func.strftime("%Y-%m", Expense.occurred_at)
    rows = db.execute(
        _base(Category.id, Category.name, Category.color, month_key, func.sum(Expense.amount))
        .where(Expense.occurred_at >= start, Expense.occurred_at < end, Expense.category_id.is_not(None))
        .group_by(Category.id, month_key)
    ).all()
    cats: dict[int, dict] = {}
    for cid, name, color, key, amt in rows:
        c = cats.setdefault(cid, {"id": cid, "name": name, "color": color, "by": {}})
        c["by"][key] = amt
    keys = [f"{yy}-{mm:02d}" for yy, mm in months]
    result = []
    for c in cats.values():
        series = [{"key": k, "label": MONTHS_SHORT[int(k[5:]) - 1], "amount": c["by"].get(k, 0)} for k in keys]
        peak = max(s["amount"] for s in series) or 1
        for s in series:
            s["pct"] = round(100 * s["amount"] / peak, 1)
        current, prior = series[-1]["amount"], series[:-1]
        avg_prior = sum(s["amount"] for s in prior) / len(prior) if prior else 0
        result.append({**c, "series": series, "current": current, "avg_prior": round(avg_prior),
                       "vs_avg": None if not avg_prior else round(100 * (current - avg_prior) / avg_prior)})
    result.sort(key=lambda c: (-c["current"], -sum(s["amount"] for s in c["series"])))
    return result


# ---------- 3. this month vs last month ----------

def month_comparison(db: Session, y: int, m: int, today: date) -> dict:
    """Per-category change vs the previous month. For the current month, compare the same days
    (1..today) of both months so a half-finished month isn't compared with a full one."""
    py, pm = add_months(y, m, -1)
    upto = today.day if (y, m) == (today.year, today.month) else None
    cur_s, cur_e = month_bounds(y, m, upto)
    prev_s, prev_e = month_bounds(py, pm, upto)

    def by_cat(start, end):
        rows = db.execute(
            _base(Category.id, Category.name, Category.color, func.sum(Expense.amount))
            .where(Expense.occurred_at >= start, Expense.occurred_at < end)
            .group_by(Category.id)
        ).all()
        return {(cid or 0): (name or "Uncategorised", color or "#b9bec6", amt) for cid, name, color, amt in rows}

    cur, prev = by_cat(cur_s, cur_e), by_cat(prev_s, prev_e)
    rows = []
    for cid in set(cur) | set(prev):
        name, color, _ = cur.get(cid) or prev[cid]
        a, b = (cur.get(cid) or (0, 0, 0))[2], (prev.get(cid) or (0, 0, 0))[2]
        rows.append({"id": cid, "name": name, "color": color, "now": a, "before": b, "delta": a - b,
                     "pct": None if not b else round(100 * (a - b) / b)})
    rows = [r for r in rows if r["delta"] != 0]
    rows.sort(key=lambda r: -abs(r["delta"]))
    biggest = max((abs(r["delta"]) for r in rows), default=1) or 1
    for r in rows:
        r["width"] = round(49 * abs(r["delta"]) / biggest, 2)  # % of the full row; zero line sits at 50%
    total_now, total_before = total_between(db, cur_s, cur_e), total_between(db, prev_s, prev_e)
    period = (f"1–{upto} {calendar.month_abbr[m]} vs 1–{min(upto, calendar.monthrange(py, pm)[1])} {calendar.month_abbr[pm]}"
              if upto else f"{calendar.month_name[m]} vs {calendar.month_name[pm]}")
    return {"rows": rows, "period": period, "now": total_now, "before": total_before,
            "delta": total_now - total_before, "partial": bool(upto)}


# ---------- 4. top merchants ----------

def top_merchants(db: Session, y: int, m: int, limit: int = 10) -> list[dict]:
    start, end = month_bounds(y, m)
    name = func.upper(func.trim(Expense.merchant))
    rows = db.execute(
        _base(func.max(Expense.merchant), func.count(), func.sum(Expense.amount))
        .where(Expense.occurred_at >= start, Expense.occurred_at < end, Expense.merchant != "")
        .group_by(name).order_by(func.sum(Expense.amount).desc()).limit(limit)
    ).all()
    peak = rows[0][2] if rows else 1
    return [{"name": n, "count": c, "amount": a, "pct": round(100 * a / peak, 1)} for n, c, a in rows]


# ---------- axis helpers ----------

def nice_ticks(max_value: int, count: int = 4) -> list[int]:
    """Clean y-axis ticks (1/2/5 x 10^k steps) from 0 to at least max_value."""
    if max_value <= 0:
        return [0]
    raw = max_value / count
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    top = math.ceil(max_value / step) * step
    return [int(round(i * step)) for i in range(int(round(top / step)) + 1)]


def compact_rupiah(v: int) -> str:
    """Axis/label style: 12,4 jt · 850 rb · 1,2 M (Indonesian abbreviations)."""
    for size, suffix in ((1_000_000_000, "M"), (1_000_000, "jt"), (1_000, "rb")):
        if abs(v) >= size:
            # Round half up (1,25 jt -> 1,3 jt), not Python's round-half-to-even.
            n = Decimal(v) / size
            n = n.quantize(Decimal("0.1") if abs(n) < 100 else Decimal("1"), rounding=ROUND_HALF_UP)
            txt = f"{n}".rstrip("0").rstrip(".") if "." in f"{n}" else f"{n}"
            return txt.replace(".", ",") + " " + suffix
    return str(v)
