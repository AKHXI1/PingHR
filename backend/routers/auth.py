from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.config import COOKIE_SECURE, SESSION_COOKIE_NAME, SESSION_TTL_DAYS
from backend.database import get_db
from backend.models import User, UserAutopilotState, UserProfile, UserSecrets
from backend.security import (
    create_session,
    delete_session,
    get_current_user,
    hash_password,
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
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "onboarding_completed": bool(prof.onboarding_completed) if prof else False,
        "has_resume": bool(prof and (prof.resume_text or "").strip()),
        "resume_filename": prof.resume_filename if prof else "",
    }


@router.post("/register")
def register(payload: RegisterIn, response: Response, db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()
    if "@" not in clean_email or "." not in clean_email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")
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
    _set_session_cookie(response, token)
    return {"ok": True, "user": _user_payload(user)}


@router.post("/login")
def login(payload: LoginIn, response: Response, db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == clean_email).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

    token = create_session(db, user.id)
    _set_session_cookie(response, token)
    return {"ok": True, "user": _user_payload(user)}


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
