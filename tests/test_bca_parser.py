from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.bca_parser import NotATransaction, extract_fields, html_to_text, parse_mybca_email

FIX = Path(__file__).parent / "fixtures" / "emails"


def load(name):
    return (FIX / name).read_text()


def as_html(text: str) -> str:
    """Wrap a text sample the way an HTML notification would arrive: one <tr> per "Label : Value" line."""
    rows = []
    for line in text.splitlines():
        if "\t:\t" in line:
            label, value = line.split("\t:\t", 1)
            rows.append(f"<tr><td>{label.strip()}</td><td>:</td><td>{value}</td></tr>")
        else:
            rows.append(f"<p>{line}</p>")
    return ("<html><head><style>td{color:red}</style></head><body><table>"
            + "".join(rows) + "</table></body></html>")


EXPECTED = {
    "mybca_qris.txt": dict(kind="qris", merchant="VaultAutoMuseum", amount=224_000,
                           occurred_at=datetime(2026, 11, 28, 15, 29, 57),
                           reference="9527120261128152954000QRS0000000002",
                           description="JAKARTA SELAT, 12410, ID"),
    "mybca_transfer_va.txt": dict(kind="va_payment", merchant="PT VISIONET INTERNASIONAL / OVO", amount=500_000,
                                  occurred_at=datetime(2026, 11, 28, 11, 20, 8),
                                  reference="9527120261128112008000TVA0000000001", description=""),
    "mybca_transfer_other_bank.txt": dict(kind="transfer", merchant="HOUSEHOLD HELPER", amount=7_302_500,
                                          occurred_at=datetime(2026, 11, 25, 10, 31, 54),
                                          reference="20261125CENAIDJA00000000003",
                                          description="Nov gaji · incl. Rp 2.500 fee · Transfer to BANK BRI via BI FAST"),
}


@pytest.mark.parametrize("name", EXPECTED)
@pytest.mark.parametrize("html", [False, True], ids=["text", "html"])
def test_parses_real_samples(name, html):
    body = load(name)
    p = parse_mybca_email(as_html(body) if html else body, is_html=html)
    for field, value in EXPECTED[name].items():
        assert getattr(p, field) == value, field


def test_indented_beneficiary_fields_extracted():
    f = extract_fields(load("mybca_transfer_other_bank.txt"))
    assert f["beneficiary name"] == "HOUSEHOLD HELPER" and f["fee"] == "IDR 2,500.00"
    assert f["transaction date"] == "25 Nov 2026 10:31:54"  # colons inside the value survive


def test_html_to_text_drops_styles_and_joins_cells():
    t = html_to_text("<style>x{}</style><table><tr><td>Status</td><td>:</td><td>Successful</td></tr></table>")
    assert t == "Status\t:\tSuccessful"


def test_failed_transaction_skipped():
    body = load("mybca_qris.txt").replace("Status\t:\tSuccessful", "Status\t:\tFailed")
    with pytest.raises(NotATransaction, match="failed"):
        parse_mybca_email(body)


@pytest.mark.parametrize("body", [
    "Hi, your Tokopedia order has shipped.",
    # KlikBCA Bisnis emails (company account) must not be picked up.
    "Terima kasih Anda telah menggunakan fasilitas KlikBCA Bisnis.\n| Nominal | : | Rp 2,000,000.00 |",
])
def test_non_mybca_emails_rejected(body):
    with pytest.raises(NotATransaction):
        parse_mybca_email(body)


def test_missing_reference_rejected():
    body = "\n".join(l for l in load("mybca_qris.txt").splitlines() if not l.startswith("Reference"))
    with pytest.raises(NotATransaction, match="reference"):
        parse_mybca_email(body)


# ---------- ingest + paste page ----------

def test_paste_import_records_once_and_categorises(authed):
    from app.db import SessionLocal
    from app.models import Expense

    r = authed.post("/settings/import", data={"body": load("mybca_transfer_va.txt")})
    assert "Expense recorded" in r.text and "Rp 500.000" in r.text and "Transfers" in r.text  # starter VISIONET rule
    r = authed.post("/settings/import", data={"body": load("mybca_transfer_va.txt")})
    assert "Already recorded" in r.text
    with SessionLocal() as s:
        assert s.scalar(select(func.count()).select_from(Expense)) == 1
        e = s.scalar(select(Expense))
        assert e.source == "email" and e.email_kind == "va_payment"

    page = authed.get("/?month=2026-11").text
    assert "BCA" in page and "PT VISIONET" in page


def test_paste_import_html_and_error(authed):
    r = authed.post("/settings/import", data={"body": as_html(load("mybca_qris.txt"))})
    assert "Expense recorded" in r.text and "VaultAutoMuseum" in r.text
    r = authed.post("/settings/import", data={"body": "random text"})
    assert "Couldn" in r.text and "not a myBCA" in r.text


def test_fields_alone_identify_a_transaction():
    """Sender + DKIM already prove it's BCA; reference no. + date are enough even without the phrase."""
    p = parse_mybca_email(load("mybca_qris.txt").replace("through myBCA", "through somewhere"))
    assert p.amount == 224_000


@pytest.mark.parametrize("name", list(EXPECTED))
def test_real_world_html_formatting(name):
    """Bold/linked 'myBCA', &nbsp; separators and label/colon/value in separate cells, as HTML emails do."""
    rows = []
    for line in load(name).splitlines():
        if "\t:\t" in line:
            label, value = line.split("\t:\t", 1)
            rows.append(f"<tr><td style='width:40%'>{label.strip()}</td><td>&nbsp;:&nbsp;</td><td><b>{value}</b></td></tr>")
        elif "through myBCA" in line:
            rows.append('<tr><td colspan="3">You just made a transaction<br>through&nbsp;<b><a href="#">myBCA</a></b>.</td></tr>')
        else:
            rows.append(f"<tr><td colspan='3'><span>{line}</span></td></tr>")
    html = "<html><body><table>" + "".join(rows) + "</table></body></html>"
    p = parse_mybca_email(html, is_html=True)
    for field, value in EXPECTED[name].items():
        assert getattr(p, field) == value, field
