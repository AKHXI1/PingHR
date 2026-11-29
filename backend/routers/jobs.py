import csv
import io
import json
from collections import Counter
from datetime import date, timedelta
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database import get_db, safe_commit
from backend.models import JobListing, SentHash, User, UserJob, UserProfile, UserSecrets, utcnow
from backend.security import decrypt_secret, effective_daily_cap, get_current_user, is_user_premium
from backend.services.autopilot import autopilot_manager
from backend.services.form_filler import auto_fill_application_form, build_applicant_kit
from backend.services.matcher import generate_cover_letter, get_profile_skills
from backend.services.outreach import (
    analyze_and_recover_bounced_jobs,
    applied_today_count,
    audit_user_mx_queue,
    discover_and_assign_hr_email,
    get_radar_hubs,
    get_region_schedule_info,
    verify_email_deliverability,
)
from backend.services.scraper import (
    REGION_DEFS,
    ROLE_PRESETS,
    fetch_and_score_for_user,
    rescore_user_jobs,
    seed_partners_for_user,
)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

VALID_STATUSES = ("new", "applied", "interview", "offer", "rejected", "skip", "bounced")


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
        "jsearch_api_key": decrypt_secret(getattr(sec, "jsearch_api_key_enc", "")),
        "jooble_api_key": decrypt_secret(getattr(sec, "jooble_api_key_enc", "")),
    }


def _serialize_job(
    uj: UserJob,
    listing: JobListing,
    include_detail: bool = False,
    weekend_policy: str = "smart",
) -> dict:
    ww_override = getattr(uj, "workweek_override", "auto") or "auto"
    tz = get_region_schedule_info(
        listing.location or "",
        source=listing.source,
        company=listing.company,
        description=listing.description,
        workweek_override=ww_override,
        weekend_policy=weekend_policy,
    )
    item = {
        "id": uj.id,
        "job_id": listing.id,
        "source": listing.source,
        "title": listing.title,
        "company": listing.company,
        "location": listing.location,
        "url": listing.url,
        "posted": listing.posted,
        "email": uj.email_override or listing.email,
        "score": uj.score,
        "matched": json.loads(uj.matched_skills_json or "[]"),
        "exp_label": uj.exp_label,
        "fit_reason": uj.fit_reason,
        "status": uj.status,
        "applied_at": uj.applied_at.isoformat(timespec="seconds") if uj.applied_at else "",
        "reply_from": uj.reply_from,
        "reply_subject": uj.reply_subject,
        "reply_date": uj.reply_date,
        "replied_at": uj.replied_at.isoformat(timespec="seconds") if uj.replied_at else "",
        "notes": uj.notes,
        "workweek_override": ww_override,
        "workweek_type": tz["workweek_type"],
        "tz_badge": tz["badge"],
        "tz_label": tz["label"],
        "tz_local_time": tz["local_time"],
        "tz_window": tz["window"],
        "tz_workweek_rule": tz["workweek_rule"],
        "tz_autopilot_eligible": tz["autopilot_eligible"],
    }
    if include_detail:
        item.update({
            "description": listing.description,
            "email_subject": uj.email_subject,
            "cover_letter": uj.cover_letter,
            "reply_snippet": uj.reply_snippet,
        })
    return item


@router.get("")
def list_jobs(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id)
        .order_by(UserJob.applied_at.is_(None), UserJob.applied_at.desc(), UserJob.score.desc())
        .all()
    )
    ap_status = autopilot_manager.get_worker(current_user.id).status()
    ap_policy = ap_status.get("weekend_policy", "smart")
    jobs = [_serialize_job(uj, listing, weekend_policy=ap_policy) for uj, listing in rows]
    applied_statuses = {"applied", "interview", "offer", "rejected"}
    applied_rows = [j for j in jobs if j["status"] in applied_statuses]

    gemini_set = bool(sec and sec.gemini_api_key_enc)
    claude_set = bool(sec and sec.anthropic_api_key_enc)
    premium = is_user_premium(current_user)
    ai_mode = (
        "Gemini API" if (premium and gemini_set)
        else ("Claude API" if (premium and claude_set) else "Smart Resume+JD")
    )

    replied_cnt = sum(1 for j in jobs if j["replied_at"])
    reply_rate = round((replied_cnt / len(applied_rows)) * 100, 1) if applied_rows else 0.0

    src_counts = Counter()
    src_emails = Counter()
    for j in jobs:
        if j["status"] != "skip":
            src_counts[j["source"]] += 1
            if j.get("email"):
                src_emails[j["source"]] += 1
    source_breakdown = [
        {"source": src, "count": cnt, "email_count": src_emails[src]}
        for src, cnt in src_counts.most_common(8)
    ]

    recent_replies = sorted(
        [j for j in jobs if j["replied_at"]],
        key=lambda x: x["replied_at"],
        reverse=True,
    )[:5]

    today = date.today()
    day_counts = Counter(
        j["applied_at"][:10]
        for j in applied_rows
        if j.get("applied_at")
    )
    daily_trend = []
    for offset in range(6, -1, -1):
        d = today - timedelta(days=offset)
        iso = d.isoformat()
        daily_trend.append({
            "date": iso,
            "label": d.strftime("%a"),
            "count": day_counts.get(iso, 0),
        })

    stats = {
        "total": len(jobs),
        "new": sum(1 for j in jobs if j["status"] == "new"),
        "applied_total": len(applied_rows),
        "applied_today": applied_today_count(db, current_user.id),
        "max_per_day": effective_daily_cap(current_user, prof.max_per_day if prof else None),
        "is_premium": premium,
        "replied": replied_cnt,
        "reply_rate": reply_rate,
        "waiting": sum(1 for j in applied_rows if not j["replied_at"]),
        "interview": sum(1 for j in jobs if j["status"] == "interview"),
        "offer": sum(1 for j in jobs if j["status"] == "offer"),
        "bounced": sum(1 for j in jobs if j["status"] == "bounced"),
        "skipped": sum(1 for j in jobs if j["status"] == "skip"),
        "autopilot_running": ap_status.get("running", False),
        "autopilot_summary": {
            "running": ap_status.get("running", False),
            "cycle_running": ap_status.get("cycle_running", False),
            "last_run": ap_status.get("last_run", ""),
            "next_run": ap_status.get("next_run", ""),
            "last_stats": ap_status.get("last_stats", {}),
            "recent_logs": (ap_status.get("logs") or [])[-6:],
        },
        "source_breakdown": source_breakdown,
        "recent_replies": recent_replies,
        "daily_trend": daily_trend,
        "radar": get_radar_hubs(),
        "ai_mode": ai_mode,
        "smtp_ready": bool(
            sec and (
                getattr(sec, "gmail_bridge_url_enc", "")
                or (
                    prof and (prof.smtp_user or prof.contact_email) and (
                        sec.smtp_password_enc
                        or getattr(sec, "brevo_api_key_enc", "")
                        or getattr(sec, "resend_api_key_enc", "")
                    )
                )
            )
        ),
        "has_resume": bool(prof and (prof.resume_text or "").strip()),
        "skills_count": len(get_profile_skills(prof)) if prof else 0,
    }
    return {
        "jobs": jobs,
        "stats": stats,
        "regions": [{"id": k, "label": v["label"]} for k, v in REGION_DEFS.items()],
        "roles": list(ROLE_PRESETS.keys()),
    }


@router.get("/export.csv")
def export_csv(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id)
        .order_by(UserJob.score.desc())
        .all()
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "title", "company", "location", "email", "score", "status", "applied_at", "replied_at", "reply_from", "reply_subject", "notes", "url"])
    for uj, listing in rows:
        w.writerow([
            uj.id, listing.title, listing.company, listing.location,
            uj.email_override or listing.email, uj.score, uj.status,
            uj.applied_at.isoformat(timespec="seconds") if uj.applied_at else "",
            uj.replied_at.isoformat(timespec="seconds") if uj.replied_at else "",
            uj.reply_from, uj.reply_subject, uj.notes, listing.url,
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="applications.csv"'},
    )


@router.get("/{user_job_id}")
def get_job_detail(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    ap_policy = autopilot_manager.get_worker(current_user.id).status().get("weekend_policy", "smart")
    return _serialize_job(row[0], row[1], include_detail=True, weekend_policy=ap_policy)


class FetchIn(BaseModel):
    regions: list[str] = []
    role: str = ""
    use_cache_only: bool = False
    demo: bool = False


@router.post("/fetch")
def fetch_jobs(payload: FetchIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    try:
        res = fetch_and_score_for_user(
            db, current_user.id, prof, _secrets_dict(sec),
            regions=payload.regions, role=payload.role,
            use_cache_only=payload.use_cache_only, demo=payload.demo,
            allow_premium_sources=is_user_premium(current_user),
        )
        return {"ok": True, **res}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/rescore")
def rescore(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    return {"ok": True, **rescore_user_jobs(db, current_user.id, prof)}


class MarkIn(BaseModel):
    status: str


@router.post("/{user_job_id}/mark")
def mark_job(user_job_id: int, payload: MarkIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if payload.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")
    uj = db.query(UserJob).filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id).first()
    if not uj:
        raise HTTPException(status_code=404, detail="Job not found")
    uj.status = payload.status
    if payload.status == "applied" and not uj.applied_at:
        uj.applied_at = utcnow()
    safe_commit(db)
    return {"ok": True}


class MarkBulkIn(BaseModel):
    ids: list[int]
    status: str


@router.post("/mark-bulk")
def mark_bulk(payload: MarkBulkIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if payload.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")
    rows = db.query(UserJob).filter(UserJob.user_id == current_user.id, UserJob.id.in_(payload.ids)).all()
    for uj in rows:
        uj.status = payload.status
        if payload.status == "applied" and not uj.applied_at:
            uj.applied_at = utcnow()
    safe_commit(db)
    return {"ok": True, "count": len(rows)}


class NoteIn(BaseModel):
    notes: str = ""


@router.post("/{user_job_id}/note")
def save_note(user_job_id: int, payload: NoteIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    uj = db.query(UserJob).filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id).first()
    if not uj:
        raise HTTPException(status_code=404, detail="Job not found")
    uj.notes = payload.notes
    safe_commit(db)
    return {"ok": True}


class LetterIn(BaseModel):
    subject: str | None = None
    letter: str = ""
    email_override: str | None = None


@router.post("/{user_job_id}/letter")
def save_letter(user_job_id: int, payload: LetterIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    uj = db.query(UserJob).filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id).first()
    if not uj:
        raise HTTPException(status_code=404, detail="Job not found")
    uj.cover_letter = payload.letter
    if payload.subject is not None:
        uj.email_subject = payload.subject.strip()
    if payload.email_override is not None:
        uj.email_override = payload.email_override.strip()
    safe_commit(db)
    return {"ok": True}


class WorkweekIn(BaseModel):
    workweek_override: str = "auto"


@router.post("/{user_job_id}/workweek")
def set_workweek_override(user_job_id: int, payload: WorkweekIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    val = (payload.workweek_override or "auto").strip().lower()
    if val not in ("auto", "five_day", "weekend_ok"):
        raise HTTPException(status_code=400, detail="Invalid workweek_override")
    uj = db.query(UserJob).filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id).first()
    if not uj:
        raise HTTPException(status_code=404, detail="Job not found")
    uj.workweek_override = val
    safe_commit(db)
    return {"ok": True, "workweek_override": val}


class RedraftIn(BaseModel):
    ids: list[int]


@router.post("/redraft")
def redraft_letters(payload: RedraftIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    secrets_dict = _secrets_dict(sec)
    gh = json.loads(prof.github_cache_json or "{}")
    sent_hashes = {r[0] for r in db.query(SentHash.hash_val).filter(SentHash.user_id == current_user.id).all()}

    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id, UserJob.id.in_(payload.ids))
        .all()
    )
    for uj, listing in rows:
        matched = json.loads(uj.matched_skills_json or "[]")
        letter, subject, fit_reason = generate_cover_letter(
            prof, secrets_dict,
            {"id": uj.id, "title": listing.title, "company": listing.company, "location": listing.location, "description": listing.description, "exp_label": uj.exp_label},
            matched, gh, sent_hashes=sent_hashes, fresh=True, use_ai=is_user_premium(current_user),
        )
        uj.cover_letter = letter
        uj.email_subject = subject
        uj.fit_reason = fit_reason or uj.fit_reason
    safe_commit(db)
    return {"ok": True, "count": len(rows)}


@router.post("/{user_job_id}/find-email")
def find_email_for_job(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    uj, listing = row
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    excluded = json.loads(prof.excluded_domains_json or "[]") if prof else []
    picked = discover_and_assign_hr_email(
        db, current_user.id, uj, listing, excluded_domains=excluded, check_mx=True
    )
    if picked:
        return {"ok": True, "email": picked}
    return {"ok": False, "message": "No deliverable HR email found on company website."}


class VerifyMxIn(BaseModel):
    email: str


@router.post("/verify-mx")
def verify_mx(payload: VerifyMxIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    excluded = json.loads(prof.excluded_domains_json or "[]") if prof else []
    ok, reason = verify_email_deliverability(db, current_user.id, payload.email, excluded_domains=excluded, check_mx=True)
    return {"ok": True, "valid": ok, "reason": reason}


@router.post("/audit-mx")
def audit_mx(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    return {"ok": True, **audit_user_mx_queue(db, current_user.id, prof)}


@router.post("/recover-bounced")
def recover_bounced(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    return {"ok": True, **analyze_and_recover_bounced_jobs(db, current_user.id, prof, limit=50, force=True)}


class SeedPartnersIn(BaseModel):
    regions: list[str] = []


@router.post("/seed-partners")
def seed_partners(payload: SeedPartnersIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    return {"ok": True, **seed_partners_for_user(db, current_user.id, prof, _secrets_dict(sec), regions=payload.regions)}


@router.get("/{user_job_id}/apply-kit")
def get_apply_kit(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    uj, listing = row
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    return {"ok": True, "kit": build_applicant_kit(current_user, prof, uj, listing)}


@router.post("/{user_job_id}/auto-fill")
def auto_fill_job_form(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    uj, listing = row
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    kit = build_applicant_kit(current_user, prof, uj, listing)
    return auto_fill_application_form(
        kit,
        resume_path=(prof.resume_path if prof else "") or "",
        resume_blob=(prof.resume_blob if prof else None),
        resume_filename=(prof.resume_filename if prof else "") or "",
    )
