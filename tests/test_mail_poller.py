from email.message import EmailMessage
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import config, mail_poller
from app.db import SessionLocal
from app.models import Expense, ProcessedEmail

FIX = Path(__file__).parent / "fixtures" / "emails"
GOOD_AUTH = ("mx.google.com; dkim=pass header.i=@bca.co.id header.s=s1 header.b=abc; "
             "spf=pass smtp.mailfrom=bca@bca.co.id; dmarc=pass (p=REJECT) header.from=bca.co.id")


def make_email(fixture, msg_id, sender="myBCA <bca@bca.co.id>", auth=GOOD_AUTH, html=True):
    text = (FIX / fixture).read_text()
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "family@example.com", "Transaction Notification myBCA"
    m["Message-ID"], m["Date"] = f"<{msg_id}@bca.co.id>", "Fri, 28 Nov 2026 11:20:10 +0700"
    if auth:
        m["Authentication-Results"] = auth
    m.set_content("This email requires an HTML viewer.")  # BCA-style: real content only in HTML
    if html:
        rows = "".join(f"<tr><td>{l.split(chr(9) + ':' + chr(9))[0]}</td><td>:</td>"
                       f"<td>{l.split(chr(9) + ':' + chr(9))[1]}</td></tr>" if "\t:\t" in l else f"<p>{l}</p>"
                       for l in text.splitlines())
        m.add_alternative(f"<html><body><table>{rows}</table></body></html>", subtype="html")
    return m.as_bytes()


class FakeIMAP:
    """Minimal stand-in for imaplib.IMAP4_SSL backed by a dict of uid -> raw message."""
    mailbox: dict = {}
    password = "app-pass"
    fetched_with: list = []

    def __init__(self, host, timeout=None):
        self.selected = None

    def login(self, user, pw):
        if pw != self.password:
            raise mail_poller.imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/Semua Email"']

    def select(self, folder, readonly=False):
        assert readonly, "must open the mailbox read-only"
        self.selected = folder
        return "OK", [b"3"]

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            assert self.selected == '"[Gmail]/Semua Email"'
            assert args[1:] == ("FROM", '"bca@bca.co.id"', "SINCE", "25-Nov-2026")
            return "OK", [b" ".join(str(u).encode() for u in self.mailbox)]
        if cmd == "FETCH":
            FakeIMAP.fetched_with.append(args[1])
            raw = self.mailbox[int(args[0])]
            if "HEADER.FIELDS" in args[1]:
                import email as _e
                mid = _e.message_from_bytes(raw).get("Message-ID", "")
                return "OK", [(b"1 (UID 1 BODY[HEADER] {50}", f"Message-ID: {mid}\r\n\r\n".encode()), b")"]
            return "OK", [(b"1 (UID 1 BODY[] {100}", raw), b")"]
        raise AssertionError(cmd)

    def logout(self):
        pass


@pytest.fixture()
def imap(monkeypatch, client):
    monkeypatch.setattr(config, "IMAP_USER", "family@example.com")
    monkeypatch.setattr(config, "IMAP_PASSWORD", "app-pass")
    monkeypatch.setattr(mail_poller.imaplib, "IMAP4_SSL", FakeIMAP)
    FakeIMAP.fetched_with = []
    FakeIMAP.mailbox = {
        1: make_email("mybca_transfer_va.txt", "a1"),
        2: make_email("mybca_qris.txt", "a2"),
        3: make_email("mybca_transfer_other_bank.txt", "a3"),
    }
    return FakeIMAP


def statuses():
    with SessionLocal() as s:
        return {p.message_id: p.status for p in s.scalars(select(ProcessedEmail))}


def expense_count():
    with SessionLocal() as s:
        return s.scalar(select(func.count()).select_from(Expense))


def test_poll_imports_all_and_is_read_only(imap):
    counts = mail_poller.poll_once()
    assert counts == {"imported": 3} and expense_count() == 3
    assert all(f.startswith("(BODY.PEEK[") for f in imap.fetched_with)  # never marks emails as read
    with SessionLocal() as s:
        e = s.scalar(select(Expense).where(Expense.merchant == "HOUSEHOLD HELPER"))
        assert e.amount == 7_302_500 and e.source == "email" and e.email_kind == "transfer"


def test_second_poll_does_nothing(imap):
    mail_poller.poll_once()
    assert mail_poller.poll_once() == {"seen": 3} and expense_count() == 3


def test_same_transaction_in_two_emails_recorded_once(imap):
    imap.mailbox[4] = make_email("mybca_qris.txt", "resent-copy")
    mail_poller.poll_once()
    assert expense_count() == 3 and statuses()["<resent-copy@bca.co.id>"] == "duplicate"


def test_spoofed_sender_rejected(imap):
    imap.mailbox = {
        1: make_email("mybca_qris.txt", "fake1", auth="mx.google.com; dkim=fail header.i=@bca.co.id; dmarc=fail header.from=bca.co.id"),
        2: make_email("mybca_qris.txt", "fake2", auth=None),
        3: make_email("mybca_qris.txt", "fake3", auth="mx.google.com; dkim=pass header.i=@evil-bca.co.id; dmarc=pass header.from=evil-bca.co.id"),
        4: make_email("mybca_qris.txt", "other", sender="promo@bca.co.id"),
    }
    mail_poller.poll_once()
    st = statuses()
    assert expense_count() == 0
    assert [st[f"<fake{i}@bca.co.id>"] for i in (1, 2, 3)] == ["rejected"] * 3
    assert st["<other@bca.co.id>"] == "skipped"


def test_auth_check_can_be_disabled(imap, monkeypatch):
    monkeypatch.setattr(config, "REQUIRE_EMAIL_AUTH", False)
    imap.mailbox = {1: make_email("mybca_qris.txt", "noauth", auth=None)}
    mail_poller.poll_once()
    assert expense_count() == 1


def test_non_transaction_bca_email_skipped(imap):
    m = EmailMessage()
    m["From"], m["Message-ID"], m["Authentication-Results"] = "bca@bca.co.id", "<promo@bca.co.id>", GOOD_AUTH
    m.set_content("Nikmati promo cashback 50% dengan myBCA!")
    imap.mailbox = {1: m.as_bytes()}
    mail_poller.poll_once()
    assert statuses()["<promo@bca.co.id>"] == "skipped" and expense_count() == 0


def test_bad_password_reports_friendly_error(imap, monkeypatch):
    monkeypatch.setattr(config, "IMAP_PASSWORD", "wrong")
    assert mail_poller.poll_once() == {}
    assert "app password" in mail_poller.status["last_error"]


def test_not_configured(monkeypatch, client):
    monkeypatch.setattr(config, "IMAP_USER", "")
    assert not mail_poller.is_configured() and mail_poller.poll_once() == {}


def test_email_page_and_check_now(imap, authed):
    page = authed.get("/settings/email").text
    assert "family@example.com" in page and "bca@bca.co.id" in page
    r = authed.post("/settings/email/check")
    assert "3 new expense(s) recorded" in r.text
    assert "imported" in r.text and "VaultAutoMuseum" in r.text  # log shows processed emails


def test_email_page_unconfigured(authed, monkeypatch):
    monkeypatch.setattr(config, "IMAP_USER", "")
    assert "Not connected yet" in authed.get("/settings/email").text


def test_skipped_emails_are_retried(imap, authed):
    imap.mailbox = {1: make_email("mybca_qris.txt", "later-fixed")}
    from app.models import ProcessedEmail as PE
    with SessionLocal() as s:  # simulate an older version having skipped it
        s.add(PE(message_id="<later-fixed@bca.co.id>", status="skipped", detail="not a myBCA transaction email"))
        s.commit()
    assert mail_poller.poll_once() == {"seen": 1} and expense_count() == 0
    r = authed.post("/settings/email/retry")
    assert "1 new expense(s) recorded" in r.text and expense_count() == 1
    assert statuses()["<later-fixed@bca.co.id>"] == "imported"


def test_diagnose_tool_masks_and_reports(imap, capsys):
    from app import diagnose
    diagnose.main(1)
    out = capsys.readouterr().out
    assert "matching emails=3" in out and "RESULT: OK" in out and "authentic: True" in out
    assert "20261125CENAIDJA00000000003" not in out  # long numbers masked


def test_diagnose_errors_mode_picks_failed_emails(imap, capsys):
    from app import diagnose
    from app.models import ProcessedEmail as PE
    with SessionLocal() as s:
        s.add(PE(message_id="<a2@bca.co.id>", status="error", detail="ValueError: empty amount")); s.commit()
    diagnose.main(3, only_failed=True)
    out = capsys.readouterr().out
    assert "failed/skipped emails on record: 1" in out and out.count("Subject:") == 1
    assert all(f.startswith("(BODY.PEEK[") for f in imap.fetched_with)
