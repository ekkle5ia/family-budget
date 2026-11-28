from collections.abc import Iterator

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from . import config

engine = create_engine(
    config.DATABASE_URL,
    connect_args={"check_same_thread": False} if config.DATABASE_URL.startswith("sqlite") else {},
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    if config.DATABASE_URL.startswith("sqlite"):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")  # safe concurrent reads while the email poller writes
        cur.close()


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:
        yield session


DEFAULT_CATEGORIES = [
    ("Groceries", "#2e7d32"),
    ("Dining & Food Delivery", "#ef6c00"),
    ("Transport", "#1565c0"),
    ("Fuel & Parking", "#4527a0"),
    ("Utilities", "#00838f"),
    ("Bills & Subscriptions", "#6a1b9a"),
    ("Shopping", "#c2185b"),
    ("Health", "#d32f2f"),
    ("Education", "#283593"),
    ("Kids", "#f9a825"),
    ("Household", "#5d4037"),
    ("Entertainment", "#ad1457"),
    ("Travel", "#0277bd"),
    ("Gifts & Donations", "#558b2f"),
    ("Transfers", "#546e7a"),
    ("Other", "#757575"),
]


def init_db() -> None:
    from .models import Category  # noqa: F401  (registers tables)

    Base.metadata.create_all(engine)
    with SessionLocal() as s:
        if s.scalar(select(Category.id).limit(1)) is None:
            s.add_all(Category(name=n, color=c) for n, c in DEFAULT_CATEGORIES)
            s.commit()
