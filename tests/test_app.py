def test_requires_login(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_wrong_password(client):
    assert client.post("/login", data={"password": "nope"}).status_code == 401


def test_open_redirect_blocked(client):
    r = client.post("/login", data={"password": "test-pass", "next": "//evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_default_categories_seeded(authed):
    r = authed.get("/expenses/new")
    assert "Groceries" in r.text and "Dining &amp; Food Delivery" in r.text


def test_add_edit_delete_expense(authed):
    r = authed.post("/expenses/save", data={
        "occurred_at": "2026-11-28T12:30", "amount": "75.500", "merchant": "Indomaret", "category_id": "1",
    }, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?month=2026-11"

    page = authed.get("/?month=2026-11").text
    assert "Indomaret" in page and '<span class="amt">75.500</span>' in page

    from app.db import SessionLocal
    from app.models import Expense
    with SessionLocal() as s:
        e = s.query(Expense).one()
        assert e.amount == 75500 and e.source == "manual" and e.category_locked

    authed.post("/expenses/save", data={"expense_id": str(e.id), "occurred_at": "2026-11-28T12:30",
                                        "amount": "80000", "merchant": "Indomaret Point"})
    assert '<span class="amt">80.000</span>' in authed.get("/?month=2026-11").text

    authed.post(f"/expenses/{e.id}/delete")
    assert "No expenses recorded" in authed.get("/?month=2026-11").text


def test_invalid_amount(authed):
    r = authed.post("/expenses/save", data={"occurred_at": "2026-11-28T12:30", "amount": "abc"})
    assert r.status_code == 400 and "valid amount" in r.text


def test_month_filter_and_uncategorised(authed):
    authed.post("/expenses/save", data={"occurred_at": "2026-10-05T09:00", "amount": "10000", "merchant": "Oct shop"})
    authed.post("/expenses/save", data={"occurred_at": "2026-11-05T09:00", "amount": "20000", "merchant": "Nov shop"})
    nov = authed.get("/?month=2026-11&category=0").text
    assert "Nov shop" in nov and "Oct shop" not in nov


def test_small_categories_group_expands_to_real_categories(authed):
    """With more than 6 categories the legend folds the tail, but every folded category stays reachable."""
    from app.db import SessionLocal
    from app.models import Category
    with SessionLocal() as s:
        cats = [c.id for c in s.query(Category).order_by(Category.id).limit(8)]
    for i, cid in enumerate(cats):
        authed.post("/expenses/save", data={"occurred_at": "2026-11-0%dT09:00" % (i + 1),
                                            "amount": str((10 - i) * 10000), "merchant": f"M{i}",
                                            "category_id": str(cid)})
    page = authed.get("/?month=2026-11").text
    assert "+ 3 smaller categories" in page and "Other (" not in page
    for cid in cats:
        assert f"category={cid}" in page   # each category, including folded ones, links to its filter
