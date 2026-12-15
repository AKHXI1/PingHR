import base64
import hashlib
import os
import secrets
from pathlib import Path
from cryptography.fernet import Fernet

ROOT_DIR = Path(__file__).resolve().parent.parent
try:
    from dotenv import load_dotenv

    load_dotenv(ROOT_DIR / ".env", override=False)
except Exception:
    pass
IS_VERCEL = os.environ.get("VERCEL", "").strip().lower() in ("1", "true", "yes")
DEFAULT_DATA_DIR = Path("/tmp/pinghr_data") if IS_VERCEL else (ROOT_DIR / "data")
DATA_DIR = Path(os.environ.get("JOBPILOT_DATA_DIR") or DEFAULT_DATA_DIR)
UPLOADS_DIR = DATA_DIR / "uploads"
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

_raw_db_url = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{(DATA_DIR / 'jobpilot.db').as_posix()}",
).strip()
if _raw_db_url.startswith("postgres://"):
    _raw_db_url = "postgresql://" + _raw_db_url[len("postgres://"):]
DATABASE_URL = _raw_db_url

SESSION_COOKIE_NAME = "jobpilot_session"
ADMIN_SESSION_COOKIE_NAME = "pinghr_admin_session"
SESSION_TTL_DAYS = 14
MAX_RESUME_BYTES = 3 * 1024 * 1024  # 3 MB (compressed in DB)

FREE_DAILY_CAP = 5
PREMIUM_DAILY_CAP = 100
PREMIUM_SOURCES = ("workday", "smartrecruiters", "greenhouse", "lever", "ashby")


def _load_or_create_admin_password() -> tuple[str, bool]:
    env_pwd = os.environ.get("ADMIN_PASSWORD", "").strip()
    if env_pwd:
        return env_pwd, False
    pwd_file = DATA_DIR / ".admin_password"
    if pwd_file.exists():
        raw = pwd_file.read_text(encoding="utf-8").strip()
        if raw:
            return raw, False
    generated = secrets.token_urlsafe(12)
    pwd_file.write_text(generated, encoding="utf-8")
    return generated, True


ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
ADMIN_PASSWORD, ADMIN_PASSWORD_GENERATED = _load_or_create_admin_password()


def _normalize_fernet_key(raw_key: str) -> bytes:
    """Accept either a valid Fernet key or any arbitrary secret passphrase (e.g. Render generateValue)."""
    candidate = raw_key.strip().encode("utf-8")
    try:
        Fernet(candidate)
        return candidate
    except Exception:
        return base64.urlsafe_b64encode(hashlib.sha256(candidate).digest())


def _load_or_create_fernet_key() -> bytes:
    env_key = os.environ.get("APP_SECRET_KEY", "").strip()
    if env_key:
        return _normalize_fernet_key(env_key)
    key_file = DATA_DIR / ".app_secret"
    if key_file.exists():
        raw = key_file.read_text(encoding="utf-8").strip()
        if raw:
            return _normalize_fernet_key(raw)
    generated = Fernet.generate_key()
    key_file.write_text(generated.decode("utf-8"), encoding="utf-8")
    return generated


FERNET_KEY = _load_or_create_fernet_key()
_raw_cookie_secure = os.environ.get("COOKIE_SECURE", "").strip()
COOKIE_SECURE = (_raw_cookie_secure.lower() in ("1", "true", "yes")) if _raw_cookie_secure else IS_VERCEL
FRONTEND_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "FRONTEND_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8765,http://127.0.0.1:8765",
    ).split(",")
    if o.strip()
]

GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_OAUTH_REDIRECT_URI = os.environ.get("GOOGLE_OAUTH_REDIRECT_URI", "").strip()
GOOGLE_OAUTH_SCOPES = (
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
)


def is_google_oauth_configured() -> bool:
    """Return True when server-side Google OAuth client credentials are present."""
    return bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)
