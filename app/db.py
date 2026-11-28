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


# Starter rules for common Indonesian merchants (editable/deletable in Settings).
DEFAULT_RULES = [
    ("INDOMARET", "Groceries"), ("ALFAMART", "Groceries"), ("ALFAMIDI", "Groceries"),
    ("SUPERINDO", "Groceries"), ("TRANSMART", "Groceries"), ("LOTTE MART", "Groceries"),
    ("HYPERMART", "Groceries"), ("RANCH MARKET", "Groceries"),
    ("PERTAMINA", "Fuel & Parking"), ("SHELL", "Fuel & Parking"), ("PARKIR", "Fuel & Parking"),
    ("PLN", "Utilities"), ("PDAM", "Utilities"),
    # Food delivery first: rules are checked top-down and "GRABFOOD" also contains "GRAB".
    ("GRABFOOD", "Dining & Food Delivery"), ("GOFOOD", "Dining & Food Delivery"),
    ("SHOPEEFOOD", "Dining & Food Delivery"),
    ("GRAB", "Transport"), ("GOJEK", "Transport"),
    ("VISIONET", "Transfers"),  # OVO top-ups appear as "PT VISIONET INTERNASIONAL / OVO"
]


def _add_missing_columns() -> None:
    """Lightweight auto-migration: add columns introduced by app updates to existing SQLite tables,
    so upgrading the container keeps your data. (Only additive changes are handled.)"""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col.type.compile(engine.dialect)}'
                if col.server_default is not None:
                    ddl += f" DEFAULT {col.server_default.arg}"
                conn.execute(text(ddl))


def init_db() -> None:
    from .models import Category, Rule  # noqa: F401  (registers tables)

    Base.metadata.create_all(engine)
    _add_missing_columns()
    with SessionLocal() as s:
        if s.scalar(select(Category.id).limit(1)) is None:
            s.add_all(Category(name=n, color=c) for n, c in DEFAULT_CATEGORIES)
            s.flush()
            ids = {c.name: c.id for c in s.scalars(select(Category))}
            s.add_all(Rule(pattern=p, match_type="contains", category_id=ids[cat], position=i)
                      for i, (p, cat) in enumerate(DEFAULT_RULES, start=1))
            s.commit()
