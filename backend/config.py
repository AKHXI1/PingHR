import os
from pathlib import Path
from cryptography.fernet import Fernet

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("JOBPILOT_DATA_DIR", ROOT_DIR / "data"))
UPLOADS_DIR = DATA_DIR / "uploads"
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{(DATA_DIR / 'jobpilot.db').as_posix()}",
)

SESSION_COOKIE_NAME = "jobpilot_session"
SESSION_TTL_DAYS = 14
MAX_RESUME_BYTES = 8 * 1024 * 1024  # 8 MB


def _load_or_create_fernet_key() -> bytes:
    env_key = os.environ.get("APP_SECRET_KEY", "").strip()
    if env_key:
        return env_key.encode("utf-8")
    key_file = DATA_DIR / ".app_secret"
    if key_file.exists():
        raw = key_file.read_text(encoding="utf-8").strip()
        if raw:
            return raw.encode("utf-8")
    generated = Fernet.generate_key()
    key_file.write_text(generated.decode("utf-8"), encoding="utf-8")
    return generated


FERNET_KEY = _load_or_create_fernet_key()
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").lower() in ("1", "true", "yes")
FRONTEND_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "FRONTEND_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8765,http://127.0.0.1:8765",
    ).split(",")
    if o.strip()
]
