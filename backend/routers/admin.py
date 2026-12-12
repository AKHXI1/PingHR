import hmac
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.config import (
    ADMIN_PASSWORD,
    ADMIN_SESSION_COOKIE_NAME,
    ADMIN_USERNAME,
    COOKIE_SECURE,
)
from backend.database import get_db, safe_commit
from backend.models import (
    BouncedEmail,
    Feedback,
    JobListing,
    User,
    UserAutopilotState,
    UserDismissedJob,
    UserJob,
    UserProfile,
    UserSecrets,
    utcnow,
)
from backend.security import (
    create_admin_token,
    get_current_admin,
    hash_password,
    is_user_premium,
)
from backend.services.autopilot import autopilot_manager
from backend.services.outreach import applied_today_count
from backend.services.storage import prune_compact_storage

router = APIRouter(prefix="/api/admin", tags=["admin"])


class AdminLoginIn(BaseModel):
    username: str
    password: str


@router.post("/login")
def admin_login(payload: AdminLoginIn, response: Response):
    u_ok = hmac.compare_digest(payload.username.strip(), ADMIN_USERNAME)
    p_ok = hmac.compare_digest(payload.password, ADMIN_PASSWORD)
    if not (u_ok and p_ok):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid admin credentials.")
    token = create_admin_token(ADMIN_USERNAME)
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        max_age=7 * 24 * 3600,
        path="/",
    )
    return {"ok": True, "username": ADMIN_USERNAME}


@router.post("/logout")
def admin_logout(response: Response):
    response.delete_cookie(key=ADMIN_SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def admin_me(admin_user: str = Depends(get_current_admin)):
    return {"ok": True, "username": admin_user}


@router.get("/overview")
def admin_overview(admin_user: str = Depends(get_current_admin), db: Session = Depends(get_db)):
    users = db.query(User).all()
    premium_cnt = sum(1 for u in users if is_user_premium(u))
    suspended_cnt = sum(1 for u in users if not getattr(u, "is_active", True))
    return {
        "total_users": len(users),
        "premium_users": premium_cnt,
        "free_users": len(users) - premium_cnt,
        "suspended_users": suspended_cnt,
        "total_listings": db.query(JobListing).count(),
        "total_applications": db.query(UserJob).filter(UserJob.status.in_(["applied", "interview", "offer", "rejected"])).count(),
        "total_bounced_kept": db.query(UserJob).filter(UserJob.status == "bounced").count(),
        "total_bounced_emails": db.query(BouncedEmail).count(),
        "total_dismissed_compact": db.query(UserDismissedJob).count(),
        "open_feedback": db.query(Feedback).filter(Feedback.status != "resolved").count(),
        "premium_requests": db.query(Feedback).filter(Feedback.category == "premium_request", Feedback.status != "resolved").count(),
    }


@router.post("/compact-storage")
def admin_compact_storage(admin_user: str = Depends(get_current_admin), db: Session = Depends(get_db)):
    stats = prune_compact_storage(db, user_id=None, force=True)
    return {"ok": True, **stats}


def _serialize_admin_user(db: Session, u: User) -> dict:
    prof = u.profile
    jobs_cnt = db.query(UserJob).filter(UserJob.user_id == u.id).count()
    applied_cnt = (
        db.query(UserJob)
        .filter(UserJob.user_id == u.id, UserJob.status.in_(["applied", "interview", "offer", "rejected"]))
        .count()
    )
    return {
        "id": u.id,
        "email": u.email,
        "full_name": u.full_name,
        "plan": u.plan,
        "is_premium": is_user_premium(u),
        "premium_expires_at": u.premium_expires_at.strftime("%Y-%m-%d") if u.premium_expires_at else "",
        "is_active": bool(getattr(u, "is_active", True)),
        "admin_note": u.admin_note or "",
        "created_at": u.created_at.isoformat(timespec="seconds") if u.created_at else "",
        "has_resume": bool(prof and (prof.resume_text or "").strip()),
        "jobs_matched": jobs_cnt,
        "applications_sent": applied_cnt,
        "applied_today": applied_today_count(db, u.id),
    }


@router.get("/users")
def list_users(admin_user: str = Depends(get_current_admin), db: Session = Depends(get_db)):
    users = db.query(User).order_by(User.id.desc()).all()
    return {"users": [_serialize_admin_user(db, u) for u in users]}


class AdminCreateUserIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=150)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=6, max_length=128)
    plan: str = "premium"
    premium_expires_at: str | None = None
    admin_note: str = ""


def _parse_expiry(raw: str | None):
    val = (raw or "").strip()
    if not val:
        return None
    try:
        return datetime.strptime(val[:10], "%Y-%m-%d").replace(hour=23, minute=59, second=59)
    except ValueError:
        raise HTTPException(status_code=400, detail="premium_expires_at must be YYYY-MM-DD")


@router.post("/users")
def admin_create_user(payload: AdminCreateUserIn, admin_user: str = Depends(get_current_admin), db: Session = Depends(get_db)):
    clean_email = payload.email.strip().lower()
    if "@" not in clean_email:
        raise HTTPException(status_code=400, detail="Invalid email address.")
    if db.query(User).filter(User.email == clean_email).first():
        raise HTTPException(status_code=409, detail="User with this email already exists.")
    plan = "premium" if payload.plan == "premium" else "free"
    user = User(
        email=clean_email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        plan=plan,
        premium_expires_at=_parse_expiry(payload.premium_expires_at) if plan == "premium" else None,
        is_active=True,
        admin_note=payload.admin_note.strip(),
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
    safe_commit(db)
    db.refresh(user)
    return {"ok": True, "user": _serialize_admin_user(db, user)}


class AdminUpdateUserIn(BaseModel):
    plan: str | None = None
    premium_expires_at: str | None = None
    is_active: bool | None = None
    admin_note: str | None = None


@router.put("/users/{user_id}")
def admin_update_user(user_id: int, payload: AdminUpdateUserIn, admin_user: str = Depends(get_current_admin), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if payload.plan is not None:
        if payload.plan not in ("free", "premium"):
            raise HTTPException(status_code=400, detail="plan must be 'free' or 'premium'")
        user.plan = payload.plan
        if payload.plan == "free":
            user.premium_expires_at = None
            autopilot_manager.get_worker(user.id).stop()
    if payload.premium_expires_at is not None:
        user.premium_expires_at = _parse_expiry(payload.premium_expires_at)
    if payload.is_active is not None:
        user.is_active = bool(payload.is_active)
        if not user.is_active:
            autopilot_manager.get_worker(user.id).stop()
    if payload.admin_note is not None:
        user.admin_note = payload.admin_note.strip()
    safe_commit(db)
    db.refresh(user)
    return {"ok": True, "user": _serialize_admin_user(db, user)}


@router.get("/feedback")
def admin_list_feedback(
    status_filter: str = "",
    category_filter: str = "",
    admin_user: str = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    q = db.query(Feedback, User).join(User, Feedback.user_id == User.id)
    if status_filter:
        q = q.filter(Feedback.status == status_filter)
    if category_filter:
        q = q.filter(Feedback.category == category_filter)
    rows = q.order_by(Feedback.created_at.desc(), Feedback.id.desc()).all()
    items = [
        {
            "id": fb.id,
            "user_id": u.id,
            "user_name": u.full_name,
            "user_email": u.email,
            "user_plan": "premium" if is_user_premium(u) else "free",
            "category": fb.category,
            "rating": fb.rating,
            "subject": fb.subject,
            "message": fb.message,
            "status": fb.status,
            "admin_reply": fb.admin_reply,
            "replied_at": fb.replied_at.isoformat(timespec="seconds") if fb.replied_at else "",
            "created_at": fb.created_at.isoformat(timespec="seconds") if fb.created_at else "",
        }
        for fb, u in rows
    ]
    return {"items": items}


class AdminFeedbackUpdateIn(BaseModel):
    status: str | None = None
    admin_reply: str | None = None


@router.put("/feedback/{feedback_id}")
def admin_update_feedback(
    feedback_id: int,
    payload: AdminFeedbackUpdateIn,
    admin_user: str = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    fb = db.query(Feedback).filter(Feedback.id == feedback_id).first()
    if not fb:
        raise HTTPException(status_code=404, detail="Feedback not found")
    if payload.status is not None:
        if payload.status not in ("new", "in_review", "resolved"):
            raise HTTPException(status_code=400, detail="Invalid status")
        fb.status = payload.status
    if payload.admin_reply is not None:
        fb.admin_reply = payload.admin_reply.strip()
        if fb.admin_reply:
            fb.replied_at = utcnow()
    safe_commit(db)
    return {"ok": True}
