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
