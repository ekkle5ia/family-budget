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
    "mybca_flazz_topup.txt": dict(kind="topup", merchant="BCA Flazz top-up", amount=200_000,
                                  occurred_at=datetime(2026, 12, 5, 20, 2, 56),
                                  reference="00000CAD-0000-4315-927D-000000000004", description=""),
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


# ---------- amount labels beyond the three original samples ----------

def _email(lines: str) -> str:
    head = "Hello FAMILY MEMBER,\nYou just made a transaction through myBCA.\n\nStatus\t:\tSuccessful\n" \
           "Transaction Date\t:\t01 Dec 2026 09:15:00\n"
    return head + lines + "Reference No.\t:\tTESTREF0000000001\n"


def test_bca_to_bca_transfer_amount_label_plus_fee():
    p = parse_mybca_email(_email("Transfer Type\t:\tTransfer to BCA Account\nBeneficiary Name\t:\tSOMEONE\n"
                                 "Transfer Amount\t:\tIDR 150,000.00\nFee\t:\tIDR 0.00\n"))
    assert (p.kind, p.amount, p.merchant) == ("transfer", 150_000, "SOMEONE")
    p = parse_mybca_email(_email("Transfer Type\t:\tTransfer to BANK MANDIRI\nBeneficiary Name\t:\tSOMEONE\n"
                                 "Transfer Amount\t:\tIDR 150,000.00\nTransfer Fee\t:\tIDR 2,500.00\n"))
    assert p.amount == 152_500 and "Rp 2.500 fee" in p.description


def test_bill_amount_ignores_admin_fee_and_prefers_total():
    p = parse_mybca_email(_email("Transfer Type\t:\tTransfer to BCA Virtual Account\nCompany/Product Name\t:\tPLN POSTPAID\n"
                                 "Admin Fee\t:\tIDR 2,500.00\nBill Amount\t:\tIDR 412,000.00\n"))
    assert (p.kind, p.amount) == ("va_payment", 412_000)
    p = parse_mybca_email(_email("Transfer Type\t:\tTransfer to BCA Virtual Account\nCompany/Product Name\t:\tPLN POSTPAID\n"
                                 "Bill Amount\t:\tIDR 412,000.00\nAdmin Fee\t:\tIDR 2,500.00\nTotal Bill\t:\tIDR 414,500.00\n"))
    assert p.amount == 414_500


def test_indonesian_nominal_label():
    p = parse_mybca_email(_email("Jenis Transfer\t:\tTransfer ke Rekening BCA\nBeneficiary Name\t:\tSOMEONE\n"
                                 "Nominal\t:\tRp 75.000,00\n"))
    assert p.amount == 75_000


def test_amount_on_its_own_line_uses_largest_figure():
    p = parse_mybca_email(_email("Transaction Type\t:\tQRIS Payment\nPayment to\t:\tWARUNG\n"
                                 "Total Payment\n<b>IDR 48,500.00</b>\nTip IDR 1,500.00\n"))
    assert p.amount == 48_500


def test_no_amount_gives_clear_reason():
    with pytest.raises(NotATransaction, match="no amount"):
        parse_mybca_email(_email("Transaction Type\t:\tQRIS Payment\nPayment to\t:\tWARUNG\n"))


def test_unknown_transaction_type_is_recorded_not_skipped():
    p = parse_mybca_email(_email("Transaction Type\tEWALLET\n".replace("\tEWALLET", "\t:\tGoPay Top Up")
                                 + "Customer Name\t:\tFAMILY MEMBER\nTop Up Amount\t:\tIDR 100,000.00\n"))
    assert (p.kind, p.amount, p.merchant) == ("other", 100_000, "GoPay Top Up")  # not the customer's own name
    p = parse_mybca_email(_email("Transaction Type\t:\tPLN Postpaid Payment\nBill Amount\t:\tIDR 412,000.00\n"))
    assert (p.kind, p.merchant, p.amount) == ("other", "PLN Postpaid Payment", 412_000)
