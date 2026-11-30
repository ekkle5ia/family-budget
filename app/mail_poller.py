"""Background job: read myBCA notification emails from Gmail over IMAP and record them as expenses.

Read-only: messages are fetched with BODY.PEEK so nothing is marked as read, moved or deleted.
"""
import email
import email.policy
import hashlib
import imaplib
import logging
import re
import threading
from datetime import datetime
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime

from sqlalchemy import select

from . import config
from .bca_parser import NotATransaction, parse_mybca_email
from .db import SessionLocal
from .ingest import record_parsed
from .models import ProcessedEmail

log = logging.getLogger("mail_poller")

# Shown on the Settings → Email page.
status: dict = {"last_run": None, "last_error": None, "last_counts": {}, "running": False}
_lock = threading.Lock()


def is_configured() -> bool:
    return bool(config.IMAP_USER and config.IMAP_PASSWORD)


# ---------- message checks ----------

def sender_address(msg: EmailMessage) -> str:
    return parseaddr(str(msg.get("From", "")))[1].lower()


def is_authentic(msg: EmailMessage, sender: str) -> bool:
    """Trust Gmail's verdict: DMARC pass for the From domain, or a passing DKIM signature from it.
    Gmail adds Authentication-Results to every incoming message, and senders can't forge Gmail's own header
    because Gmail adds it on receipt (only the top-most header is from Gmail, so check the first one)."""
    domain = sender.rsplit("@", 1)[-1]
    results = msg.get_all("Authentication-Results") or []
    if not results:
        return False
    first = str(results[0]).lower()
    if not first.strip().startswith(("mx.google.com", "mx.google")):
        return False
    d = re.escape(domain)
    if re.search(rf"dmarc=pass\b[^;]*header\.from={d}\b", first):
        return True
    return bool(re.search(rf"dkim=pass\b[^;]*header\.(?:i=@|d=)(?:[\w.-]+\.)?{d}\b", first))


def body_of(msg: EmailMessage) -> tuple[str, bool]:
    """Prefer the plain-text part; fall back to HTML. Returns (body, is_html)."""
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        text = part.get_content()
        if "transaction" in text.lower() or "transaksi" in text.lower():
            return text, False
    part = msg.get_body(preferencelist=("html",))
    if part is not None:
        return part.get_content(), True
    return "", False


def process_message(raw: bytes) -> str:
    """Handle one raw email. Returns the status recorded."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    message_id = str(msg.get("Message-ID", "")).strip() or f"sha1:{hashlib.sha1(raw).hexdigest()}"
    subject = str(msg.get("Subject", ""))[:300]
    try:
        received = parsedate_to_datetime(str(msg.get("Date"))).replace(tzinfo=None) if msg.get("Date") else None
    except (TypeError, ValueError):
        received = None

    with SessionLocal() as db:
        if db.scalar(select(ProcessedEmail.id).where(ProcessedEmail.message_id == message_id)):
            return "seen"

        entry = ProcessedEmail(message_id=message_id, subject=subject, received_at=received)
        sender = sender_address(msg)
        if sender not in config.ALLOWED_SENDERS:
            entry.status, entry.detail = "skipped", f"sender {sender or '(none)'} is not in the allowed list"
        elif config.REQUIRE_EMAIL_AUTH and not is_authentic(msg, sender):
            entry.status = "rejected"
            entry.detail = "failed Gmail's DKIM/DMARC check, so it may be forged. Not recorded."
        else:
            body, is_html = body_of(msg)
            try:
                parsed = parse_mybca_email(body, is_html=is_html)
            except NotATransaction as exc:
                entry.status, entry.detail = "skipped", str(exc)
            except Exception as exc:  # malformed amount/date etc. Keep going with other emails.
                log.exception("parse error for %s", message_id)
                entry.status, entry.detail = "error", f"{type(exc).__name__}: {exc}"
            else:
                expense, created = record_parsed(db, parsed)
                entry.expense_id = expense.id
                entry.status = "imported" if created else "duplicate"
                entry.detail = f"{parsed.merchant} · {parsed.amount:,}".replace(",", ".")
        db.add(entry)
        db.commit()
        if entry.status in ("skipped", "rejected", "error"):
            log.info("email %s %s: %s", subject[:60] or message_id, entry.status, entry.detail)
        return entry.status


def forget_unrecorded() -> int:
    """Forget emails that were skipped or failed to parse, so the next check reads them again
    (e.g. after an update teaches the parser a new format). Imported ones are never duplicated:
    expenses are keyed on the BCA reference number."""
    from sqlalchemy import delete

    with SessionLocal() as db:
        n = db.execute(delete(ProcessedEmail).where(ProcessedEmail.status.in_(("skipped", "error")))).rowcount
        db.commit()
    if n:
        log.info("will re-read %d previously skipped email(s)", n)
    return n


# ---------- IMAP ----------

def _find_all_mail(conn: imaplib.IMAP4) -> str:
    """Gmail's All Mail folder has the \\All special-use flag; its name depends on the UI language."""
    typ, folders = conn.list()
    if typ == "OK":
        for raw in folders or []:
            line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
            if "\\All" in line:
                m = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
                if m:
                    return m.group(1)
    return "INBOX"


def _imap_since(date_str: str) -> str:
    return datetime.strptime(date_str, "%Y-%m-%d").strftime("%d-%b-%Y")


def connect() -> imaplib.IMAP4:
    conn = imaplib.IMAP4_SSL(config.IMAP_HOST, timeout=60)
    conn.login(config.IMAP_USER, config.IMAP_PASSWORD)
    return conn


def poll_once() -> dict:
    """Check the mailbox once. Safe to call concurrently (second caller returns immediately)."""
    if not is_configured():
        status["last_error"] = "Gmail isn't set up yet: IMAP_USER and IMAP_PASSWORD are missing."
        return {}
    if not _lock.acquire(blocking=False):
        return {"busy": 1}
    counts: dict[str, int] = {}
    status["running"] = True
    try:
        conn = connect()
        try:
            folder = config.IMAP_FOLDER or _find_all_mail(conn)
            typ, _ = conn.select(f'"{folder}"', readonly=True)
            if typ != "OK":
                raise RuntimeError(f"could not open folder {folder!r}")
            since = _imap_since(config.IMPORT_SINCE)
            uids: list[bytes] = []
            for sender in sorted(config.ALLOWED_SENDERS):
                typ, data = conn.uid("SEARCH", None, "FROM", f'"{sender}"', "SINCE", since)
                if typ == "OK" and data and data[0]:
                    uids.extend(data[0].split())
            status["last_folder"], status["last_found"] = folder, len(set(uids))
            log.info("checking Gmail folder %r: %d email(s) from %s since %s",
                     folder, len(set(uids)), ", ".join(sorted(config.ALLOWED_SENDERS)), config.IMPORT_SINCE)
            for uid in sorted(set(uids), key=int):
                typ, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
                if typ != "OK" or not data or not isinstance(data[0], tuple):
                    counts["error"] = counts.get("error", 0) + 1
                    continue
                result = process_message(data[0][1])
                counts[result] = counts.get(result, 0) + 1
        finally:
            try:
                conn.logout()
            except Exception:
                pass
        status["last_error"] = None
        log.info("Gmail check done: %s", ", ".join(f"{v} {k}" for k, v in counts.items()) or "nothing to do")
    except imaplib.IMAP4.error as exc:
        msg = str(exc)
        if "AUTHENTICATIONFAILED" in msg.upper() or "invalid credentials" in msg.lower():
            msg = "Gmail rejected the login. Check IMAP_USER and that IMAP_PASSWORD is a valid app password."
        status["last_error"] = msg
        log.warning("IMAP error: %s", msg)
    except Exception as exc:
        status["last_error"] = f"{type(exc).__name__}: {exc}"
        log.exception("poll failed")
    finally:
        status.update(running=False, last_run=datetime.now(), last_counts=counts)
        _lock.release()
    return counts


# ---------- background thread ----------

_stop = threading.Event()
_thread: threading.Thread | None = None


def _loop():
    from . import ai_suggest

    while not _stop.is_set():
        counts = poll_once()
        if counts.get("imported") and ai_suggest.is_enabled():
            ai_suggest.run(limit=10)  # suggest categories for any new merchants (suggestions only)
        _stop.wait(config.POLL_MINUTES * 60)


def start() -> None:
    global _thread
    if not is_configured():
        missing = [n for n, v in (("IMAP_USER", config.IMAP_USER), ("IMAP_PASSWORD", config.IMAP_PASSWORD)) if not v]
        log.warning("Gmail reading is OFF: %s not set in the container settings", " and ".join(missing))
        return
    if _thread and _thread.is_alive():
        return
    forget_unrecorded()  # a new app version may now understand emails an older one skipped
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="mail-poller", daemon=True)
    _thread.start()
    log.info("mail poller started: every %s min, since %s", config.POLL_MINUTES, config.IMPORT_SINCE)


def stop() -> None:
    _stop.set()
