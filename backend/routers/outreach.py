from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db, safe_commit
from backend.models import BouncedEmail, User, UserProfile, UserSecrets
from backend.security import decrypt_secret, effective_daily_cap, get_current_user, is_user_premium
from backend.services.autopilot import autopilot_manager
from backend.services.outreach import apply_user_jobs_batch, check_user_replies, get_radar_hubs

router = APIRouter(prefix="/api/outreach", tags=["outreach"])


def _secrets_dict(sec: UserSecrets | None) -> dict:
    if not sec:
        return {}
    return {
        "smtp_password": decrypt_secret(sec.smtp_password_enc),
        "gmail_bridge_url": decrypt_secret(getattr(sec, "gmail_bridge_url_enc", "")),
        "brevo_api_key": decrypt_secret(getattr(sec, "brevo_api_key_enc", "")),
        "resend_api_key": decrypt_secret(getattr(sec, "resend_api_key_enc", "")),
        "gemini_api_key": decrypt_secret(sec.gemini_api_key_enc),
        "anthropic_api_key": decrypt_secret(sec.anthropic_api_key_enc),
        "adzuna_app_id": decrypt_secret(sec.adzuna_app_id_enc),
        "adzuna_app_key": decrypt_secret(sec.adzuna_app_key_enc),
    }


class ApplyBatchIn(BaseModel):
    ids: list[int]
    ignore_limit: bool = False
    dedupe_domain: bool = True
    refresh_content: bool = True


@router.post("/apply-batch")
def apply_batch(payload: ApplyBatchIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    premium = is_user_premium(current_user)
    if not premium and len(payload.ids) > 1:
        raise HTTPException(
            status_code=403,
            detail="Bulk email sending is a Premium feature. Free accounts can send 1 application at a time.",
        )
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    try:
        res = apply_user_jobs_batch(
            db, current_user.id, prof, _secrets_dict(sec), payload.ids,
            ignore_limit=payload.ignore_limit if premium else False,
            dedupe_domain=payload.dedupe_domain,
            verify_mx=bool(prof.verify_mx) if prof else True,
            refresh_content=payload.refresh_content,
            max_per_day_override=effective_daily_cap(current_user, prof.max_per_day if prof else None),
            allow_ai=premium,
        )
        return {"ok": True, **res}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/check-replies")
def check_replies(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    try:
        return {"ok": True, **check_user_replies(db, current_user.id, prof, _secrets_dict(sec))}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/autopilot")
def get_autopilot_state(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    worker = autopilot_manager.get_worker(current_user.id)
    bounced = [
        {"email": b.email, "reason": b.reason}
        for b in db.query(BouncedEmail).filter(BouncedEmail.user_id == current_user.id).order_by(BouncedEmail.email).all()
    ]
    return {
        "autopilot": worker.status(),
        "bounced": bounced,
        "radar": get_radar_hubs(),
    }


class AutopilotActionIn(BaseModel):
    action: str = "status"
    interval_min: int | None = None
    max_per_cycle: int | None = None
    regions: list[str] | None = None
    role: str | None = None
    weekend_policy: str | None = None


@router.post("/autopilot")
def control_autopilot(payload: AutopilotActionIn, current_user: User = Depends(get_current_user)):
    if payload.action in ("start", "run_once") and not is_user_premium(current_user):
        raise HTTPException(
            status_code=403,
            detail="24/7 Autopilot is a Premium feature. Request Premium access in the Feedback tab!",
        )
    worker = autopilot_manager.get_worker(current_user.id)
    if payload.action == "start":
        st = worker.start(
            interval_min=payload.interval_min,
            max_per_cycle=payload.max_per_cycle,
            regions=payload.regions,
            role=payload.role,
            weekend_policy=payload.weekend_policy,
        )
        return {"ok": True, "message": "24/7 Autopilot started.", "autopilot": st}
    if payload.action == "stop":
        st = worker.stop()
        return {"ok": True, "message": "Autopilot paused.", "autopilot": st}
    if payload.action == "run_once":
        res = worker.run_once_async(
            regions=payload.regions,
            role=payload.role,
            max_per_cycle=payload.max_per_cycle,
            weekend_policy=payload.weekend_policy,
        )
        return {"ok": True, **res, "autopilot": worker.status()}
    return {"ok": True, "autopilot": worker.status()}


@router.delete("/bounced/{email_addr}")
def unquarantine_email(email_addr: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.query(BouncedEmail).filter(
        BouncedEmail.user_id == current_user.id,
        BouncedEmail.email == email_addr.strip().lower(),
    ).delete()
    safe_commit(db)
    return {"ok": True}
