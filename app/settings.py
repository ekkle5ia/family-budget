"""Settings screen: categorisation rules and categories."""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import get_session
from .models import Category, Expense, Rule
from .rules import (MATCH_TYPES, apply_rules_to_all, normalize, next_position, ordered_rules, rule_matches)
from .templating import templates

router = APIRouter(prefix="/settings")
DB = Annotated[Session, Depends(get_session)]


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session["flash"] = {"msg": msg, "kind": kind}


def _back(path: str = "/settings/rules") -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


@router.get("")
def settings_home():
    return _back()


# ---------- rules ----------

@router.get("/rules", response_class=HTMLResponse)
def rules_page(request: Request, db: DB, test: str = ""):
    rules = ordered_rules(db, enabled_only=False)
    categories = list(db.scalars(select(Category).where(Category.archived.is_(False)).order_by(Category.name)))

    # Distinct merchants with counts, used for "N past expenses match" and the uncategorised list.
    merchant_rows = db.execute(
        select(Expense.merchant, func.count(), func.max(Expense.category_id.is_(None)))
        .where(Expense.merchant != "")
        .group_by(Expense.merchant)
    ).all()
    enabled = [r for r in rules if r.enabled]
    # Credit each merchant to the rule that actually wins (first enabled match), so a general rule
    # like "GRAB" doesn't claim expenses that "GRABFOOD" above it categorises. Disabled rules show
    # what they *would* match.
    match_counts = {r.id: 0 for r in rules}
    for m, n, _ in merchant_rows:
        if winner := next((r for r in enabled if rule_matches(r, m)), None):
            match_counts[winner.id] += n
        for r in rules:
            if not r.enabled and rule_matches(r, m):
                match_counts[r.id] += n

    uncategorised = sorted(
        ((m, n) for m, n, has_uncat in merchant_rows
         if has_uncat and not any(rule_matches(r, m) for r in enabled)),
        key=lambda x: -x[1],
    )[:15]

    test_result = None
    if test:
        hit = next((r for r in enabled if rule_matches(r, test)), None)
        test_result = {"merchant": test, "rule": hit}

    from . import ai_suggest
    from .models import MerchantSuggestion

    keys = {normalize(m) for m, _ in uncategorised}
    suggestions = {s.merchant_key: s for s in db.scalars(
        select(MerchantSuggestion).where(MerchantSuggestion.merchant_key.in_(keys)))} if keys else {}
    waiting = sum(1 for k in keys if k not in suggestions)

    return templates.TemplateResponse(request, "settings_rules.html", {
        "tab": "rules", "rules": rules, "categories": categories, "match_types": MATCH_TYPES,
        "match_counts": match_counts, "uncategorised": uncategorised, "test_result": test_result,
        "suggestions": suggestions, "normalize": normalize, "ai": {
            "enabled": ai_suggest.is_enabled(), "status": ai_suggest.status, "waiting": waiting},
    })


@router.post("/suggestions/run")
def run_suggestions(request: Request):
    from . import ai_suggest

    if not ai_suggest.is_enabled():
        flash(request, "AI suggestions are off. Add ANTHROPIC_API_KEY in the container settings.", "error")
    elif ai_suggest.run_in_background(limit=15):
        flash(request, "Looking up merchants… this takes a few seconds per merchant. Refresh the page to see suggestions.")
    else:
        flash(request, "A look-up is already running. Refresh in a moment.")
    return _back()


@router.post("/suggestions/{sid}/dismiss")
def dismiss_suggestion(sid: int, db: DB):
    from .models import MerchantSuggestion

    s = db.get(MerchantSuggestion, sid)
    if s:
        s.status = "dismissed"
        db.commit()
    return _back()


def _validate_rule(db: Session, pattern: str, match_type: str, category_id: int) -> str | None:
    if not normalize(pattern):
        return "Pattern can't be empty."
    if match_type not in MATCH_TYPES:
        return "Unknown match type."
    if not db.get(Category, category_id):
        return "Pick a category."
    return None


@router.post("/rules/add")
def add_rule(
    request: Request, db: DB,
    pattern: Annotated[str, Form()], category_id: Annotated[int, Form()],
    match_type: Annotated[str, Form()] = "contains", apply_now: Annotated[str, Form()] = "",
):
    if err := _validate_rule(db, pattern, match_type, category_id):
        flash(request, err, "error")
        return _back()
    db.add(Rule(pattern=pattern.strip(), match_type=match_type, category_id=category_id, position=next_position(db)))
    db.commit()
    msg = f'Rule added: merchant {MATCH_TYPES[match_type]} "{pattern.strip()}".'
    if apply_now:
        msg += f" Re-categorised {apply_rules_to_all(db)} existing expense(s)."
    flash(request, msg)
    return _back()


@router.post("/rules/{rule_id}/update")
def update_rule(
    request: Request, rule_id: int, db: DB,
    pattern: Annotated[str, Form()], category_id: Annotated[int, Form()], match_type: Annotated[str, Form()],
):
    rule = db.get(Rule, rule_id) or _404()
    if err := _validate_rule(db, pattern, match_type, category_id):
        flash(request, err, "error")
        return _back()
    rule.pattern, rule.match_type, rule.category_id = pattern.strip(), match_type, category_id
    db.commit()
    flash(request, "Rule updated.")
    return _back()


@router.post("/rules/{rule_id}/move")
def move_rule(rule_id: int, db: DB, direction: Annotated[str, Form()]):
    rules = ordered_rules(db, enabled_only=False)
    idx = next((i for i, r in enumerate(rules) if r.id == rule_id), None)
    if idx is None:
        _404()
    swap = idx - 1 if direction == "up" else idx + 1
    if 0 <= swap < len(rules):
        rules[idx], rules[swap] = rules[swap], rules[idx]
        for pos, r in enumerate(rules, start=1):  # renumber so positions stay unique
            r.position = pos
        db.commit()
    return _back()


@router.post("/rules/{rule_id}/toggle")
def toggle_rule(rule_id: int, db: DB):
    rule = db.get(Rule, rule_id) or _404()
    rule.enabled = not rule.enabled
    db.commit()
    return _back()


@router.post("/rules/{rule_id}/delete")
def delete_rule(request: Request, rule_id: int, db: DB):
    rule = db.get(Rule, rule_id) or _404()
    db.delete(rule)
    db.commit()
    flash(request, f'Deleted rule "{rule.pattern}". Existing expenses keep their category.')
    return _back()


@router.post("/rules/apply")
def apply_rules(request: Request, db: DB):
    n = apply_rules_to_all(db)
    flash(request, f"Rules applied. {n} expense(s) re-categorised (hand-picked categories were left alone).")
    return _back()


# ---------- categories ----------

@router.get("/categories", response_class=HTMLResponse)
def categories_page(request: Request, db: DB):
    cats = list(db.scalars(select(Category).order_by(Category.archived, Category.name)))
    counts = dict(db.execute(select(Expense.category_id, func.count()).group_by(Expense.category_id)).all())
    return templates.TemplateResponse(request, "settings_categories.html", {
        "tab": "categories", "categories": cats, "counts": counts,
    })


@router.post("/categories/add")
def add_category(request: Request, db: DB, name: Annotated[str, Form()], color: Annotated[str, Form()] = "#757575"):
    if not name.strip():
        flash(request, "Name can't be empty.", "error")
        return _back("/settings/categories")
    db.add(Category(name=name.strip(), color=color))
    try:
        db.commit()
        flash(request, f'Category "{name.strip()}" added.')
    except IntegrityError:
        db.rollback()
        flash(request, f'A category called "{name.strip()}" already exists.', "error")
    return _back("/settings/categories")


@router.post("/categories/{cat_id}/update")
def update_category(
    request: Request, cat_id: int, db: DB,
    name: Annotated[str, Form()], color: Annotated[str, Form()],
    exclude_from_totals: Annotated[str, Form()] = "", archived: Annotated[str, Form()] = "",
):
    cat = db.get(Category, cat_id) or _404()
    cat.name, cat.color = name.strip() or cat.name, color
    cat.exclude_from_totals, cat.archived = bool(exclude_from_totals), bool(archived)
    try:
        db.commit()
        flash(request, f'Saved "{cat.name}".')
    except IntegrityError:
        db.rollback()
        flash(request, "Another category already has that name.", "error")
    return _back("/settings/categories")


def _404():
    raise HTTPException(404)


# ---------- email: Gmail status, log, and paste import ----------

def _email_context(db: Session, result=None) -> dict:
    from . import config, mail_poller
    from .models import ProcessedEmail

    log_rows = list(db.scalars(select(ProcessedEmail).order_by(ProcessedEmail.id.desc()).limit(40)))
    return {
        "tab": "email", "result": result, "log": log_rows, "poller": mail_poller.status,
        "configured": mail_poller.is_configured(),
        "cfg": {"user": config.IMAP_USER, "senders": ", ".join(sorted(config.ALLOWED_SENDERS)),
                "since": config.IMPORT_SINCE, "every": config.POLL_MINUTES, "auth": config.REQUIRE_EMAIL_AUTH},
    }


@router.get("/email", response_class=HTMLResponse)
def email_page(request: Request, db: DB):
    return templates.TemplateResponse(request, "settings_email.html", _email_context(db))


@router.post("/email/check")
def email_check(request: Request):
    from . import mail_poller

    counts = mail_poller.poll_once()
    if mail_poller.status["last_error"]:
        flash(request, mail_poller.status["last_error"], "error")
    elif counts.get("busy"):
        flash(request, "A check is already running. Try again in a moment.")
    else:
        new = counts.get("imported", 0)
        flash(request, f"Checked Gmail. {new} new expense(s) recorded." if new else "Checked Gmail. No new BCA emails.")
    return _back("/settings/email")


@router.post("/email/retry")
def email_retry(request: Request):
    from . import mail_poller

    n = mail_poller.forget_unrecorded()
    counts = mail_poller.poll_once()
    new = counts.get("imported", 0)
    flash(request, f"Re-read {n} skipped email(s): {new} new expense(s) recorded."
          if not mail_poller.status["last_error"] else mail_poller.status["last_error"],
          "error" if mail_poller.status["last_error"] else "ok")
    return _back("/settings/email")


@router.get("/import")
def import_page():
    return _back("/settings/email")


@router.post("/import", response_class=HTMLResponse)
def import_email(request: Request, db: DB, body: Annotated[str, Form()]):
    from .bca_parser import NotATransaction, parse_mybca_email
    from .ingest import record_parsed

    is_html = "<td" in body.lower() or "<table" in body.lower()
    try:
        parsed = parse_mybca_email(body, is_html=is_html)
    except (NotATransaction, ValueError) as exc:
        result = {"ok": False, "error": str(exc)}
    else:
        expense, created = record_parsed(db, parsed)
        result = {"ok": True, "created": created, "expense": expense}
    return templates.TemplateResponse(request, "settings_email.html", _email_context(db, result))


# ---------- bank statement import (catches debit-card / QR / ATM spending that sends no email) ----------

import json as _json
import re as _re
import secrets as _secrets

from fastapi import File, UploadFile

MAX_PDF_BYTES = 15 * 1024 * 1024


def _imports_dir():
    from . import config
    d = config.DATA_DIR / "imports"
    d.mkdir(exist_ok=True)
    return d


def _import_file(token: str):
    if not _re.fullmatch(r"[0-9a-f]{32}", token):
        raise HTTPException(404)
    path = _imports_dir() / f"{token}.json"
    if not path.exists():
        raise HTTPException(404)
    return path


@router.get("/statement", response_class=HTMLResponse)
def statement_page(request: Request):
    return templates.TemplateResponse(request, "settings_statement.html", {"tab": "statement", "error": None})


@router.post("/statement", response_class=HTMLResponse)
async def statement_upload(request: Request, file: Annotated[UploadFile, File()],
                           password: Annotated[str, Form()] = ""):
    from .statement import StatementError, parse_statement
    import io

    data = await file.read(MAX_PDF_BYTES + 1)
    error = None
    if len(data) > MAX_PDF_BYTES:
        error = "That file is too large for a bank statement (over 15 MB)."
    elif not data.startswith(b"%PDF"):
        error = "Please choose the statement PDF downloaded from BCA."
    if not error:
        try:
            st = parse_statement(io.BytesIO(data), password)   # the PDF itself is never saved
        except StatementError as exc:
            error = f"Couldn't read that statement: {exc}."
    if error:
        return templates.TemplateResponse(request, "settings_statement.html",
                                          {"tab": "statement", "error": error}, status_code=400)
    for old in _imports_dir().glob("*.json"):          # tidy abandoned previews
        old.unlink(missing_ok=True)
    token = _secrets.token_hex(16)
    (_imports_dir() / f"{token}.json").write_text(_json.dumps(st.to_dict()))
    return RedirectResponse(f"/settings/statement/review/{token}", status_code=303)


@router.get("/statement/review/{token}", response_class=HTMLResponse)
def statement_review(request: Request, token: str, db: DB):
    from .statement import Statement, find_duplicates

    st = Statement.from_dict(_json.loads(_import_file(token).read_text()))
    find_duplicates(db, st)
    groups: dict[str, list] = {}
    for i, row in enumerate(st.rows):
        groups.setdefault(row.date, []).append((i, row))
    counts = {
        "new": sum(1 for r in st.rows if r.selected),
        "dup": sum(1 for r in st.rows if r.duplicate_of),
        "atm": sum(1 for r in st.rows if r.kind == "atm" and not r.duplicate_of),
    }
    from datetime import date as _date
    return templates.TemplateResponse(request, "settings_statement_review.html", {
        "tab": "statement", "st": st, "token": token, "groups": groups, "counts": counts,
        "period": _date(st.year, st.month, 1).strftime("%B %Y"),
        "kinds": {"qris": "QR", "card": "Debit card", "va_payment": "Virtual account", "transfer": "Transfer",
                  "topup": "Top-up", "atm": "ATM", "fee": "Bank fee", "other": "Other"},
    })


@router.post("/statement/review/{token}")
async def statement_import(request: Request, token: str, db: DB):
    from datetime import datetime as _dt

    from .models import Expense
    from .rules import categorise, ordered_rules
    from .statement import Statement

    path = _import_file(token)
    st = Statement.from_dict(_json.loads(path.read_text()))
    form = await request.form()
    chosen = {int(i) for i in form.getlist("rows") if str(i).isdigit()}
    rules = ordered_rules(db)
    known = set(db.scalars(select(Expense.external_ref).where(Expense.external_ref.is_not(None))))
    added = 0
    for i, row in enumerate(st.rows):
        if i not in chosen or row.external_ref in known:
            continue
        e = Expense(occurred_at=_dt.fromisoformat(row.date), amount=row.amount, merchant=row.merchant,
                    description=row.description, source="statement", email_kind=row.kind,
                    external_ref=row.external_ref)
        categorise(db, e, rules)
        db.add(e)
        added += 1
    db.commit()
    path.unlink(missing_ok=True)

    from . import ai_suggest
    if added and ai_suggest.is_enabled():
        ai_suggest.run_in_background(limit=15)
    flash(request, f"Imported {added} expense(s) from the {st.month:02d}/{st.year} statement."
          + (" AI suggestions for new merchants will appear shortly." if added and ai_suggest.is_enabled() else ""))
    return RedirectResponse(f"/?month={st.year}-{st.month:02d}", status_code=303)
