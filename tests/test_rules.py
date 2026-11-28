from sqlalchemy import select

from app.db import SessionLocal
from app.models import Category, Expense, Rule
from app.rules import find_category, normalize, rule_matches


def cat_id(name):
    with SessionLocal() as s:
        return s.scalar(select(Category.id).where(Category.name == name))


def expenses():
    with SessionLocal() as s:
        return {e.merchant: e for e in s.scalars(select(Expense))}


def test_match_types():
    r = Rule(pattern="indomaret", match_type="contains")
    assert rule_matches(r, "INDOMARET POINT KEMANG") and rule_matches(r, "  indomaret ")
    r.match_type = "starts_with"
    assert rule_matches(r, "Indomaret Point") and not rule_matches(r, "PT Indomaret")
    r.match_type = "exact"
    assert rule_matches(r, "INDOMARET") and not rule_matches(r, "INDOMARET POINT")
    assert normalize("  a   b ") == "A B"


def test_first_match_wins():
    rules = [Rule(pattern="GRABFOOD", category_id=1), Rule(pattern="GRAB", category_id=2)]
    assert find_category("GRABFOOD-Bakmi", rules) == 1
    assert find_category("GRAB* RIDE", rules) == 2
    assert find_category("Superindo", rules) is None


def test_seeded_rules_categorise_sample_merchants(authed):
    """Merchants from the real BCA samples get sensible categories from the starter rules."""
    authed.post("/expenses/save", data={"occurred_at": "2026-11-28T11:20", "amount": "500000",
                                        "merchant": "PT VISIONET INTERNASIONAL / OVO"})
    authed.post("/expenses/save", data={"occurred_at": "2026-11-28T12:00", "amount": "45000",
                                        "merchant": "GRABFOOD Bakmi"})
    ex = expenses()
    assert ex["PT VISIONET INTERNASIONAL / OVO"].category_id == cat_id("Transfers")
    assert ex["GRABFOOD Bakmi"].category_id == cat_id("Dining & Food Delivery")
    assert not ex["GRABFOOD Bakmi"].category_locked  # set by a rule, not by hand


def test_add_rule_applies_to_existing_but_not_hand_picked(authed):
    authed.post("/expenses/save", data={"occurred_at": "2026-11-28T15:29", "amount": "224000",
                                        "merchant": "VaultAutoMuseum"})
    authed.post("/expenses/save", data={"occurred_at": "2026-11-27T10:00", "amount": "100000",
                                        "merchant": "VaultAutoMuseum Shop", "category_id": str(cat_id("Kids"))})
    page = authed.get("/settings/rules").text
    assert "VaultAutoMuseum" in page and "Needs a rule" in page

    r = authed.post("/settings/rules/add", data={"pattern": "vaultauto", "match_type": "contains",
                                                 "category_id": cat_id("Entertainment"), "apply_now": "1"})
    assert "Re-categorised 1 existing expense" in r.text
    ex = expenses()
    assert ex["VaultAutoMuseum"].category_id == cat_id("Entertainment")
    assert ex["VaultAutoMuseum Shop"].category_id == cat_id("Kids")  # hand-picked is preserved


def test_remember_checkbox_creates_rule(authed):
    authed.post("/expenses/save", data={"occurred_at": "2026-11-28T09:00", "amount": "30000",
                                        "merchant": "Kopi Kenangan", "category_id": str(cat_id("Dining & Food Delivery")),
                                        "remember": "1"})
    with SessionLocal() as s:
        rule = s.scalar(select(Rule).where(Rule.pattern == "KOPI KENANGAN"))
        assert rule and rule.category_id == cat_id("Dining & Food Delivery")
    # A later expense with no category picked is auto-categorised.
    authed.post("/expenses/save", data={"occurred_at": "2026-11-29T09:00", "amount": "28000",
                                        "merchant": "KOPI KENANGAN Senayan"})
    assert expenses()["KOPI KENANGAN Senayan"].category_id == cat_id("Dining & Food Delivery")


def test_move_toggle_delete(authed):
    with SessionLocal() as s:
        first, second = s.scalars(select(Rule).order_by(Rule.position).limit(2)).all()
    authed.post(f"/settings/rules/{second.id}/move", data={"direction": "up"})
    with SessionLocal() as s:
        assert s.scalars(select(Rule).order_by(Rule.position)).first().id == second.id
        positions = [r.position for r in s.scalars(select(Rule))]
        assert len(positions) == len(set(positions))

    authed.post(f"/settings/rules/{first.id}/toggle")
    with SessionLocal() as s:
        assert not s.get(Rule, first.id).enabled
    authed.post(f"/settings/rules/{first.id}/delete")
    with SessionLocal() as s:
        assert s.get(Rule, first.id) is None


def test_rule_tester(authed):
    page = authed.get("/settings/rules?test=Indomaret Kemang").text
    assert "<strong>Groceries</strong>" in page


def test_invalid_rule_rejected(authed):
    r = authed.post("/settings/rules/add", data={"pattern": "   ", "category_id": cat_id("Kids")})
    assert "can&#39;t be empty" in r.text or "can't be empty" in r.text


def test_exclude_from_totals(authed):
    authed.post("/expenses/save", data={"occurred_at": "2026-11-28T11:20", "amount": "500000",
                                        "merchant": "PT VISIONET INTERNASIONAL / OVO"})
    authed.post("/expenses/save", data={"occurred_at": "2026-11-28T12:00", "amount": "75000", "merchant": "Superindo"})
    assert '<span class="amt">575.000</span>' in authed.get("/?month=2026-11").text
    tid = cat_id("Transfers")
    authed.post(f"/settings/categories/{tid}/update", data={"name": "Transfers", "color": "#546e7a",
                                                           "exclude_from_totals": "1"})
    page = authed.get("/?month=2026-11").text
    assert '<span class="amt">75.000</span>' in page and "not in total" in page


def test_category_add_duplicate_and_archive(authed):
    authed.post("/settings/categories/add", data={"name": "Pets", "color": "#123456"})
    r = authed.post("/settings/categories/add", data={"name": "Pets", "color": "#123456"})
    assert "already exists" in r.text
    pid = cat_id("Pets")
    authed.post(f"/settings/categories/{pid}/update", data={"name": "Pets", "color": "#123456", "archived": "1"})
    assert ">Pets<" not in authed.get("/expenses/new").text


def test_migration_adds_missing_column(client):
    """Simulate a Step-2 database without the new column and check init_db upgrades it."""
    from sqlalchemy import inspect, text

    from app.db import engine, init_db
    with engine.begin() as c:
        c.execute(text("ALTER TABLE categories DROP COLUMN exclude_from_totals"))
    init_db()
    assert "exclude_from_totals" in {c["name"] for c in inspect(engine).get_columns("categories")}


def test_match_count_credits_winning_rule_only(authed):
    authed.post("/expenses/save", data={"occurred_at": "2026-11-26T12:40", "amount": "62000",
                                        "merchant": "GRABFOOD Bakmi GM"})
    import re
    page = authed.get("/settings/rules").text
    hits = dict(re.findall(r'<span class="pat">([^<]+)</span>.*?<span class="hits">(\d+)</span>', page, re.S))
    assert hits["GRABFOOD"] == "1" and hits["GRAB"] == "0"
