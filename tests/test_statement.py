import io
from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Expense
from app.statement import StatementError, parse_statement
from tests.statement_pdf import SAMPLE_DEBITS, SAMPLE_PAGES, SAMPLE_SUMMARY, make_statement


@pytest.fixture()
def pdf(tmp_path):
    return make_statement(tmp_path / "nov.pdf", SAMPLE_PAGES, summary=SAMPLE_SUMMARY)


def rows_by_merchant(st):
    return {r.merchant: r for r in st.rows}


def test_parses_every_row_type_and_checksum(pdf):
    st = parse_statement(pdf)
    assert (st.year, st.month, st.account_tail) == (2026, 11, "0001")
    assert st.checksum_ok and st.debit_count == len(SAMPLE_DEBITS) and st.debit_total == sum(SAMPLE_DEBITS)
    assert st.credit_count == 1
    r = rows_by_merchant(st)
    assert r["TOKOPEDIA"].kind == "va_payment" and r["TOKOPEDIA"].amount == 110_300
    assert r["HOUSEHOLD HELPER"].amount == 7_302_500 and "Rp 2.500 fee" in r["HOUSEHOLD HELPER"].description
    assert r["THAI STREE"].kind == "qris" and r["THAI STREE"].date == "2026-11-02"
    assert r["ATM cash withdrawal"].kind == "atm" and not r["ATM cash withdrawal"].selected
    assert r["BCA account admin fee"].kind == "fee"
    assert r["SOME LANDLORD"].date == "2026-11-03" and r["SOME LANDLORD"].description == "Nov rent"
    assert r["SUSHIRO MOI"].kind == "card"
    assert r["BCA Flazz top-up"].kind == "topup"
    assert r["0210 HERO"].date == "2026-11-06"                        # TGL date, trailing comma cleaned
    assert r["RS BRAWIJAYA ANTAS"].kind == "card"
    assert r["Keir Ta"].amount == 856_500                             # interbank transfer + 6,500 fee
    assert "SOMEONE PAYING US" not in r                               # credits ignored
    assert len({x.external_ref for x in st.rows}) == len(st.rows)


def test_checksum_mismatch_detected(tmp_path):
    st = parse_statement(make_statement(tmp_path / "x.pdf", SAMPLE_PAGES, summary=("1.00", 1)))
    assert not st.checksum_ok


def test_password_protected(tmp_path):
    p = make_statement(tmp_path / "locked.pdf", SAMPLE_PAGES, summary=SAMPLE_SUMMARY, password="010190")
    with pytest.raises(StatementError, match="password"):
        parse_statement(p)
    with pytest.raises(StatementError, match="password"):
        parse_statement(p, "wrong")
    assert parse_statement(p, "010190").checksum_ok


def test_not_a_statement(tmp_path):
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(tmp_path / "other.pdf")); c.drawString(100, 700, "Hello"); c.save()
    with pytest.raises(StatementError, match="BCA account statement"):
        parse_statement(tmp_path / "other.pdf")


# ---------- upload -> review -> import ----------

def upload(authed, path, password=""):
    with open(path, "rb") as f:
        return authed.post("/settings/statement", files={"file": ("nov.pdf", f, "application/pdf")},
                           data={"password": password})


def count():
    with SessionLocal() as s:
        return s.scalar(select(func.count()).select_from(Expense))


def test_review_unticks_already_recorded_and_imports_rest(authed, pdf):
    with SessionLocal() as s:   # what the email import already recorded
        s.add(Expense(occurred_at=datetime(2026, 11, 28, 15, 29), amount=224_000, merchant="VaultAutoMuseum",
                      source="email", external_ref="bca:1"))
        s.add(Expense(occurred_at=datetime(2026, 11, 2, 10, 31), amount=7_302_500, merchant="HOUSEHOLD HELPER",
                      source="email", external_ref="bca:2"))
        s.commit()
    from app.models import Category
    with SessionLocal() as s:
        dining = s.scalar(select(Category.id).where(Category.name == "Dining & Food Delivery"))
    authed.post("/settings/rules/add", data={"pattern": "SUSHIRO", "category_id": dining})
    r = upload(authed, pdf)
    assert r.status_code == 200 and "/settings/statement/review/" in str(r.url)
    html = r.text
    assert "matching the bank&#39;s own total" in html or "matching the bank's own total" in html
    assert "already recorded" in html and "VaultAutoMuseum (28 Nov)" in html
    assert "2</strong> already recorded" in html and "1</strong> ATM withdrawal" in html

    import re
    ticked = re.findall(r'name="rows" value="(\d+)" checked', html)
    token = str(r.url).rsplit("/", 1)[-1]
    before = count()
    r2 = authed.post(f"/settings/statement/review/{token}", data={"rows": ticked})
    assert "Imported 9 expense(s)" in r2.text and count() == before + 9
    with SessionLocal() as s:
        e = s.scalar(select(Expense).where(Expense.merchant == "SUSHIRO MOI"))
        assert e.source == "statement" and e.email_kind == "card" and e.amount == 107_415
        assert e.category_id == dining                                   # rules run on imported rows
        assert s.scalar(select(func.count()).select_from(Expense).where(Expense.merchant == "ATM cash withdrawal")) == 0
    assert "—" in authed.get("/?month=2026-11").text   # no time shown for statement rows

    # Importing the same statement again adds nothing.
    r3 = upload(authed, pdf)
    assert "0</strong> new and ticked" in r3.text and "imported from a statement before" in r3.text


def test_upload_errors(authed, tmp_path):
    bad = tmp_path / "x.pdf"; bad.write_bytes(b"not a pdf")
    assert "choose the statement PDF" in upload(authed, bad).text
    locked = make_statement(tmp_path / "l.pdf", SAMPLE_PAGES, summary=SAMPLE_SUMMARY, password="pw")
    assert "needs a password" in upload(authed, locked).text
    assert "/review/" in str(upload(authed, locked, "pw").url)


def test_review_token_is_validated(authed):
    assert authed.get("/settings/statement/review/..%2F..%2Fetc").status_code == 404
    assert authed.get("/settings/statement/review/" + "0" * 32).status_code == 404
