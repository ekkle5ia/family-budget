from datetime import datetime

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Category, Expense, MerchantSuggestion
from app.rules import ordered_rules


def cid(name):
    with SessionLocal() as s:
        return s.scalar(select(Category.id).where(Category.name == name))


def add(merchant, amount=50_000):
    with SessionLocal() as s:
        s.add(Expense(occurred_at=datetime(2026, 11, 20, 9), amount=amount, merchant=merchant)); s.commit()


def suggest(merchant, cat, reason="Indonesian coffee chain", confidence="high"):
    with SessionLocal() as s:
        sg = MerchantSuggestion(merchant_key=merchant.upper(), merchant=merchant, category_id=cid(cat),
                                reason=reason, confidence=confidence, status="pending")
        s.add(sg); s.commit()
        return sg.id


def page(authed):
    return authed.get("/?month=2026-11").text


def test_panel_shows_sorted_with_preselected_category_and_row_hint(authed):
    add("Kopi Kenangan", 30_000); add("Kopi Kenangan", 35_000); add("Toko Besar", 900_000)
    suggest("Kopi Kenangan", "Dining & Food Delivery"); suggest("Toko Besar", "Shopping", "Department store", "medium")
    html = page(authed)
    assert "2 category suggestions" in html
    assert html.index("Toko Besar") < html.index("Kopi Kenangan")            # most money first
    assert "2 expenses, 65.000" in html and "medium confidence" in html
    assert f'<option value="{cid("Shopping")}" selected>' in html
    assert "AI: Dining &amp; Food Delivery" in html                            # hint on the ledger row


def test_accept_with_corrected_category_creates_top_rule_and_clears(authed):
    add("Kopi Kenangan"); sid = suggest("Kopi Kenangan", "Dining & Food Delivery")
    r = authed.post(f"/suggestions/{sid}/accept", data={"category_id": cid("Kids"), "month": "2026-11"})
    assert r.url.path == "/" and "month=2026-11" in str(r.url)
    assert "Kopi Kenangan&#34; → Kids. 1 expense(s) categorised" in r.text and "category suggestion" not in r.text
    with SessionLocal() as s:
        assert ordered_rules(s)[0].pattern == "KOPI KENANGAN" and ordered_rules(s)[0].category_id == cid("Kids")
        assert s.scalar(select(Expense)).category_id == cid("Kids")
        assert s.get(MerchantSuggestion, sid).status == "accepted"


def test_reject_hides_and_rule_elsewhere_hides(authed):
    add("Toko A"); add("Toko B")
    a = suggest("Toko A", "Shopping"); suggest("Toko B", "Shopping")
    authed.post(f"/suggestions/{a}/reject", data={"month": "2026-11"})
    html = page(authed)
    assert "1 category suggestion" in html and "Toko A" not in html.split("month-bar")[0]
    authed.post("/settings/rules/add", data={"pattern": "Toko B", "category_id": cid("Groceries"), "apply_now": "1"})
    assert "category suggestion" not in page(authed)


def test_more_than_three_are_folded(authed):
    for i in range(5):
        add(f"Shop {i}", 10_000 * (i + 1)); suggest(f"Shop {i}", "Shopping")
    html = page(authed)
    assert "5 category suggestions" in html and "Show 2 more" in html
