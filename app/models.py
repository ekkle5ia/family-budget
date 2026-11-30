from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    color: Mapped[str] = mapped_column(String(7), default="#757575")
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    # e.g. e-wallet top-ups or transfers between own accounts: listed, but not counted in totals/reports.
    exclude_from_totals: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    # Whole rupiah. BCA amounts always end in .00, so integers avoid float rounding.
    amount: Mapped[int] = mapped_column(Integer)
    merchant: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), index=True)
    # "manual" or "email"; email_kind is "credit_card" | "transfer" | "qris" etc.
    source: Mapped[str] = mapped_column(String(20), default="manual")
    email_kind: Mapped[str | None] = mapped_column(String(30))
    # Unique fingerprint (e.g. BCA reference no. or Gmail Message-ID) so re-reading an email never duplicates it.
    external_ref: Mapped[str | None] = mapped_column(String(200), unique=True)
    # True when the user picked the category by hand, so rule re-runs won't overwrite it.
    category_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    category: Mapped[Category | None] = relationship(lazy="joined")


class Rule(Base):
    """Merchant -> category rule. Lowest `position` is checked first; first match wins."""
    __tablename__ = "rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    pattern: Mapped[str] = mapped_column(String(200))
    match_type: Mapped[str] = mapped_column(String(20), default="contains")  # contains | starts_with | exact
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    category: Mapped[Category] = relationship(lazy="joined")


class ProcessedEmail(Base):
    """Log of every bank email the poller has looked at, so each is handled exactly once."""
    __tablename__ = "processed_emails"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[str] = mapped_column(String(300), unique=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime)
    subject: Mapped[str] = mapped_column(String(300), default="")
    # imported | duplicate | skipped | rejected | error
    status: Mapped[str] = mapped_column(String(20))
    detail: Mapped[str] = mapped_column(Text, default="")
    expense_id: Mapped[int | None] = mapped_column(ForeignKey("expenses.id", ondelete="SET NULL"))
    processed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MerchantSuggestion(Base):
    """An AI-suggested category for a merchant that has no rule yet. Suggestions only: a person
    accepts one (which creates a rule) or dismisses it."""
    __tablename__ = "merchant_suggestions"

    id: Mapped[int] = mapped_column(primary_key=True)
    merchant_key: Mapped[str] = mapped_column(String(200), unique=True)  # normalised merchant name
    merchant: Mapped[str] = mapped_column(String(200))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))
    confidence: Mapped[str] = mapped_column(String(10), default="")       # high | medium | low
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(12), default="pending")    # pending | dismissed | unknown | failed
    used_web: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    category: Mapped[Category | None] = relationship(lazy="joined")
