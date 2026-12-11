"""Settings from environment variables."""
import os


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


DATABASE_URL = os.environ.get("LOGBOOK_DATABASE_URL", "")
SECRET_KEY = os.environ.get("LOGBOOK_SECRET_KEY", "")
# Set to 0 only for local development without HTTPS.
COOKIE_SECURE = os.environ.get("LOGBOOK_COOKIE_SECURE", "1") != "0"
ISSUER = os.environ.get("LOGBOOK_TOTP_ISSUER", "Agent Logbook")

SESSION_HOURS = _int("LOGBOOK_SESSION_HOURS", 8)
PENDING_MINUTES = 10        # time between password and TOTP code
MAX_FAILED = 5              # failed attempts before lockout
LOCK_MINUTES = 15
MIN_PASSWORD = 12
RECOVERY_CODES = 10

MAX_INGEST_MB = _int("LOGBOOK_MAX_INGEST_MB", 32)   # decompressed size of one upload


def check() -> None:
    if not DATABASE_URL or len(SECRET_KEY) < 32:
        raise RuntimeError("LOGBOOK_DATABASE_URL and LOGBOOK_SECRET_KEY (at least 32 characters) must be set.")
