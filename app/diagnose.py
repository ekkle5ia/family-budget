"""Show what the parser sees in the latest BCA email(s). Read-only; long numbers are masked.

Run on Unraid:  docker exec family-budget python -m app.diagnose [count]
                docker exec family-budget python -m app.diagnose errors   # the emails that failed
"""
import email
import email.policy
import re
import sys

from . import config
from .bca_parser import NotATransaction, extract_fields, html_to_text, parse_mybca_email
from .mail_poller import _find_all_mail, _imap_since, body_of, connect, is_authentic, sender_address


def mask(text: str) -> str:
    return re.sub(r"\d{6,}", lambda m: m.group()[:2] + "x" * (len(m.group()) - 4) + m.group()[-2:], text)


def failed_message_ids() -> set[str]:
    from sqlalchemy import select

    from .db import SessionLocal
    from .models import ProcessedEmail
    with SessionLocal() as db:
        return set(db.scalars(select(ProcessedEmail.message_id).where(ProcessedEmail.status.in_(("error", "skipped")))))


def main(count: int = 1, only_failed: bool = False) -> None:
    if not (config.IMAP_USER and config.IMAP_PASSWORD):
        print("Gmail is not configured (IMAP_USER / IMAP_PASSWORD missing).")
        return
    conn = connect()
    folder = config.IMAP_FOLDER or _find_all_mail(conn)
    conn.select(f'"{folder}"', readonly=True)
    uids: list[bytes] = []
    for sender in sorted(config.ALLOWED_SENDERS):
        typ, data = conn.uid("SEARCH", None, "FROM", f'"{sender}"', "SINCE", _imap_since(config.IMPORT_SINCE))
        if typ == "OK" and data and data[0]:
            uids.extend(data[0].split())
    uids = sorted(set(uids), key=int)
    print(f"folder={folder!r} matching emails={len(uids)}")
    if only_failed:
        wanted, picked = failed_message_ids(), []
        print(f"failed/skipped emails on record: {len(wanted)}")
        for uid in reversed(uids):  # newest first; read only the Message-ID header to find them
            _, hdr = conn.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            raw = hdr[0][1].decode(errors="replace") if hdr and isinstance(hdr[0], tuple) else ""
            if raw.split(":", 1)[-1].strip() in wanted:
                picked.append(uid)
            if len(picked) >= count:
                break
        uids = list(reversed(picked))
    else:
        uids = uids[-count:]
    for uid in uids:
        _, data = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        msg = email.message_from_bytes(data[0][1], policy=email.policy.default)
        sender = sender_address(msg)
        print("\n" + "=" * 70)
        print("Subject:", msg.get("Subject"), "| Date:", msg.get("Date"))
        print("From:", sender, "| authentic:", is_authentic(msg, sender))
        print("Parts:", [p.get_content_type() for p in msg.walk() if not p.is_multipart()])
        body, is_html = body_of(msg)
        print("Using:", "HTML" if is_html else "plain text", f"({len(body)} chars)")
        text = html_to_text(body) if is_html else body
        print("--- text the parser sees (first 45 lines, masked) ---")
        for line in text.splitlines()[:45]:
            print("  " + repr(mask(line))[1:-1])
        print("--- fields found ---")
        for k, v in list(extract_fields(text).items())[:30]:
            print(f"  {k!r}: {mask(v)!r}")
        try:
            p = parse_mybca_email(body, is_html=is_html)
            print(f"RESULT: OK -> {p.kind} | {p.merchant} | Rp {p.amount:,} | {p.occurred_at}")
        except (NotATransaction, ValueError) as exc:
            print("RESULT: NOT PARSED ->", exc)
    conn.logout()


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "errors":
        main(int(args[1]) if len(args) > 1 else 3, only_failed=True)
    else:
        main(int(args[0]) if args else 1)
