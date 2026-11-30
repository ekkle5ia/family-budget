"""AI-suggested categories for merchants that have no rule yet (suggestions only; a person approves).

Privacy: only the merchant name (and, for QRIS payments, the merchant's city) is sent to the
Claude API. Amounts, dates, account numbers and transfers to people are never sent.
"""
import logging
import threading
from datetime import datetime, timedelta

from sqlalchemy import func, select

from . import config
from .db import SessionLocal
from .models import Category, Expense, MerchantSuggestion
from .rules import normalize, ordered_rules, rule_matches

log = logging.getLogger("ai_suggest")

UNKNOWN = "UNKNOWN"
MAX_CONTINUATIONS = 4  # server-side web search can pause a long turn; resume at most this many times

status: dict = {"running": False, "last_run": None, "last_result": "", "last_error": None}
_lock = threading.Lock()

SYSTEM_PROMPT = """You categorise merchants for a family budget app in Indonesia. The merchant names come \
from BCA (Bank Central Asia) payment notifications: QRIS payments, virtual-account payments (e-wallet \
top-ups, bills, marketplaces) and manual entries. Names are often abbreviated, upper case, or the \
registered company name (e.g. "PT VISIONET INTERNASIONAL" is the company behind OVO).

Pick the single best category for the merchant from the list you are given. If you recognise the \
merchant, answer directly. If you don't, use web search to find out what the business is before \
answering. If you still can't tell with reasonable confidence, choose UNKNOWN rather than guessing.

Answer by calling the suggest_category tool exactly once. Keep the reason to one short sentence a \
family member would understand, e.g. "Indonesian coffee chain"."""


def is_enabled() -> bool:
    return config.AI_SUGGESTIONS


def _tool(category_names: list[str]) -> dict:
    return {
        "name": "suggest_category",
        "description": "Record the suggested budget category for the merchant.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "enum": category_names + [UNKNOWN],
                             "description": "One of the family's categories, or UNKNOWN."},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                "reason": {"type": "string", "description": "One short sentence: what the business is."},
            },
            "required": ["category", "confidence", "reason"],
            "additionalProperties": False,
        },
    }


def ask_claude(client, merchant: str, location: str, category_names: list[str]) -> dict:
    """One merchant -> {"category", "confidence", "reason", "used_web"}. Raises RuntimeError on failure."""
    details = f"Merchant name: {merchant}"
    if location:
        details += f"\nMerchant location: {location}"
    messages = [{"role": "user", "content": f"Categories: {', '.join(category_names)}\n\n{details}"}]
    tools = [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 3,
         "user_location": {"type": "approximate", "country": "ID", "timezone": "Asia/Jakarta"}},
        _tool(category_names),
    ]
    used_web = False
    for _ in range(MAX_CONTINUATIONS + 1):
        response = client.beta.messages.create(
            model=config.AI_MODEL,
            max_tokens=8000,
            system=SYSTEM_PROMPT,
            messages=messages,
            tools=tools,
            output_config={"effort": "low"},  # a lookup, not deep reasoning
            # If the model declines, the API retries on a fallback model within the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        used_web = used_web or any(b.type == "server_tool_use" for b in response.content)
        if response.stop_reason == "refusal":
            raise RuntimeError("the model declined to answer")
        for block in response.content:
            if block.type == "tool_use" and block.name == "suggest_category":
                data = dict(block.input)
                return {"category": data["category"], "confidence": data["confidence"],
                        "reason": data["reason"].strip()[:300], "used_web": used_web}
        if response.stop_reason == "pause_turn":  # server-side search loop paused: resume it
            messages = messages[:1] + [{"role": "assistant", "content": response.content}]
            continue
        break
    raise RuntimeError("no suggestion was returned")


def candidates(db, limit: int) -> list[tuple[str, str]]:
    """Merchants with uncategorised expenses, no matching rule and no suggestion yet.
    Transfers are skipped: their 'merchant' is a person's name."""
    if limit <= 0:
        return []
    rules = ordered_rules(db)
    known = set(db.scalars(select(MerchantSuggestion.merchant_key)))
    rows = db.execute(
        select(Expense.merchant, func.max(Expense.email_kind), func.max(Expense.description), func.count())
        .where(Expense.category_id.is_(None), Expense.merchant != "",
               func.coalesce(Expense.email_kind, "") != "transfer")
        .group_by(func.upper(func.trim(Expense.merchant)))
        .order_by(func.count().desc())
    ).all()
    out = []
    for merchant, kind, description, _ in rows:
        key = normalize(merchant)
        if key in known or any(rule_matches(r, merchant) for r in rules):
            continue
        location = description if kind == "qris" else ""  # QRIS notes hold the merchant's city
        out.append((merchant.strip(), location))
        if len(out) >= limit:
            break
    return out


def looked_up_today(db) -> int:
    since = datetime.now() - timedelta(days=1)
    return db.scalar(select(func.count()).select_from(MerchantSuggestion)
                     .where(MerchantSuggestion.created_at >= since)) or 0


def run(client=None, limit: int = 10) -> dict:
    """Look up pending merchants (at most `limit`, and within the daily cap). Safe to call from a thread."""
    if not is_enabled():
        status["last_error"] = "AI suggestions are off: ANTHROPIC_API_KEY is not set."
        return {}
    if not _lock.acquire(blocking=False):
        return {"busy": 1}
    counts = {"suggested": 0, "unknown": 0, "failed": 0}
    status.update(running=True, last_error=None)
    try:
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        with SessionLocal() as db:
            room = max(0, config.AI_DAILY_LIMIT - looked_up_today(db))
            todo = candidates(db, min(limit, room))
            cats = {c.name: c.id for c in db.scalars(select(Category).where(Category.archived.is_(False)))}
            for merchant, location in todo:
                s = MerchantSuggestion(merchant_key=normalize(merchant), merchant=merchant)
                try:
                    answer = ask_claude(client, merchant, location, sorted(cats))
                except Exception as exc:  # network, API or refusal: record it and move on
                    log.warning("suggestion for %r failed: %s", merchant, exc)
                    s.status, s.reason = "failed", str(exc)[:300]
                    counts["failed"] += 1
                else:
                    s.confidence, s.reason, s.used_web = answer["confidence"], answer["reason"], answer["used_web"]
                    if answer["category"] in cats:
                        s.category_id, s.status = cats[answer["category"]], "pending"
                        counts["suggested"] += 1
                    else:
                        s.status = "unknown"
                        counts["unknown"] += 1
                db.add(s)
                db.commit()
            if not todo and room == 0:
                status["last_error"] = f"Daily limit of {config.AI_DAILY_LIMIT} look-ups reached; try again tomorrow."
        log.info("AI suggestions: %s", counts)
        status["last_result"] = (f"{counts['suggested']} suggestion(s), {counts['unknown']} not recognised"
                                 + (f", {counts['failed']} failed" if counts["failed"] else ""))
    except Exception as exc:
        status["last_error"] = f"{type(exc).__name__}: {exc}"
        log.exception("AI suggestions failed")
    finally:
        status.update(running=False, last_run=datetime.now())
        _lock.release()
    return counts


def run_in_background(limit: int = 10) -> bool:
    if status["running"] or not is_enabled():
        return False
    threading.Thread(target=run, kwargs={"limit": limit}, name="ai-suggest", daemon=True).start()
    return True
