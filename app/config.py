"""App configuration, read from environment variables (set them in the Unraid template)."""
import os
import secrets
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR / 'budget.db'}")

# Shared household password. Required in production; a dev default keeps local runs easy.
APP_PASSWORD = os.environ.get("APP_PASSWORD", "changeme")

TIMEZONE = os.environ.get("TZ", "Asia/Jakarta")


def _load_secret_key() -> str:
    """Use SECRET_KEY if given, else generate one once and keep it in the data volume
    so logins survive container restarts."""
    if key := os.environ.get("SECRET_KEY"):
        return key
    key_file = DATA_DIR / ".secret_key"
    if key_file.exists():
        return key_file.read_text().strip()
    key = secrets.token_urlsafe(48)
    key_file.write_text(key)
    key_file.chmod(0o600)
    return key


SECRET_KEY = _load_secret_key()


# ---- Gmail / IMAP (Step 5) ----
IMAP_HOST = os.environ.get("IMAP_HOST", "imap.gmail.com")
IMAP_USER = os.environ.get("IMAP_USER", "")
IMAP_PASSWORD = os.environ.get("IMAP_PASSWORD", "").replace(" ", "")  # Google shows app passwords in groups of 4
# Folder to search. Empty = auto-detect Gmail's "All Mail" (works whatever language Gmail is set to),
# so emails that a filter archived or labelled are still found.
IMAP_FOLDER = os.environ.get("IMAP_FOLDER", "")
ALLOWED_SENDERS = {s.strip().lower() for s in os.environ.get("ALLOWED_SENDERS", "bca@bca.co.id").split(",") if s.strip()}
IMPORT_SINCE = os.environ.get("IMPORT_SINCE", "2026-11-25")  # first run imports emails from this date
POLL_MINUTES = max(1, int(os.environ.get("POLL_MINUTES", "60")))
# Require Gmail's DKIM/DMARC verdict to confirm the email really came from the sender's domain.
REQUIRE_EMAIL_AUTH = os.environ.get("REQUIRE_EMAIL_AUTH", "true").lower() not in ("0", "false", "no")

# ---- AI category suggestions ----
# Enabled when ANTHROPIC_API_KEY is set. Only the merchant name (and, for QRIS, the merchant's city) is sent.
AI_SUGGESTIONS = bool(os.environ.get("ANTHROPIC_API_KEY"))
AI_MODEL = os.environ.get("AI_MODEL", "claude-opus-5-5")
AI_DAILY_LIMIT = int(os.environ.get("AI_DAILY_LIMIT", "30"))  # max merchant look-ups per day (cost guard)
