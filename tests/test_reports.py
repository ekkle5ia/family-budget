from datetime import date, datetime

import pytest
from sqlalchemy import select

from app import reports as r
from app.db import SessionLocal
from app.models import Category, Expense


def cat(s, name):
    return s.scalar(select(Category).where(Category.name == name))


@pytest.fixture()
def data(client):
    with SessionLocal() as s:
        g, d, t = cat(s, "Groceries"), cat(s, "Dining & Food Delivery"), cat(s, "Transfers")
        rows = [
            (datetime(2026, 10, 3, 10), 100_000, "SUPERINDO", g),
            (datetime(2026, 10, 20, 10), 300_000, "SUPERINDO", g),   # after day 10: outside same-days window
            (datetime(2026, 10, 5, 12), 50_000, "GRABFOOD", d),
            (datetime(2026, 11, 2, 10), 250_000, "Superindo ", g),   # merchant case/space variants group together
            (datetime(2026, 11, 8, 12), 20_000, "GRABFOOD", d),
            (datetime(2026, 11, 9, 9), 500_000, "OVO", t),
            (datetime(2026, 6, 1, 9), 70_000, "SUPERINDO", g),
        ]
        s.add_all(Expense(occurred_at=w, amount=a, merchant=m, category_id=c.id) for w, a, m, c in rows)
        cat(s, "Transfers").exclude_from_totals = True     # top-ups excluded from every report
        s.commit()


def test_monthly_totals(data):
    with SessionLocal() as s:
        months = r.monthly_totals(s, 2026, 11, 12)
    assert len(months) == 12 and months[-1]["key"] == "2026-11" and months[0]["key"] == "2025-12"
    by = {m["key"]: m["total"] for m in months}
    assert by["2026-11"] == 270_000 and by["2026-10"] == 450_000 and by["2026-06"] == 70_000


def test_comparison_uses_same_days_for_current_month(data):
    with SessionLocal() as s:
        cmp = r.month_comparison(s, 2026, 11, today=date(2026, 11, 10))
    assert cmp["partial"] and cmp["period"] == "1–10 Nov vs 1–10 Oct"
    assert (cmp["now"], cmp["before"]) == (270_000, 150_000)
    rows = {x["name"]: x for x in cmp["rows"]}
    assert rows["Groceries"]["delta"] == 150_000 and rows["Groceries"]["pct"] == 150
    assert rows["Dining & Food Delivery"]["delta"] == -30_000
    assert "Transfers" not in rows
    assert rows["Groceries"]["width"] == 49  # biggest change spans the half-row (minus the zero line)


def test_comparison_full_month_when_past(data):
    with SessionLocal() as s:
        cmp = r.month_comparison(s, 2026, 11, today=date(2026, 12, 15))
    assert not cmp["partial"] and cmp["before"] == 450_000


def test_category_trends_and_top_merchants(data):
    with SessionLocal() as s:
        trends = r.category_trends(s, 2026, 11, 6)
        top = r.top_merchants(s, 2026, 11)
    g = next(c for c in trends if c["name"] == "Groceries")
    assert [x["amount"] for x in g["series"]] == [70_000, 0, 0, 0, 400_000, 250_000]
    assert g["current"] == 250_000 and g["series"][4]["pct"] == 100
    assert trends[0]["name"] == "Groceries"  # ranked by this month
    assert top[0]["amount"] == 250_000 and top[0]["count"] == 1
    assert all(m["name"] != "OVO" for m in top)  # excluded category


@pytest.mark.parametrize("mx,expected", [(0, [0]), (270_000, [0, 100_000, 200_000, 300_000]),
                                         (12_415_800, [0, 5_000_000, 10_000_000, 15_000_000])])
def test_nice_ticks(mx, expected):
    assert r.nice_ticks(mx) == expected


@pytest.mark.parametrize("v,txt", [(12_415_800, "12,4 jt"), (850_000, "850 rb"), (2_000_000, "2 jt"),
                                   (1_250_000_000, "1,3 M"), (900, "900")])
def test_compact(v, txt):
    assert r.compact_rupiah(v) == txt


def test_reports_page_renders(authed, data):
    page = authed.get("/reports?month=2026-11").text
    for text in ("Monthly spending", "Category trends", "What changed", "Top merchants", "Show as table", "Superindo"):
        assert text in page
    assert authed.get("/reports?month=bad").status_code == 200
    assert "No expenses this month" in authed.get("/reports?month=2020-01").text
