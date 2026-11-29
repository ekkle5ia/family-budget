from datetime import datetime

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Category, Expense, Rule
from app.rules import find_category, ordered_rules


def cid(name):
    with SessionLocal() as s:
        return s.scalar(select(Category.id).where(Category.name == name))


def add(merchant, cat=None, locked=False, day=1):
    with SessionLocal() as s:
        e = Expense(occurred_at=datetime(2026, 11, day, 9), amount=10_000, merchant=merchant,
                    category_id=cat, category_locked=locked)
        s.add(e); s.commit()
        return e.id


def get(eid):
    with SessionLocal() as s:
        return s.get(Expense, eid)


def test_bulk_moves_selected_and_remembers(authed):
    a, b = add("Kopi Kenangan"), add("HOUSEHOLD HELPER")
    other = add("Kopi Kenangan", day=2)                      # not selected, same merchant
    hand = add("Kopi Kenangan", cat=cid("Groceries"), locked=True, day=3)  # hand-picked: must stay
    r = authed.post("/expenses/bulk", data={"ids": [a, b], "category_id": cid("Household"),
                                            "remember": "1", "month": "2026-11"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?month=2026-11"
    assert get(a).category_id == get(b).category_id == cid("Household") and get(a).category_locked
    assert get(other).category_id == cid("Household")         # followed the new rule
    assert get(hand).category_id == cid("Groceries")
    page = authed.get("/?month=2026-11").text
    assert "2 expense(s) moved to Household. 2 merchant rule(s) saved; 1 other expense(s) updated." in page


def test_bulk_without_remember_creates_no_rules(authed):
    with SessionLocal() as s:
        before = len(ordered_rules(s, enabled_only=False))
    a = add("Toko Baru")
    authed.post("/expenses/bulk", data={"ids": [a], "category_id": cid("Shopping")})
    with SessionLocal() as s:
        assert len(ordered_rules(s, enabled_only=False)) == before
    assert get(a).category_id == cid("Shopping")


def test_remembered_rule_beats_broader_rule(authed):
    """'GRAB' is a starter rule (Transport). A remembered specific merchant must win over it."""
    a = add("GRAB ride school run")
    authed.post("/expenses/bulk", data={"ids": [a], "category_id": cid("Kids"), "remember": "1"})
    with SessionLocal() as s:
        rules = ordered_rules(s)
        assert rules[0].pattern == "GRAB RIDE SCHOOL RUN"
        assert find_category("GRAB RIDE SCHOOL RUN", rules) == cid("Kids")
        assert find_category("GRAB other", rules) == cid("Transport")


def test_bulk_requires_category(authed):
    a = add("Something")
    r = authed.post("/expenses/bulk", data={"ids": [a], "category_id": 99999})
    assert "Pick a category first" in r.text and get(a).category_id is None


def test_single_form_remember_default_ticked_and_applies(authed):
    assert 'name="remember" value="1" checked' in authed.get("/expenses/new").text
    first = add("Bakso Pak Kumis")
    later = add("Bakso Pak Kumis", day=5)
    r = authed.post("/expenses/save", data={"expense_id": str(first), "occurred_at": "2026-11-01T09:00",
                                            "amount": "10000", "merchant": "Bakso Pak Kumis",
                                            "category_id": str(cid("Dining & Food Delivery")), "remember": "1"})
    assert get(later).category_id == cid("Dining & Food Delivery")
    assert "will always go to Dining &amp; Food Delivery; 1 other expense(s) updated." in r.text


def test_ledger_has_selection_controls(authed):
    add("Anything")
    page = authed.get("/?month=2026-11").text
    assert 'id="select-toggle"' in page and 'name="ids"' in page and 'id="bulkbar"' in page
