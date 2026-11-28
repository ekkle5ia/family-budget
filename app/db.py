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


# Statement palette: the first five slots are validated for colour-blind separation in light and dark mode
# (see colors.py); later categories are always shown with their name, never colour alone.
DEFAULT_CATEGORIES = [
    ("Household", "#2448e5"),
    ("Groceries", "#f05a28"),
    ("Dining & Food Delivery", "#00a383"),
    ("Transport", "#e3a008"),
    ("Transfers", "#8b3fd9"),
    ("Utilities", "#ee7fac"),
    ("Bills & Subscriptions", "#6a4ce2"),
    ("Fuel & Parking", "#c46d00"),
    ("Shopping", "#ec4647"),
    ("Health", "#008a17"),
    ("Education", "#257de0"),
    ("Kids", "#f2a600"),
    ("Entertainment", "#d6457e"),
    ("Travel", "#0089a8"),
    ("Gifts & Donations", "#5f8a00"),
    ("Other", "#8a9099"),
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
