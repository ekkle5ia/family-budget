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
