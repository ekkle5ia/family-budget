from pathlib import Path

from fastapi.templating import Jinja2Templates

from .formatting import format_rupiah

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["rupiah"] = format_rupiah


def pop_flash(request):
    return request.session.pop("flash", None)


templates.env.globals["pop_flash"] = pop_flash
