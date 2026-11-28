from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database import get_db, safe_commit
from backend.models import Feedback, User
from backend.security import get_current_user

router = APIRouter(prefix="/api/feedback", tags=["feedback"])

VALID_CATEGORIES = ("general", "bug", "feature", "premium_request")


class FeedbackIn(BaseModel):
    category: str = "general"
    rating: int = Field(default=5, ge=1, le=5)
    subject: str = Field(min_length=2, max_length=200)
    message: str = Field(min_length=4, max_length=4000)


def _serialize_feedback(fb: Feedback) -> dict:
    return {
        "id": fb.id,
        "category": fb.category,
        "rating": fb.rating,
        "subject": fb.subject,
        "message": fb.message,
        "status": fb.status,
        "admin_reply": fb.admin_reply,
        "replied_at": fb.replied_at.isoformat(timespec="seconds") if fb.replied_at else "",
        "created_at": fb.created_at.isoformat(timespec="seconds") if fb.created_at else "",
    }


@router.get("")
def list_my_feedback(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Feedback)
        .filter(Feedback.user_id == current_user.id)
        .order_by(Feedback.created_at.desc(), Feedback.id.desc())
        .all()
    )
    return {"items": [_serialize_feedback(r) for r in rows]}


@router.post("")
def submit_feedback(payload: FeedbackIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cat = payload.category.strip().lower()
    if cat not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail="Invalid feedback category.")
    fb = Feedback(
        user_id=current_user.id,
        category=cat,
        rating=payload.rating,
        subject=payload.subject.strip(),
        message=payload.message.strip(),
        status="new",
    )
    db.add(fb)
    safe_commit(db)
    db.refresh(fb)
    return {"ok": True, "item": _serialize_feedback(fb)}
