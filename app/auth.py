import hmac

from fastapi import Request
from fastapi.responses import RedirectResponse

from . import config

PUBLIC_PATHS = ("/login", "/static", "/healthz")


def check_password(candidate: str) -> bool:
    return hmac.compare_digest(candidate.encode(), config.APP_PASSWORD.encode())


async def require_login(request: Request, call_next):
    """Middleware: every page except the public ones needs the shared login."""
    if request.url.path.startswith(PUBLIC_PATHS) or request.session.get("auth"):
        return await call_next(request)
    return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
