"""Merchant -> category rules engine."""
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Expense, Rule

MATCH_TYPES = {
    "contains": "contains",
    "starts_with": "starts with",
    "exact": "is exactly",
}


def normalize(text: str) -> str:
    """Case- and whitespace-insensitive form used for matching ("  Indomaret  Point" == "INDOMARET POINT")."""
    return re.sub(r"\s+", " ", (text or "")).strip().upper()


def rule_matches(rule: Rule, merchant: str) -> bool:
    m, p = normalize(merchant), normalize(rule.pattern)
    if not p or not m:
        return False
    if rule.match_type == "exact":
        return m == p
    if rule.match_type == "starts_with":
        return m.startswith(p)
    return p in m


def ordered_rules(db: Session, enabled_only: bool = True) -> list[Rule]:
    q = select(Rule).order_by(Rule.position, Rule.id)
    if enabled_only:
        q = q.where(Rule.enabled.is_(True))
    return list(db.scalars(q))


def find_category(merchant: str, rules: list[Rule]) -> int | None:
    """First matching rule wins."""
    for rule in rules:
        if rule_matches(rule, merchant):
            return rule.category_id
    return None


def categorise(db: Session, expense: Expense, rules: list[Rule] | None = None) -> bool:
    """Set the expense's category from rules unless the user chose it by hand. Returns True if changed."""
    if expense.category_locked:
        return False
    cat = find_category(expense.merchant, rules if rules is not None else ordered_rules(db))
    if cat is not None and cat != expense.category_id:
        expense.category_id = cat
        return True
    return False


def apply_rules_to_all(db: Session) -> int:
    """Re-run rules over every expense whose category wasn't hand-picked. Returns number changed."""
    rules = ordered_rules(db)
    changed = 0
    for expense in db.scalars(select(Expense).where(Expense.category_locked.is_(False))):
        changed += categorise(db, expense, rules)
    db.commit()
    return changed


def next_position(db: Session) -> int:
    last = db.scalar(select(Rule.position).order_by(Rule.position.desc()).limit(1))
    return (last or 0) + 1


def remember_merchant(db: Session, merchant: str, category_id: int) -> bool:
    """Create (or retarget) a 'contains <merchant>' rule. Returns False if the merchant is blank.
    Caller commits."""
    pattern = normalize(merchant)
    if not pattern:
        return False
    from sqlalchemy import func

    # A whole merchant name is the most specific rule there is, so it goes to the TOP: otherwise a broader
    # rule above it (e.g. "GRAB" above "GRAB RIDE KIDS SCHOOL") would always win.
    top = (db.scalar(select(func.min(Rule.position))) or 1) - 1
    existing = db.scalar(select(Rule).where(func.upper(Rule.pattern) == pattern))
    if existing:
        existing.category_id, existing.enabled, existing.position = category_id, True, top
    else:
        db.add(Rule(pattern=pattern, match_type="contains", category_id=category_id, position=top))
    db.flush()
    return True
