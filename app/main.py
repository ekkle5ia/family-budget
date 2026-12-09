import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import config, mail_poller
from .auth import check_password, require_login
from .db import get_session, init_db
from .formatting import parse_rupiah
from .models import Category, Expense, MerchantSuggestion, Rule
from .rules import apply_rules_to_all, categorise, normalize, ordered_rules, remember_merchant, rule_matches
from .settings import flash, router as settings_router
from .templating import templates

BASE = Path(__file__).parent


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    mail_poller.start()
    yield
    mail_poller.stop()


app = FastAPI(title="Family Budget", lifespan=lifespan)
# Order matters: the session middleware must wrap the login check, so it is added last.
app.add_middleware(BaseHTTPMiddleware, dispatch=require_login)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, max_age=60 * 60 * 24 * 90, same_site="lax")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

app.include_router(settings_router)

DB = Annotated[Session, Depends(get_session)]


def active_categories(db: Session) -> list[Category]:
    return list(db.scalars(select(Category).where(Category.archived.is_(False)).order_by(Category.name)))


# ---------- auth ----------

@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    return templates.TemplateResponse(request, "login.html", {"next": next, "error": None})


@app.post("/login")
def login(request: Request, password: Annotated[str, Form()], next: Annotated[str, Form()] = "/"):
    if not check_password(password):
        return templates.TemplateResponse(
            request, "login.html", {"next": next, "error": "Wrong password"}, status_code=401
        )
    request.session["auth"] = True
    # Only allow local redirects.
    return RedirectResponse(next if next.startswith("/") and not next.startswith("//") else "/", status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------- expenses ----------

@app.get("/", response_class=HTMLResponse)
def expense_list(request: Request, db: DB, month: str | None = None, category: int | None = None):
    today = date.today()
    try:
        year, mon = (int(x) for x in (month or f"{today:%Y-%m}").split("-"))
        date(year, mon, 1)
    except ValueError:
        year, mon = today.year, today.month

    filters = [extract("year", Expense.occurred_at) == year, extract("month", Expense.occurred_at) == mon]
    if category == 0:
        filters.append(Expense.category_id.is_(None))
    elif category:
        filters.append(Expense.category_id == category)

    expenses = list(db.scalars(select(Expense).where(*filters).order_by(Expense.occurred_at.desc())))
    total = db.scalar(
        select(func.coalesce(func.sum(Expense.amount), 0))
        .outerjoin(Category, Expense.category_id == Category.id)
        .where(*filters, func.coalesce(Category.exclude_from_totals, False).is_(False))
    )

    # Month breakdown by category (whole month, ignoring the list filter), top 5 + "Other".
    month_filters = filters[:2]
    rows = db.execute(
        select(Category.id, Category.name, Category.color, func.sum(Expense.amount))
        .select_from(Expense)
        .outerjoin(Category, Expense.category_id == Category.id)
        .where(*month_filters, func.coalesce(Category.exclude_from_totals, False).is_(False))
        .group_by(Category.id)
        .order_by(func.sum(Expense.amount).desc())
    ).all()
    month_total = sum(r[3] for r in rows) or 0
    breakdown = [{"id": cid if cid is not None else 0, "name": name or "Uncategorised",
                  "color": color or "#b9bec6", "amount": amt} for cid, name, color, amt in rows]
    def shares(items):
        for b in items:
            b["pct"] = round(100 * b["amount"] / month_total) if month_total else 0
            b["share"] = (b["amount"] / month_total) if month_total else 0

    if len(breakdown) > 6:
        # Keep the bar readable: top 5 + one grey block. The block is NOT a category; the legend
        # lets you expand it to see (and filter by) the categories inside.
        rest = breakdown[5:]
        shares(rest)
        breakdown = breakdown[:5] + [{"id": None, "group": rest, "name": f"{len(rest)} smaller categories",
                                      "color": "#b9bec6", "amount": sum(b["amount"] for b in rest)}]
    shares(breakdown)

    days: list[dict] = []
    for e in expenses:
        if not days or days[-1]["date"] != e.occurred_at.date():
            days.append({"date": e.occurred_at.date(), "items": []})
        days[-1]["items"].append(e)
    email_count = sum(1 for e in expenses if e.source == "email")
    suggestions, hint_by_merchant = pending_suggestions(db)

    prev_m = f"{year - 1}-12" if mon == 1 else f"{year}-{mon - 1:02d}"
    next_m = f"{year + 1}-01" if mon == 12 else f"{year}-{mon + 1:02d}"
    return templates.TemplateResponse(
        request,
        "expenses.html",
        {
            "expenses": expenses,
            "days": days,
            "suggestions": suggestions,
            "ai_enabled": config.AI_SUGGESTIONS,
            "ai_hint": hint_by_merchant,
            "norm": normalize,
            "breakdown": breakdown,
            "email_count": email_count,
            "total": total,
            "month": f"{year}-{mon:02d}",
            "month_label": date(year, mon, 1).strftime("%B %Y"),
            "prev_m": prev_m,
            "next_m": next_m,
            "categories": active_categories(db),
            "selected_category": category,
        },
    )


def _form_context(db: Session, expense: Expense | None, error: str | None = None, form: dict | None = None,
                  receipt: dict | None = None, matches: list | None = None):
    from . import receipts
    return {"expense": expense, "categories": active_categories(db), "error": error, "form": form or {},
            "receipt": receipt, "matches": matches or [], "ai_enabled": receipts.is_enabled(),
            "has_receipt": bool(expense and receipts.receipt_path(expense.id).exists())}


@app.get("/expenses/new", response_class=HTMLResponse)
def new_expense(request: Request, db: DB):
    return templates.TemplateResponse(request, "expense_form.html", _form_context(db, None))


@app.get("/expenses/{expense_id}", response_class=HTMLResponse)
def edit_expense(request: Request, expense_id: int, db: DB):
    expense = db.get(Expense, expense_id)
    if not expense:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "expense_form.html", _form_context(db, expense))


@app.post("/expenses/save")
def save_expense(
    request: Request,
    db: DB,
    occurred_at: Annotated[str, Form()],
    amount: Annotated[str, Form()],
    merchant: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    category_id: Annotated[str, Form()] = "",
    expense_id: Annotated[str, Form()] = "",
    remember: Annotated[str, Form()] = "",
    receipt_token: Annotated[str, Form()] = "",
):
    expense = db.get(Expense, int(expense_id)) if expense_id else None
    form = dict(occurred_at=occurred_at, amount=amount, merchant=merchant, description=description,
                receipt_token=receipt_token,
                category_id=category_id)
    try:
        parsed_amount = parse_rupiah(amount)
        if parsed_amount <= 0:
            raise ValueError
    except ValueError:
        return templates.TemplateResponse(
            request, "expense_form.html", _form_context(db, expense, "Enter a valid amount, e.g. 50.000", form),
            status_code=400,
        )
    try:
        when = datetime.fromisoformat(occurred_at)
    except ValueError:
        return templates.TemplateResponse(
            request, "expense_form.html", _form_context(db, expense, "Enter a valid date", form), status_code=400
        )

    if expense is None:
        expense = Expense(source="manual")
        db.add(expense)
    new_cat = int(category_id) if category_id else None
    if new_cat != expense.category_id:
        expense.category_locked = new_cat is not None  # a hand-picked category wins over rules
    expense.occurred_at = when
    expense.amount = parsed_amount
    expense.merchant = merchant.strip()
    expense.description = description.strip()
    expense.category_id = new_cat
    if new_cat is None:
        categorise(db, expense)  # no category picked: let the rules decide

    remembered = bool(remember and new_cat is not None and remember_merchant(db, expense.merchant, new_cat))
    db.commit()
    if receipt_token:
        from . import receipts
        receipts.attach(receipt_token, expense.id)
    if remembered:
        others = apply_rules_to_all(db)  # same merchant elsewhere follows (hand-picked categories untouched)
        flash(request, f'Saved. "{expense.merchant}" will always go to {db.get(Category, new_cat).name}'
              + (f"; {others} other expense(s) updated." if others else "."))
    return RedirectResponse(f"/?month={when:%Y-%m}", status_code=303)


def pending_suggestions(db: Session) -> tuple[list[dict], dict[str, str]]:
    """AI suggestions still worth showing: pending, with a category, and the merchant still has
    uncategorised expenses that no rule covers. Most money first."""
    rows = list(db.scalars(select(MerchantSuggestion).where(
        MerchantSuggestion.status == "pending", MerchantSuggestion.category_id.is_not(None))))
    if not rows:
        return [], {}
    rules = ordered_rules(db)
    out = []
    for sg in rows:
        if any(rule_matches(r, sg.merchant) for r in rules):
            continue
        n, total = db.execute(
            select(func.count(), func.coalesce(func.sum(Expense.amount), 0))
            .where(Expense.category_id.is_(None), func.upper(func.trim(Expense.merchant)) == sg.merchant_key)
        ).one()
        if n:
            out.append({"s": sg, "count": n, "total": total})
    out.sort(key=lambda x: -x["total"])
    return out, {x["s"].merchant_key: x["s"].category.name for x in out}


@app.post("/suggestions/{sid}/accept")
def accept_suggestion(request: Request, sid: int, db: DB, category_id: Annotated[int, Form()],
                      month: Annotated[str, Form()] = ""):
    """Accept an AI suggestion (or a corrected category): save a merchant rule at the top and apply it."""
    back = RedirectResponse(f"/?month={month}" if month else "/", status_code=303)
    sg, category = db.get(MerchantSuggestion, sid), db.get(Category, category_id)
    if not sg or not category:
        flash(request, "That suggestion is no longer available.", "error")
        return back
    remember_merchant(db, sg.merchant, category.id)
    sg.status = "accepted"
    db.commit()
    n = apply_rules_to_all(db)
    flash(request, f'"{sg.merchant}" → {category.name}. {n} expense(s) categorised; future ones will be too.')
    return back


@app.post("/suggestions/{sid}/reject")
def reject_suggestion(request: Request, sid: int, db: DB, month: Annotated[str, Form()] = ""):
    sg = db.get(MerchantSuggestion, sid)
    if sg:
        sg.status = "dismissed"
        db.commit()
        flash(request, f'Suggestion for "{sg.merchant}" rejected. Categorise it yourself any time.')
    return RedirectResponse(f"/?month={month}" if month else "/", status_code=303)


@app.post("/expenses/bulk")
def bulk_categorise(
    request: Request,
    db: DB,
    ids: Annotated[list[int], Form()],
    category_id: Annotated[int, Form()],
    remember: Annotated[str, Form()] = "",
    month: Annotated[str, Form()] = "",
):
    """Put several selected expenses into one category (and optionally remember their merchants)."""
    back = RedirectResponse(f"/?month={month}" if month else "/", status_code=303)
    category = db.get(Category, category_id)
    if not category:
        flash(request, "Pick a category first.", "error")
        return back
    expenses = list(db.scalars(select(Expense).where(Expense.id.in_(ids))))
    merchants: set[str] = set()
    for e in expenses:
        e.category_id, e.category_locked = category.id, True
        if remember and remember_merchant(db, e.merchant, category.id):
            merchants.add(e.merchant.strip())
    db.commit()
    msg = f"{len(expenses)} expense(s) moved to {category.name}."
    if merchants:
        others = apply_rules_to_all(db)
        msg += f" {len(merchants)} merchant rule(s) saved" + (f"; {others} other expense(s) updated." if others else ".")
    flash(request, msg)
    return back


@app.post("/expenses/{expense_id}/delete")
def delete_expense(expense_id: int, db: DB):
    expense = db.get(Expense, expense_id)
    if expense:
        from . import receipts
        month = f"{expense.occurred_at:%Y-%m}"
        db.delete(expense)
        db.commit()
        receipts.receipt_path(expense_id).unlink(missing_ok=True)
        return RedirectResponse(f"/?month={month}", status_code=303)
    return RedirectResponse("/", status_code=303)


# ---------- receipts (Claude reads a photo/PDF and pre-fills the expense) ----------

@app.post("/receipts/scan", response_class=HTMLResponse)
async def scan_receipt(request: Request, db: DB):
    from starlette.datastructures import UploadFile   # what request.form() returns

    from . import receipts

    if not receipts.is_enabled():
        flash(request, "Receipt reading needs an Anthropic API key in the container settings.", "error")
        return RedirectResponse("/expenses/new", status_code=303)
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return templates.TemplateResponse(request, "expense_form.html",
                                          _form_context(db, None, "Choose a photo of the receipt first."), status_code=400)
    data = await upload.read(receipts.MAX_UPLOAD + 1)
    cats = active_categories(db)
    try:
        content, media_type, jpeg = receipts.prepare(data)
    except receipts.ReceiptError as exc:
        return templates.TemplateResponse(request, "expense_form.html",
                                          _form_context(db, None, f"Couldn't use that file: {exc}."), status_code=400)
    token = receipts.save_temp(jpeg)
    try:
        result = receipts.read_receipt(receipts.make_client(), content, media_type, [c.name for c in cats])
    except receipts.ReceiptError as exc:
        return templates.TemplateResponse(request, "expense_form.html", _form_context(
            db, None, f"Couldn't read the receipt: {exc}. You can still enter it by hand; the photo will be attached.",
            {"receipt_token": token}))
    except Exception as exc:  # API/network problems
        logging.getLogger("receipts").warning("receipt read failed: %s", exc)
        return templates.TemplateResponse(request, "expense_form.html", _form_context(
            db, None, f"Couldn't reach Claude to read the receipt ({type(exc).__name__}). Enter it by hand or try again.",
            {"receipt_token": token}))

    when = receipts.when(result)
    category = next((c for c in cats if c.name == result["category"]), None)
    notes = " · ".join(x for x in (result["items"], result["payment"]) if x)
    prefill = {"amount": f"{result['total']:,}".replace(",", "."), "merchant": result["merchant"],
               "category_id": category.id if category else "", "occurred_at": when.strftime("%Y-%m-%dT%H:%M"),
               "description": notes, "receipt_token": token}
    receipt = {"category": category.name if category else None, "reason": result["reason"],
               "confidence": result["confidence"], "token": token, "total": result["total"],
               "category_id": category.id if category else None, "items": notes}
    return templates.TemplateResponse(request, "expense_form.html", _form_context(
        db, None, None, prefill, receipt, receipts.find_matches(db, result["total"], when)))


@app.post("/receipts/attach")
def attach_receipt(request: Request, db: DB, expense_id: Annotated[int, Form()],
                   receipt_token: Annotated[str, Form()] = "", category_id: Annotated[str, Form()] = "",
                   items: Annotated[str, Form()] = "", remember: Annotated[str, Form()] = ""):
    """Use a scanned receipt for an expense that's already recorded (e.g. from a BCA email or statement)."""
    from . import receipts

    expense = db.get(Expense, expense_id)
    if not expense:
        flash(request, "That expense no longer exists.", "error")
        return RedirectResponse("/", status_code=303)
    category = db.get(Category, int(category_id)) if category_id.isdigit() else None
    if category:
        expense.category_id, expense.category_locked = category.id, True
        if remember:
            remember_merchant(db, expense.merchant, category.id)
    if items and not expense.description:
        expense.description = items
    db.commit()
    attached = receipts.attach(receipt_token, expense.id)
    if category and remember:
        apply_rules_to_all(db)
    flash(request, f'Receipt {"attached to" if attached else "matched with"} "{expense.merchant}"'
          + (f" and categorised as {category.name}." if category else "."))
    return RedirectResponse(f"/?month={expense.occurred_at:%Y-%m}", status_code=303)


@app.get("/receipts/{expense_id}")
def view_receipt(expense_id: int):
    from fastapi.responses import FileResponse

    from . import receipts
    path = receipts.receipt_path(expense_id)
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg")


# ---------- reports ----------

@app.get("/reports", response_class=HTMLResponse)
def reports_page(request: Request, db: DB, month: str | None = None):
    from . import reports as r

    today = date.today()
    try:
        year, mon = (int(x) for x in (month or f"{today:%Y-%m}").split("-"))
        date(year, mon, 1)
    except ValueError:
        year, mon = today.year, today.month

    monthly = r.monthly_totals(db, year, mon, 12)
    ticks = r.nice_ticks(max(m["total"] for m in monthly))
    top = ticks[-1] or 1
    for m in monthly:
        m["h"] = round(100 * m["total"] / top, 2)
    comparison = r.month_comparison(db, year, mon, today)
    is_current = (year, mon) == (today.year, today.month)
    days_elapsed = today.day if is_current else r.calendar.monthrange(year, mon)[1]
    spent = monthly[-1]["total"]
    py, pm = r.add_months(year, mon, -1)
    ny, nm = r.add_months(year, mon, 1)
    return templates.TemplateResponse(request, "reports.html", {
        "month": f"{year}-{mon:02d}", "month_label": date(year, mon, 1).strftime("%B %Y"),
        "month_name": date(year, mon, 1).strftime("%B"),
        "prev_m": f"{py}-{pm:02d}", "next_m": f"{ny}-{nm:02d}",
        "spent": spent, "daily_avg": round(spent / days_elapsed) if days_elapsed else 0,
        "is_current": is_current, "days_elapsed": days_elapsed,
        "monthly": monthly, "ticks": [{"v": t, "pct": round(100 * t / top, 2), "label": r.compact_rupiah(t)} for t in ticks],
        "trends": r.category_trends(db, year, mon, 6),
        "cmp": comparison, "merchants": r.top_merchants(db, year, mon, 10),
        "compact": r.compact_rupiah,
    })
