"""Turn parsed bank emails into Expense rows (shared by the paste-import page and the IMAP poller)."""
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .bca_parser import ParsedExpense
from .models import Expense
from .rules import categorise


def record_parsed(db: Session, parsed: ParsedExpense) -> tuple[Expense, bool]:
    """Save a parsed expense. Returns (expense, created). Re-importing the same BCA reference
    number returns the existing row instead of creating a duplicate."""
    existing = db.scalar(select(Expense).where(Expense.external_ref == parsed.external_ref))
    if existing:
        return existing, False
    expense = Expense(
        occurred_at=parsed.occurred_at,
        amount=parsed.amount,
        merchant=parsed.merchant,
        description=parsed.description,
        source="email",
        email_kind=parsed.kind,
        external_ref=parsed.external_ref,
    )
    categorise(db, expense)
    db.add(expense)
    try:
        db.commit()
    except IntegrityError:  # a concurrent import beat us to it
        db.rollback()
        return db.scalar(select(Expense).where(Expense.external_ref == parsed.external_ref)), False
    return expense, True
