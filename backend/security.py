import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Cookie, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.config import (
    ADMIN_SESSION_COOKIE_NAME,
    ADMIN_USERNAME,
    FERNET_KEY,
    FREE_DAILY_CAP,
    PREMIUM_DAILY_CAP,
    SESSION_COOKIE_NAME,
    SESSION_TTL_DAYS,
)
from backend.database import get_db, safe_commit
from backend.models import User, UserSession

_FERNET = Fernet(FERNET_KEY)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ----------------------------------------------------------------- password hashing (stdlib scrypt)
def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt, expected_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


# ----------------------------------------------------------------- secret encryption at rest
def encrypt_secret(plaintext: str) -> str:
    clean = (plaintext or "").strip()
    if not clean:
        return ""
    return _FERNET.encrypt(clean.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str) -> str:
    if not ciphertext:
        return ""
    try:
        return _FERNET.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


# ----------------------------------------------------------------- sessions
def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_session(db: Session, user_id: int) -> str:
    raw_token = secrets.token_urlsafe(32)
    sess = UserSession(
        token_hash=_hash_token(raw_token),
        user_id=user_id,
        expires_at=utcnow() + timedelta(days=SESSION_TTL_DAYS),
    )
    db.add(sess)
    db.commit()
    return raw_token


def delete_session(db: Session, raw_token: str | None) -> None:
    if not raw_token:
        return
    db.query(UserSession).filter(UserSession.token_hash == _hash_token(raw_token)).delete()
    db.commit()


def get_current_user(
    session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    db: Session = Depends(get_db),
) -> User:
    if not session_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    sess = (
        db.query(UserSession)
        .filter(UserSession.token_hash == _hash_token(session_token))
        .first()
    )
    if not sess or sess.expires_at < utcnow():
        if sess:
            db.delete(sess)
            db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    user = db.query(User).filter(User.id == sess.user_id).first()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    if not getattr(user, "is_active", True):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your account has been suspended. Contact support.")
    return user


# ----------------------------------------------------------------- plan & admin auth
def is_user_premium(user: User) -> bool:
    if not user or getattr(user, "plan", "free") != "premium":
        return False
    exp = getattr(user, "premium_expires_at", None)
    if exp is not None and exp < utcnow():
        return False
    return True


def effective_daily_cap(user: User, requested_cap: int | None = None) -> int:
    limit = PREMIUM_DAILY_CAP if is_user_premium(user) else FREE_DAILY_CAP
    if requested_cap is None:
        return limit
    return max(1, min(limit, int(requested_cap)))


def create_admin_token(username: str = ADMIN_USERNAME) -> str:
    exp_ts = int((utcnow() + timedelta(days=7)).timestamp())
    msg = f"{username}:{exp_ts}".encode("utf-8")
    sig = hmac.new(FERNET_KEY, msg, hashlib.sha256).hexdigest()
    return f"{username}:{exp_ts}:{sig}"


def verify_admin_token(token: str | None) -> str | None:
    if not token:
        return None
    try:
        username, exp_s, sig = token.split(":", 2)
        if int(exp_s) < int(utcnow().timestamp()):
            return None
        msg = f"{username}:{exp_s}".encode("utf-8")
        expected = hmac.new(FERNET_KEY, msg, hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig, expected):
            return username
    except Exception:
        return None
    return None


def get_current_admin(
    admin_token: str | None = Cookie(default=None, alias=ADMIN_SESSION_COOKIE_NAME),
) -> str:
    username = verify_admin_token(admin_token)
    if not username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin authentication required")
    return username
