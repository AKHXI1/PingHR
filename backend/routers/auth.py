from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.config import COOKIE_SECURE, FREE_DAILY_CAP, PREMIUM_DAILY_CAP, SESSION_COOKIE_NAME, SESSION_TTL_DAYS
from backend.database import engine, get_db, safe_commit
from backend.models import User, UserAutopilotState, UserProfile, UserSecrets
from backend.security import (
    create_session,
    delete_session,
    get_current_user,
    hash_password,
    is_user_premium,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)


def _set_session_cookie(response: Response, raw_token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        max_age=SESSION_TTL_DAYS * 24 * 3600,
        path="/",
    )


def _user_payload(user: User) -> dict:
    prof = user.profile
    premium = is_user_premium(user)
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "plan": "premium" if premium else "free",
        "is_premium": premium,
        "premium_expires_at": user.premium_expires_at.isoformat(timespec="seconds") if user.premium_expires_at else None,
        "max_daily_cap": PREMIUM_DAILY_CAP if premium else FREE_DAILY_CAP,
        "onboarding_completed": bool(prof.onboarding_completed) if prof else False,
        "has_resume": bool(prof and (prof.resume_text or "").strip()),
        "resume_filename": prof.resume_filename if prof else "",
    }


def _run_auth_with_reconnect(db: Session, fn):
    for attempt in range(2):
        try:
            return fn()
        except OperationalError:
            try:
                db.rollback()
                engine.dispose()
            except Exception:
                pass
            if attempt >= 1:
                raise


@router.post("/register")
def register(payload: RegisterIn, response: Response, db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()
    if "@" not in clean_email or "." not in clean_email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    def _do_register():
        if db.query(User).filter(User.email == clean_email).first():
            raise HTTPException(status_code=409, detail="An account with this email already exists.")

        user = User(
            email=clean_email,
            full_name=payload.full_name.strip(),
            password_hash=hash_password(payload.password),
        )
        db.add(user)
        db.flush()

        db.add(UserProfile(
            user_id=user.id,
            full_name=user.full_name,
            contact_email=clean_email,
            smtp_user=clean_email,
        ))
        db.add(UserSecrets(user_id=user.id))
        db.add(UserAutopilotState(user_id=user.id))
        db.commit()
        db.refresh(user)

        token = create_session(db, user.id)
        return token, _user_payload(user)

    token, user_out = _run_auth_with_reconnect(db, _do_register)
    _set_session_cookie(response, token)
    return {"ok": True, "user": user_out}


@router.post("/login")
def login(payload: LoginIn, response: Response, db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()

    def _do_login():
        user = db.query(User).filter(User.email == clean_email).first()
        if not user or not verify_password(payload.password, user.password_hash):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")
        if not getattr(user, "is_active", True):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your account has been suspended. Contact admin.")

        token = create_session(db, user.id)
        return token, _user_payload(user)

    token, user_out = _run_auth_with_reconnect(db, _do_login)
    _set_session_cookie(response, token)
    return {"ok": True, "user": user_out}


@router.post("/logout")
def logout(
    response: Response,
    session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    db: Session = Depends(get_db),
):
    delete_session(db, session_token)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(current_user: User = Depends(get_current_user)):
    return {"user": _user_payload(current_user)}
