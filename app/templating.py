from pathlib import Path

from fastapi.templating import Jinja2Templates

from .colors import cat_vars
from .formatting import format_rupiah

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["rupiah"] = format_rupiah
templates.env.filters["catvars"] = cat_vars


def pop_flash(request):
    return request.session.pop("flash", None)


templates.env.globals["pop_flash"] = pop_flash


def plain_number(amount: int | None) -> str:
    """12415800 -> "12.415.800" (no currency prefix, for ledger columns)."""
    return "" if amount is None else f"{amount:,}".replace(",", ".")


templates.env.filters["num"] = plain_number
