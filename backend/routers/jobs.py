import csv
import io
import json
import re
import urllib.parse
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session, load_only

from backend.config import DATA_DIR, ROOT_DIR
from backend.database import get_db, safe_commit
from backend.models import JobListing, SentHash, User, UserAutopilotState, UserDismissedJob, UserJob, UserProfile, UserSecrets, utcnow
from backend.security import decrypt_secret, effective_daily_cap, get_current_user, is_user_premium
from backend.services.autopilot import autopilot_manager
from backend.services.form_filler import auto_fill_application_form, build_applicant_kit, is_playwright_available
from backend.services.matcher import extract_experience, generate_cover_letter, get_profile_skills, matches_target_regions
from backend.services.resume_builder import cover_letter_to_pdf_bytes, resolve_base_resume_draft, tailor_draft_for_job
from backend.services.outreach import (
    _mime_for_ext,
    analyze_and_recover_bounced_jobs,
    applied_today_count,
    audit_user_mx_queue,
    classify_job_action,
    compute_job_next_step_note,
    discover_and_assign_hr_email,
    extract_next_action_from_notes,
    get_radar_hubs,
    get_region_schedule_info,
    make_job_key,
    record_sent_recipient,
    resolve_job_destination_url,
    resolve_job_resume_attachment,
    verify_email_deliverability,
)
from backend.services.scraper import (
    REGION_DEFS,
    ROLE_PRESETS,
    fetch_and_score_for_user,
    rescore_user_jobs,
    seed_partners_for_user,
)
from backend.services.storage import compact_user_job_row


def _lazy_cover_preview(prof: UserProfile | None, uj: UserJob, listing: JobListing) -> tuple[str, str, str]:
    """Generate an in-memory cover letter/subject preview when untouched rows have no saved draft yet."""
    if uj.cover_letter:
        return uj.cover_letter, uj.email_subject or "", uj.fit_reason or ""
    if not prof:
        return "", uj.email_subject or "", uj.fit_reason or ""
    gh = json.loads(prof.github_cache_json or "{}")
    matched = json.loads(uj.matched_skills_json or "[]")
    letter, subject, fit_reason = generate_cover_letter(
        prof,
        {},
        {
            "id": uj.id,
            "title": listing.title,
            "company": listing.company,
            "location": listing.location,
            "description": listing.description,
            "exp_label": uj.exp_label,
        },
        matched,
        gh,
        use_ai=False,
    )
    return letter, (uj.email_subject or subject), (uj.fit_reason or fit_reason)


def _build_recruiter_boosters(prof: UserProfile | None, uj: UserJob, listing: JobListing) -> tuple[str, str]:
    """Build a crisp LinkedIn Hiring Manager / Referral DM (<300 chars) + People Search URL."""
    matched = [str(x) for x in json.loads(uj.matched_skills_json or "[]")[:3] if x]
    skills_txt = ", ".join(matched) if matched else "backend & full-stack systems"
    comp = (listing.company or "your team").strip()
    role = (listing.title or "Software Engineer").strip()
    name = (getattr(prof, "full_name", "") or "").strip()
    sign = f" — {name}" if name else ""
    dm = (
        f"Hi! I just applied for the {role} role at {comp}. "
        f"I have hands-on experience shipping {skills_txt} in production and would love a quick 5-min referral chat if the team is actively reviewing candidates.{sign}"
    )
    if len(dm) > 295:
        dm = dm[:292].rstrip() + "..."
    kw = urllib.parse.quote(f"{comp} hiring manager recruiter engineering")
    search_url = f"https://www.linkedin.com/search/results/people/?keywords={kw}"
    return dm, search_url


def _lazy_tailor_summary(prof: UserProfile | None, uj: UserJob, listing: JobListing) -> str:
    """Fast <2ms summary of what per-job tailored resume highlights without rendering PDF bytes."""
    if not prof or not getattr(prof, "tailor_resume_per_job", True):
        return ""
    try:
        base_draft, _ = resolve_base_resume_draft(prof)
        p = base_draft.get("personal") or {}
        if not ((p.get("email") or "").strip() and (base_draft.get("experience") or base_draft.get("projects"))):
            return ""
        matched = json.loads(uj.matched_skills_json or "[]")
        _, _, note = tailor_draft_for_job(
            prof,
            base_draft,
            job_title=listing.title,
            company=listing.company,
            job_description=listing.description,
            matched_skills=matched,
        )
        return note
    except Exception:
        return ""

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

VALID_STATUSES = ("new", "applied", "interview", "offer", "rejected", "skip", "bounced")


def _secrets_dict(sec: UserSecrets | None) -> dict:
    if not sec:
        return {}
    return {
        "smtp_password": decrypt_secret(sec.smtp_password_enc),
        "gmail_oauth_json": decrypt_secret(getattr(sec, "gmail_oauth_json_enc", "")),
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


def _derive_apply_meta(
    uj: UserJob,
    listing: JobListing,
    action_bucket: str,
    ap_regions: list[str] | None = None,
    min_score: float = 40.0,
    max_exp_yrs: int = 3,
) -> tuple[str, str]:
    """Return (apply_channel, skip_reason_key) for transparent Auto/Manual/Kanban reporting."""
    notes_low = (uj.notes or "").lower()
    em = (uj.email_override or listing.email or "").strip()
    has_msg = bool(getattr(uj, "message_id", "") or "")
    is_auto_web = "[web-auto-apply: submitted" in notes_low
    st = uj.status

    if st in ("applied", "interview", "offer", "rejected"):
        if is_auto_web and not (has_msg or em):
            return "auto_web", ""
        if has_msg or em or "[follow-up sent" in notes_low:
            return "auto_email", ""
        return "manual", ""

    if st == "bounced":
        return "bounced", "bounced"

    if st == "new":
        if action_bucket in ("email_ready", "waiting_hr_hours", "needs_probe"):
            return "pending_auto", ""
        if action_bucket == "auto_fill_ready":
            return "pending_manual", ""
        return "unreachable", "dead_no_link_or_email"

    if st == "skip":
        if "closed posting" in notes_low:
            return "skipped", "closed_posting"
        if "outside target regions" in notes_low:
            return "skipped", "outside_regions"
        if "experience >" in notes_low:
            return "skipped", "experience_too_high"
        if "already applied" in notes_low:
            return "skipped", "duplicate_cooldown"
        if "aggregator listing did not expose" in notes_low or "dead aggregator" in notes_low or "unreachable" in notes_low:
            return "skipped", "dead_no_link_or_email"
        if ap_regions and not matches_target_regions(
            listing.location,
            description=listing.description,
            title=listing.title,
            regions=ap_regions,
            source=listing.source,
        ):
            return "skipped", "outside_regions"
        exp_yrs, _ = extract_experience({"title": listing.title, "description": listing.description})
        if max_exp_yrs <= 3 and exp_yrs > max_exp_yrs:
            return "skipped", "experience_too_high"
        if float(uj.score or 0) < float(min_score or 40):
            return "skipped", "low_score"
        return "skipped", "manual_skip"

    return st, ""


_SKIP_REASON_LABELS = {
    "outside_regions": "Skipped: outside target regions (India/UAE/Remote)",
    "experience_too_high": "Skipped: experience level above profile cap",
    "low_score": "Skipped: match score below minimum threshold",
    "dead_no_link_or_email": "Archived: aggregator stub had no HR email or ATS link",
    "duplicate_cooldown": "Skipped: already applied to role/company within 15 days",
    "closed_posting": "Skipped: job posting closed / no longer accepting applications",
    "bounced": "Failed: email bounced / unmonitored inbox",
    "manual_skip": "Skipped manually / filtered out",
}


def _serialize_job(
    uj: UserJob,
    listing: JobListing,
    include_detail: bool = False,
    weekend_policy: str = "smart",
    tz_cache: dict | None = None,
    now_utc: datetime | None = None,
    now_naive: datetime | None = None,
    ap_regions: list[str] | None = None,
    min_score: float = 40.0,
    max_exp_yrs: int = 3,
) -> dict:
    ww_override = getattr(uj, "workweek_override", "auto") or "auto"
    if include_detail or tz_cache is None:
        tz = get_region_schedule_info(
            listing.location or "",
            source=listing.source,
            company=listing.company,
            description=listing.description if include_detail else "",
            workweek_override=ww_override,
            weekend_policy=weekend_policy,
            now_utc=now_utc,
        )
    else:
        cache_key = (listing.location or "", listing.source or "", listing.company or "", ww_override, weekend_policy)
        tz = tz_cache.get(cache_key)
        if tz is None:
            tz = get_region_schedule_info(
                listing.location or "",
                source=listing.source,
                company=listing.company,
                description="",
                workweek_override=ww_override,
                weekend_policy=weekend_policy,
                now_utc=now_utc,
            )
            tz_cache[cache_key] = tz
    action_bucket, blocker_reason = classify_job_action(uj, listing, tz, now_naive=now_naive)
    apply_channel, skip_reason_key = _derive_apply_meta(
        uj, listing, action_bucket, ap_regions=ap_regions, min_score=min_score, max_exp_yrs=max_exp_yrs
    )
    skip_reason = _SKIP_REASON_LABELS.get(skip_reason_key, blocker_reason) if skip_reason_key else ""
    effective_blocker = skip_reason if (uj.status == "skip" and skip_reason) else blocker_reason
    next_action = extract_next_action_from_notes(uj.notes or "") or compute_job_next_step_note(
        uj, listing, tz_info=tz, now_naive=now_naive
    )
    item = {
        "id": uj.id,
        "job_id": listing.id,
        "source": listing.source,
        "title": listing.title,
        "company": listing.company,
        "location": listing.location,
        "url": listing.url,
        "apply_url": getattr(listing, "apply_url", "") or "",
        "posted": listing.posted,
        "email": uj.email_override or listing.email,
        "score": uj.score,
        "matched": json.loads(uj.matched_skills_json or "[]"),
        "exp_label": uj.exp_label,
        "fit_reason": uj.fit_reason,
        "status": uj.status,
        "applied_at": uj.applied_at.isoformat(timespec="seconds") if uj.applied_at else "",
        "follow_up_at": uj.follow_up_at.isoformat(timespec="seconds") if getattr(uj, "follow_up_at", None) else "",
        "reply_from": uj.reply_from,
        "reply_subject": uj.reply_subject,
        "reply_date": uj.reply_date,
        "reply_kind": getattr(uj, "reply_kind", "") or "",
        "replied_at": uj.replied_at.isoformat(timespec="seconds") if uj.replied_at else "",
        "reply_snippet": (uj.reply_snippet or "")[:220] if uj.replied_at else "",
        "notes": uj.notes,
        "next_action": next_action,
        "action_bucket": action_bucket,
        "blocker_reason": effective_blocker,
        "apply_channel": apply_channel,
        "skip_reason_key": skip_reason_key,
        "skip_reason": skip_reason,
        "moved_from_failure": bool(
            getattr(uj, "reply_kind", "") == "bounce" or "[bounce-analyzed]" in (uj.notes or "").lower()
        ),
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
        .options(
            load_only(
                UserJob.id,
                UserJob.job_id,
                UserJob.email_override,
                UserJob.score,
                UserJob.matched_skills_json,
                UserJob.exp_label,
                UserJob.fit_reason,
                UserJob.status,
                UserJob.applied_at,
                UserJob.follow_up_at,
                UserJob.message_id,
                UserJob.reply_from,
                UserJob.reply_subject,
                UserJob.reply_date,
                UserJob.reply_kind,
                UserJob.replied_at,
                UserJob.reply_snippet,
                UserJob.notes,
                UserJob.workweek_override,
            ),
            load_only(
                JobListing.id,
                JobListing.source,
                JobListing.title,
                JobListing.company,
                JobListing.location,
                JobListing.url,
                JobListing.apply_url,
                JobListing.posted,
                JobListing.email,
                JobListing.description,
            ),
        )
        .filter(UserJob.user_id == current_user.id)
        .order_by(UserJob.applied_at.is_(None), UserJob.applied_at.desc(), UserJob.score.desc())
        .all()
    )
    ap_status = autopilot_manager.get_worker(current_user.id).status()
    ap_policy = ap_status.get("weekend_policy", "smart")
    ap_regions = ap_status.get("regions") or []
    min_sc = float(prof.min_score if prof and prof.min_score is not None else 40.0)
    max_exp = int(prof.max_experience_years if prof and prof.max_experience_years is not None else 3)
    tz_cache: dict = {}
    now_utc = datetime.now(timezone.utc)
    now_naive = utcnow()
    jobs = [
        _serialize_job(
            uj,
            listing,
            weekend_policy=ap_policy,
            tz_cache=tz_cache,
            now_utc=now_utc,
            now_naive=now_naive,
            ap_regions=ap_regions,
            min_score=min_sc,
            max_exp_yrs=max_exp,
        )
        for uj, listing in rows
    ]
    applied_statuses = {"applied", "interview", "offer", "rejected"}
    applied_rows = [j for j in jobs if j["status"] in applied_statuses]
    dismissed_count = db.query(UserDismissedJob).filter(UserDismissedJob.user_id == current_user.id).count()
    skip_counter = Counter(j["skip_reason_key"] for j in jobs if j["status"] == "skip" and j.get("skip_reason_key"))
    not_applied_reasons = {
        "outside_regions": skip_counter.get("outside_regions", 0),
        "experience_too_high": skip_counter.get("experience_too_high", 0),
        "low_score": skip_counter.get("low_score", 0),
        "dead_no_link_or_email": skip_counter.get("dead_no_link_or_email", 0),
        "duplicate_cooldown": skip_counter.get("duplicate_cooldown", 0),
        "closed_posting": skip_counter.get("closed_posting", 0),
        "manual_skip": skip_counter.get("manual_skip", 0),
        "bounced": sum(1 for j in jobs if j["status"] == "bounced"),
        "pending_auto": sum(1 for j in jobs if j["status"] == "new" and j.get("apply_channel") == "pending_auto"),
        "pending_manual": sum(1 for j in jobs if j["status"] == "new" and j.get("apply_channel") == "pending_manual"),
        "moved_from_failure": sum(1 for j in jobs if j["status"] == "new" and j.get("moved_from_failure")),
        "auto_cleaned": dismissed_count,
    }
    applied_auto_count = sum(1 for j in applied_rows if j.get("apply_channel") in ("auto_email", "auto_web"))
    applied_manual_count = sum(1 for j in applied_rows if j.get("apply_channel") == "manual")

    gemini_set = bool(sec and sec.gemini_api_key_enc)
    claude_set = bool(sec and sec.anthropic_api_key_enc)
    premium = is_user_premium(current_user)
    ai_mode = (
        "Gemini API" if (premium and gemini_set)
        else ("Claude API" if (premium and claude_set) else "Smart Resume+JD")
    )

    human_replied_rows = [
        j for j in jobs
        if j["replied_at"] and (j.get("reply_kind") or "human") == "human" and j["status"] != "bounced"
    ]
    auto_ack_cnt = sum(1 for j in jobs if j["replied_at"] and j.get("reply_kind") == "auto_ack")
    replied_cnt = len(human_replied_rows)
    reply_rate = round((replied_cnt / len(applied_rows)) * 100, 1) if applied_rows else 0.0

    action_counts = {
        "email_ready": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] in ("email_ready", "waiting_hr_hours")),
        "email_ready_now": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] == "email_ready"),
        "waiting_hr_hours": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] == "waiting_hr_hours"),
        "auto_fill_ready": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] == "auto_fill_ready"),
        "needs_probe": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] == "needs_probe"),
        "unreachable": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] == "unreachable"),
        "followup_due": sum(1 for j in jobs if j["action_bucket"] == "followup_due"),
        "auto_apply_queue": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] in ("email_ready", "waiting_hr_hours", "needs_probe")),
        "manual_apply_queue": sum(1 for j in jobs if j["status"] == "new" and j["action_bucket"] == "auto_fill_ready"),
    }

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
        human_replied_rows,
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
        "applied_auto": applied_auto_count,
        "applied_manual": applied_manual_count,
        "not_applied_reasons": not_applied_reasons,
        "applied_today": applied_today_count(db, current_user.id),
        "max_per_day": effective_daily_cap(current_user, prof.max_per_day if prof else None),
        "is_premium": premium,
        "replied": replied_cnt,
        "auto_acks": auto_ack_cnt,
        "reply_rate": reply_rate,
        "action_counts": action_counts,
        "waiting": sum(1 for j in applied_rows if not j["replied_at"]),
        "replies_waiting": sum(1 for j in jobs if j["status"] == "applied" and j["replied_at"] and (j.get("reply_kind") or "human") == "human"),
        "interview": sum(1 for j in jobs if j["status"] == "interview"),
        "offer": sum(1 for j in jobs if j["status"] == "offer"),
        "rejected": sum(1 for j in jobs if j["status"] == "rejected"),
        "bounced": sum(1 for j in jobs if j["status"] == "bounced"),
        "skipped": sum(1 for j in jobs if j["status"] == "skip"),
        "dismissed_count": dismissed_count,
        "last_recheck_at": ap_status.get("last_recheck_at", ""),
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
                getattr(sec, "gmail_oauth_json_enc", "")
                or getattr(sec, "gmail_bridge_url_enc", "")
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


def _staged_file(user_id: int) -> Path:
    return DATA_DIR / f"staged_manual_u{user_id}.json"


@router.get("/active-apply-kit")
def get_active_apply_kit(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return the most recently staged job's applicant kit (or profile defaults) for the Chrome Auto-Fill extension."""
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == current_user.id).first()
    staged_id = getattr(ap_st, "staged_manual_job_id", None) if ap_st else None
    if not staged_id:
        sf = _staged_file(current_user.id)
        if sf.is_file():
            try:
                staged_id = json.loads(sf.read_text(encoding="utf-8")).get("user_job_id")
            except Exception:
                staged_id = None

    row = None
    if staged_id:
        row = (
            db.query(UserJob, JobListing)
            .join(JobListing, UserJob.job_id == JobListing.id)
            .filter(UserJob.id == staged_id, UserJob.user_id == current_user.id)
            .first()
        )
    if not row:
        row = (
            db.query(UserJob, JobListing)
            .join(JobListing, UserJob.job_id == JobListing.id)
            .filter(UserJob.user_id == current_user.id, UserJob.status == "new")
            .order_by(UserJob.score.desc())
            .first()
        )

    if row:
        uj, listing = row
        letter, _, _ = _lazy_cover_preview(prof, uj, listing)
        kit = build_applicant_kit(current_user, prof, uj, listing, cover_letter=letter)
        kit["user_job_id"] = uj.id
        kit["job_title"] = listing.title
        kit["company"] = listing.company
        return {"ok": True, "user_job_id": uj.id, "title": listing.title, "company": listing.company, "kit": kit}

    dummy_uj = SimpleNamespace(cover_letter="")
    dummy_listing = SimpleNamespace(apply_url="", url="", location="")
    kit = build_applicant_kit(current_user, prof, dummy_uj, dummy_listing)
    kit["user_job_id"] = None
    kit["job_title"] = ""
    kit["company"] = ""
    return {"ok": True, "user_job_id": None, "title": "", "company": "", "kit": kit}


@router.get("/extension.zip")
def download_chrome_extension():
    """Bundle the local Manifest V3 PingHR Chrome Auto-Fill extension as a ZIP archive."""
    ext_dir = ROOT_DIR / "chrome_extension"
    if not ext_dir.is_dir():
        raise HTTPException(status_code=404, detail="Chrome extension files not found.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(ext_dir.rglob("*")):
            if fp.is_file():
                arc = (Path("pinghr_chrome_extension") / fp.relative_to(ext_dir)).as_posix()
                zf.write(fp, arcname=arc)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="pinghr-chrome-autofill.zip"'},
    )


class ImportJobUrlIn(BaseModel):
    url: str
    html: str = ""
    title: str = ""
    scan_directory: bool = True
    auto_apply_now: bool = True
    save_career_site: bool = False


class CareerSiteIn(BaseModel):
    url: str
    company: str = ""
    location: str = ""
    action: str = "add"


@router.get("/career-sites")
def list_career_sites(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return company career pages watched for this user during discovery/Autopilot."""
    from backend.services.scraper import _get_user_career_sites

    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    return {"ok": True, "sites": _get_user_career_sites(prof)}


@router.post("/career-sites")
def manage_career_sites(payload: CareerSiteIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Add or remove a company career URL from this user's watched career sites."""
    from backend.services.scraper import _get_user_career_sites, _save_user_career_site

    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    if not prof:
        raise HTTPException(status_code=400, detail="Profile not initialized")
    clean = (payload.url or "").strip().split("#")[0]
    if payload.action == "remove":
        try:
            ats_cfg = json.loads(prof.ats_boards_json or "{}")
        except Exception:
            ats_cfg = {}
        sites = ats_cfg.get("career_sites") or []
        norm_del = clean.rstrip("/")
        ats_cfg["career_sites"] = [
            s for s in sites
            if ((s.rstrip("/") if isinstance(s, str) else str(s.get("url") or "").rstrip("/")) != norm_del)
        ]
        prof.ats_boards_json = json.dumps(ats_cfg)
        safe_commit(db)
        return {"ok": True, "sites": _get_user_career_sites(prof)}

    if not clean.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Valid http:// or https:// URL required")
    from backend.services.scraper import _validate_public_http_url
    try:
        _validate_public_http_url(clean, resolve_dns=False)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _save_user_career_site(db, prof, clean, company=payload.company, location=payload.location)
    safe_commit(db)
    return {"ok": True, "sites": _get_user_career_sites(prof)}


@router.post("/import-url")
def import_job_url(payload: ImportJobUrlIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Scan a direct company job/careers URL, score matches, generate outreach, and optionally send HR emails now."""
    from backend.services.scraper import import_and_match_job_url

    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    if not prof:
        raise HTTPException(status_code=400, detail="Profile not initialized")
    try:
        res = import_and_match_job_url(
            db,
            current_user.id,
            prof,
            _secrets_dict(sec),
            payload.url,
            raw_html=payload.html,
            title_hint=payload.title,
            scan_directory=payload.scan_directory,
            auto_apply_now=payload.auto_apply_now,
            save_career_site=payload.save_career_site,
            allow_ai=is_user_premium(current_user),
        )
        return {"ok": True, **res}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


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
    uj, listing = row
    ap_policy = autopilot_manager.get_worker(current_user.id).status().get("weekend_policy", "smart")
    item = _serialize_job(uj, listing, include_detail=True, weekend_policy=ap_policy)
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    if not item.get("cover_letter") and uj.status not in ("skip", "bounced", "rejected"):
        letter, subj, fit_r = _lazy_cover_preview(prof, uj, listing)
        item["cover_letter"] = letter
        item["email_subject"] = subj
        if not item.get("fit_reason"):
            item["fit_reason"] = fit_r
    recruiter_dm, linkedin_search_url = _build_recruiter_boosters(prof, uj, listing)
    item["recruiter_dm"] = recruiter_dm
    item["linkedin_search_url"] = linkedin_search_url
    item["tailor_note"] = _lazy_tailor_summary(prof, uj, listing)
    return item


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
    row = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    uj, listing = row
    uj.status = payload.status
    if payload.status == "applied" and not uj.applied_at:
        uj.applied_at = utcnow()
    if payload.status in ("applied", "interview", "offer", "rejected"):
        record_sent_recipient(
            db,
            current_user.id,
            email_addr=(uj.email_override or listing.email or "").strip(),
            company=listing.company,
            title=listing.title,
            source_tag="manual_mark",
            sent_at=uj.applied_at or utcnow(),
            job_key=make_job_key(listing.source, listing.ext_id),
        )
    compact_user_job_row(uj)
    safe_commit(db)
    return {"ok": True}


class MarkBulkIn(BaseModel):
    ids: list[int]
    status: str


@router.post("/mark-bulk")
def mark_bulk(payload: MarkBulkIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if payload.status not in VALID_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid status")
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id, UserJob.id.in_(payload.ids))
        .all()
    )
    for uj, listing in rows:
        uj.status = payload.status
        if payload.status == "applied" and not uj.applied_at:
            uj.applied_at = utcnow()
        if payload.status in ("applied", "interview", "offer", "rejected"):
            record_sent_recipient(
                db,
                current_user.id,
                email_addr=(uj.email_override or listing.email or "").strip(),
                company=listing.company,
                title=listing.title,
                source_tag="manual_mark",
                sent_at=uj.applied_at or utcnow(),
                job_key=make_job_key(listing.source, listing.ext_id),
            )
        compact_user_job_row(uj)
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


class FindEmailsBatchIn(BaseModel):
    ids: list[int]
    limit: int = 12


@router.post("/find-emails-batch")
def find_emails_batch(payload: FindEmailsBatchIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    excluded = json.loads(prof.excluded_domains_json or "[]") if prof else []
    check_mx = bool(prof.verify_mx) if prof else True
    cap = max(1, min(20, int(payload.limit or 12)))
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id, UserJob.id.in_(payload.ids))
        .order_by(UserJob.score.desc())
        .all()
    )
    checked = 0
    found = []
    for uj, listing in rows:
        if (uj.email_override or listing.email or "").strip():
            continue
        if checked >= cap:
            break
        checked += 1
        picked = discover_and_assign_hr_email(
            db, current_user.id, uj, listing, excluded_domains=excluded, check_mx=check_mx, mark_attempted=True
        )
        if picked:
            found.append({"id": uj.id, "company": listing.company, "email": picked})
    return {"ok": True, "checked": checked, "found": len(found), "items": found}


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


@router.post("/archive-unreachable")
def archive_unreachable(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id, UserJob.status == "new")
        .all()
    )
    ap_policy = autopilot_manager.get_worker(current_user.id).status().get("weekend_policy", "smart")
    archived = 0
    for uj, listing in rows:
        tz = get_region_schedule_info(listing.location or "", source=listing.source, company=listing.company, weekend_policy=ap_policy)
        bucket, _ = classify_job_action(uj, listing, tz)
        if bucket == "unreachable":
            uj.status = "skip"
            if "[Auto-Archived:" not in (uj.notes or ""):
                uj.notes = ((uj.notes or "") + " [Auto-Archived: unreachable]").strip()
            archived += 1
    safe_commit(db)
    return {"ok": True, "archived": archived}


class WebApplyBatchIn(BaseModel):
    ids: list[int] = []
    limit: int = 5


@router.post("/web-apply-batch")
def web_apply_batch(payload: WebApplyBatchIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not is_playwright_available():
        raise HTTPException(status_code=400, detail="Playwright is not installed on this server (use Auto-Fill locally).")
    premium = is_user_premium(current_user)
    cap = max(1, min(8 if premium else 1, int(payload.limit or 5)))
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    q = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == current_user.id, UserJob.status == "new")
    )
    if payload.ids:
        q = q.filter(UserJob.id.in_(payload.ids))
    rows = q.order_by(UserJob.score.desc()).all()

    submitted, auto_fill_ready, archived, skipped = 0, 0, 0, 0
    tried = 0
    for uj, listing in rows:
        if tried >= cap:
            break
        if (uj.email_override or listing.email or "").strip():
            continue
        target_url = (getattr(listing, "apply_url", "") or listing.url or "").strip()
        if not target_url or listing.source == "linkedin":
            continue
        tried += 1
        if not getattr(listing, "apply_url", ""):
            res_dest = resolve_job_destination_url(listing.url, listing.description or "")
            if res_dest.get("apply_url"):
                listing.apply_url = res_dest["apply_url"]
                safe_commit(db)
        kit = build_applicant_kit(current_user, prof, uj, listing)
        raw_res_bytes, raw_res_fname = b"", (prof.resume_filename if prof else "") or ""
        if prof:
            try:
                raw_res_bytes, raw_res_fname, _, _ = resolve_job_resume_attachment(prof, uj, listing)
            except Exception:
                raw_res_bytes = b""
        wres = auto_fill_application_form(
            kit,
            resume_path=(prof.resume_path if prof else "") or "",
            resume_blob=(prof.resume_blob if prof else None),
            resume_filename=raw_res_fname,
            headless=True,
            auto_submit=True,
            raw_resume_bytes=raw_res_bytes,
        )
        final_url = (wres.get("final_url") or "").strip()
        if final_url and final_url != (listing.url or "").strip() and not getattr(listing, "apply_url", ""):
            listing.apply_url = final_url
        if wres.get("submitted"):
            uj.status = "applied"
            uj.applied_at = utcnow()
            uj.notes = ((uj.notes or "") + f" [Web-Auto-Apply: submitted ({len(wres.get('filled', []))} fields)]").strip()
            submitted += 1
        elif wres.get("gate_detected") or wres.get("missing_required"):
            uj.notes = ((uj.notes or "") + f" [{wres.get('message', 'Auto-Fill Ready')[:140]}]").strip()
            auto_fill_ready += 1
        else:
            msg_txt = wres.get("message", "manual needed")[:120]
            uj.notes = ((uj.notes or "") + f" [Web-Auto-Apply: {msg_txt}]").strip()
            if "aggregator listing did not expose" in msg_txt.lower():
                uj.status = "skip"
                uj.notes = (uj.notes + " [Auto-Archived: dead aggregator]").strip()
                archived += 1
            else:
                skipped += 1
        safe_commit(db)

    return {
        "ok": True,
        "tried": tried,
        "submitted": submitted,
        "auto_fill_ready": auto_fill_ready,
        "archived": archived,
        "skipped": skipped,
    }


@router.get("/{user_job_id}/cover-letter.pdf")
def download_job_cover_letter_pdf(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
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
    if not prof:
        raise HTTPException(status_code=400, detail="Profile not initialized")
    letter, _, _ = _lazy_cover_preview(prof, uj, listing)
    pdf_bytes = cover_letter_to_pdf_bytes(prof, listing.title, listing.company, letter)
    comp_slug = re.sub(r"[^A-Za-z0-9]+", "_", listing.company or "Company").strip("_")[:32] or "Company"
    fname = f"Cover_Letter_{comp_slug}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/{user_job_id}/tailored-resume.pdf")
def download_job_tailored_resume_pdf(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Serve per-job tailored PDF (or original fallback) with 0 extra DB storage."""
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
    if not prof:
        raise HTTPException(status_code=400, detail="Profile not initialized")
    try:
        raw, fname, ext, note = resolve_job_resume_attachment(prof, uj, listing)
    except Exception as e:
        raise HTTPException(status_code=404, detail=str(e))
    return Response(
        content=raw,
        media_type=_mime_for_ext(ext),
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Resume-Filename": fname,
            "X-Tailor-Note": re.sub(r"[\r\n]+", " ", note)[:180],
        },
    )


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
    letter, _, _ = _lazy_cover_preview(prof, uj, listing)
    kit = build_applicant_kit(current_user, prof, uj, listing, cover_letter=letter)
    kit["user_job_id"] = uj.id
    kit["job_title"] = listing.title
    kit["company"] = listing.company
    dm, srch = _build_recruiter_boosters(prof, uj, listing)
    kit["recruiter_dm"] = dm
    kit["linkedin_search_url"] = srch
    kit["tailor_note"] = _lazy_tailor_summary(prof, uj, listing)
    return {"ok": True, "kit": kit}


@router.post("/{user_job_id}/stage-manual-apply")
def stage_manual_apply(user_job_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Remember this job as active manual-apply target for the user's running Chrome extension."""
    row = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Job not found")
    uj, listing = row
    if not getattr(listing, "apply_url", "") and (listing.url or "").strip():
        try:
            resolved = resolve_job_destination_url(listing.url, listing.description or "")
            if resolved.get("apply_url"):
                listing.apply_url = resolved["apply_url"]
                safe_commit(db)
        except Exception:
            pass
    ap_st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == current_user.id).first()
    if not ap_st:
        ap_st = UserAutopilotState(user_id=current_user.id, staged_manual_job_id=uj.id)
        db.add(ap_st)
    else:
        ap_st.staged_manual_job_id = uj.id
    safe_commit(db)
    try:
        _staged_file(current_user.id).write_text(json.dumps({"user_job_id": uj.id}), encoding="utf-8")
    except Exception:
        pass
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    letter, _, _ = _lazy_cover_preview(prof, uj, listing)
    kit = build_applicant_kit(current_user, prof, uj, listing, cover_letter=letter)
    kit["user_job_id"] = uj.id
    kit["job_title"] = listing.title
    kit["company"] = listing.company
    return {"ok": True, "user_job_id": uj.id, "target_url": kit["apply_url"] or kit["job_url"], "kit": kit}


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
    if not getattr(listing, "apply_url", "") and (listing.url or "").strip():
        resolved = resolve_job_destination_url(listing.url, listing.description or "")
        if resolved.get("apply_url"):
            listing.apply_url = resolved["apply_url"]
            safe_commit(db)
    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    letter, _, _ = _lazy_cover_preview(prof, uj, listing)
    kit = build_applicant_kit(current_user, prof, uj, listing, cover_letter=letter)
    raw_res_bytes, raw_res_fname = b"", (prof.resume_filename if prof else "") or ""
    if prof:
        try:
            raw_res_bytes, raw_res_fname, _, _ = resolve_job_resume_attachment(prof, uj, listing)
        except Exception:
            raw_res_bytes = b""
    return auto_fill_application_form(
        kit,
        resume_path=(prof.resume_path if prof else "") or "",
        resume_blob=(prof.resume_blob if prof else None),
        resume_filename=raw_res_fname,
        raw_resume_bytes=raw_res_bytes,
    )
