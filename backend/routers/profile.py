import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import MAX_RESUME_BYTES, PREMIUM_SOURCES, UPLOADS_DIR
from backend.database import db_write_lock, get_db, safe_commit
from backend.models import DEFAULT_ATS_DEFAULTS, User, UserProfile, UserSecrets
from backend.security import decrypt_secret, effective_daily_cap, encrypt_secret, get_current_user, is_user_premium
from backend.services.matcher import (
    SKILLS,
    extract_github_username_from_profile,
    extract_resume_text,
    find_skills,
    get_profile_skills,
    normalize_github_username,
    sync_github_profile,
)
from backend.services.outreach import test_user_smtp
from backend.services.scraper import ALL_SOURCES, rescore_user_jobs
from backend.services.storage import (
    export_user_sync_bundle,
    get_user_storage_stats,
    import_user_sync_bundle,
    prune_compact_storage,
    save_user_resume_file,
    unpack_resume_blob,
)

router = APIRouter(prefix="/api/profile", tags=["profile"])


def _get_or_init_profile(db: Session, user: User) -> UserProfile:
    prof = db.query(UserProfile).filter(UserProfile.user_id == user.id).first()
    if not prof:
        prof = UserProfile(user_id=user.id, full_name=user.full_name, contact_email=user.email, smtp_user=user.email)
        db.add(prof)
        db.commit()
        db.refresh(prof)
    return prof


def _get_or_init_secrets(db: Session, user: User) -> UserSecrets:
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == user.id).first()
    if not sec:
        sec = UserSecrets(user_id=user.id)
        db.add(sec)
        db.commit()
        db.refresh(sec)
    return sec


def _load_ats_defaults(prof: UserProfile) -> dict:
    try:
        raw = json.loads(getattr(prof, "ats_defaults_json", "") or "{}")
    except Exception:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    merged = dict(DEFAULT_ATS_DEFAULTS)
    merged.update(raw)
    return merged


def _serialize_profile(prof: UserProfile, sec: UserSecrets) -> dict:
    gh = json.loads(prof.github_cache_json or '{"username":"","skills":[],"projects":[]}')
    res_skills = json.loads(prof.resume_skills_json or "[]")
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    gh_skills = [sk for sk in (gh.get("skills") or []) if sk in SKILLS or sk in custom_skills]
    return {
        "full_name": prof.full_name,
        "contact_email": prof.contact_email,
        "phone": prof.phone,
        "location": prof.location,
        "headline": prof.headline,
        "summary": prof.summary,
        "availability_note": prof.availability_note,
        "github_user": prof.github_user,
        "github": gh,
        "links": json.loads(prof.links_json or "[]"),
        "custom_skills": custom_skills,
        "resume_filename": prof.resume_filename,
        "resume_text": prof.resume_text,
        "resume_skills": res_skills,
        "github_skills": gh_skills,
        "all_skills": get_profile_skills(prof),
        "search": {
            "titles": json.loads(prof.search_titles_json or "[]"),
            "exclude": json.loads(prof.search_exclude_json or "[]"),
            "locations": json.loads(prof.search_locations_json or "[]"),
            "min_score": prof.min_score,
            "max_experience_years": prof.max_experience_years,
        },
        "sources": {
            "enabled": json.loads(prof.enabled_sources_json or "[]"),
            "ats_boards": json.loads(getattr(prof, "ats_boards_json", "{}") or '{"greenhouse":[],"lever":[],"ashby":[]}'),
            "adzuna_country": prof.adzuna_country,
            "adzuna_where": prof.adzuna_where,
        },
        "apply": {
            "max_per_day": prof.max_per_day,
            "email_provider": getattr(prof, "email_provider", "auto") or "auto",
            "attach_cover_letter_pdf": bool(getattr(prof, "attach_cover_letter_pdf", True)),
            "tailor_resume_per_job": bool(getattr(prof, "tailor_resume_per_job", True)),
            "smtp_host": prof.smtp_host,
            "smtp_port": prof.smtp_port,
            "smtp_user": prof.smtp_user,
            "imap_host": prof.imap_host,
            "imap_port": prof.imap_port,
        },
        "ai": {
            "provider": prof.ai_provider,
            "gemini_model": prof.gemini_model,
            "claude_model": prof.claude_model,
        },
        "safety": {
            "verify_mx": prof.verify_mx,
            "dedupe_domain": prof.dedupe_domain,
            "excluded_domains": json.loads(prof.excluded_domains_json or "[]"),
        },
        "ats_defaults": _load_ats_defaults(prof),
        "onboarding_completed": prof.onboarding_completed,
        "keys": {
            "smtp_password_set": bool(sec.smtp_password_enc),
            "gmail_bridge_set": bool(getattr(sec, "gmail_bridge_url_enc", "")),
            "brevo_key_set": bool(getattr(sec, "brevo_api_key_enc", "")),
            "resend_key_set": bool(getattr(sec, "resend_api_key_enc", "")),
            "gemini_key_set": bool(sec.gemini_api_key_enc),
            "anthropic_key_set": bool(sec.anthropic_api_key_enc),
            "adzuna_set": bool(sec.adzuna_app_id_enc and sec.adzuna_app_key_enc),
            "jsearch_key_set": bool(getattr(sec, "jsearch_api_key_enc", "")),
            "jooble_key_set": bool(getattr(sec, "jooble_api_key_enc", "")),
        },
    }


@router.get("")
def get_profile(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    sec = _get_or_init_secrets(db, current_user)
    return _serialize_profile(prof, sec)


class ProfileUpdateIn(BaseModel):
    full_name: str | None = None
    contact_email: str | None = None
    phone: str | None = None
    location: str | None = None
    headline: str | None = None
    summary: str | None = None
    availability_note: str | None = None
    github_user: str | None = None
    links: list[str] | None = None
    custom_skills: list[str] | None = None
    resume_text_override: str | None = None
    search: dict | None = None
    sources: dict | None = None
    apply: dict | None = None
    ai: dict | None = None
    safety: dict | None = None
    ats_defaults: dict | None = None
    onboarding_completed: bool | None = None
    rescore: bool = False


@router.put("")
def update_profile(payload: ProfileUpdateIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    sec = _get_or_init_secrets(db, current_user)

    for field in ("full_name", "contact_email", "phone", "location", "headline", "summary", "availability_note"):
        val = getattr(payload, field)
        if val is not None:
            setattr(prof, field, val.strip())
    if payload.github_user is not None:
        prof.github_user = normalize_github_username(payload.github_user)
    if payload.full_name is not None and payload.full_name.strip():
        current_user.full_name = payload.full_name.strip()
    if payload.links is not None:
        prof.links_json = json.dumps([str(x).strip() for x in payload.links if str(x).strip()])
    if payload.custom_skills is not None:
        cleaned_custom = [str(s).strip().lower() for s in payload.custom_skills if str(s).strip()]
        prof.custom_skills_json = json.dumps(cleaned_custom)
        if prof.resume_text:
            prof.resume_skills_json = json.dumps(find_skills(prof.resume_text, extra_skills=cleaned_custom))
    if payload.resume_text_override is not None:
        prof.resume_text = payload.resume_text_override[:40000]
        custom = json.loads(prof.custom_skills_json or "[]")
        res_skills = find_skills(prof.resume_text, extra_skills=custom)
        prof.resume_skills_json = json.dumps(res_skills)
        if not prof.resume_filename:
            save_user_resume_file(
                prof,
                current_user.id,
                prof.resume_text.encode("utf-8"),
                "pasted_resume.txt",
                prof.resume_text,
                "pasted_resume.txt",
                res_skills,
            )

    if payload.search is not None:
        s = payload.search
        if "titles" in s:
            prof.search_titles_json = json.dumps([str(x).strip() for x in s["titles"] if str(x).strip()])
        if "exclude" in s:
            prof.search_exclude_json = json.dumps([str(x).strip() for x in s["exclude"] if str(x).strip()])
        if "locations" in s:
            prof.search_locations_json = json.dumps([str(x).strip() for x in s["locations"] if str(x).strip()])
        if "min_score" in s:
            prof.min_score = max(0, min(100, int(s["min_score"])))
        if "max_experience_years" in s:
            prof.max_experience_years = max(0, min(20, int(s["max_experience_years"])))

    if payload.sources is not None:
        src = payload.sources
        if "enabled" in src:
            chosen = [x for x in src["enabled"] if x in ALL_SOURCES]
            if not is_user_premium(current_user):
                chosen = [x for x in chosen if x not in PREMIUM_SOURCES]
            prof.enabled_sources_json = json.dumps(chosen)
        if "ats_boards" in src and isinstance(src["ats_boards"], dict):
            boards = {
                k: [str(x).strip() for x in src["ats_boards"].get(k, []) if str(x).strip()]
                for k in ("greenhouse", "lever", "ashby", "smartrecruiters", "workday")
            }
            prof.ats_boards_json = json.dumps(boards)
        if "adzuna_country" in src:
            prof.adzuna_country = str(src["adzuna_country"]).strip() or "in"
        if "adzuna_where" in src:
            prof.adzuna_where = str(src["adzuna_where"]).strip()

    if payload.apply is not None:
        ap = payload.apply
        if "max_per_day" in ap:
            prof.max_per_day = effective_daily_cap(current_user, ap["max_per_day"])
        if "email_provider" in ap:
            ep = str(ap["email_provider"]).strip().lower()
            if ep in ("auto", "gmail_bridge", "brevo", "resend", "smtp"):
                prof.email_provider = ep
        if "attach_cover_letter_pdf" in ap:
            prof.attach_cover_letter_pdf = bool(ap["attach_cover_letter_pdf"])
        if "tailor_resume_per_job" in ap:
            prof.tailor_resume_per_job = bool(ap["tailor_resume_per_job"])
        if "smtp_host" in ap:
            prof.smtp_host = str(ap["smtp_host"]).strip() or "smtp.gmail.com"
        if "smtp_port" in ap:
            prof.smtp_port = int(ap["smtp_port"])
        if "smtp_user" in ap:
            prof.smtp_user = str(ap["smtp_user"]).strip()
        if "imap_host" in ap:
            prof.imap_host = str(ap["imap_host"]).strip()
        if "imap_port" in ap:
            prof.imap_port = int(ap["imap_port"])

    if payload.ai is not None:
        ai = payload.ai
        if "provider" in ai:
            prof.ai_provider = str(ai["provider"]).strip() or "auto"
        if "gemini_model" in ai:
            prof.gemini_model = str(ai["gemini_model"]).strip() or "gemini-flash-lite-latest"
        if "claude_model" in ai:
            prof.claude_model = str(ai["claude_model"]).strip() or "claude-sonnet-5-5"

    if payload.safety is not None:
        sf = payload.safety
        if "verify_mx" in sf:
            prof.verify_mx = bool(sf["verify_mx"])
        if "dedupe_domain" in sf:
            prof.dedupe_domain = bool(sf["dedupe_domain"])
        if "excluded_domains" in sf:
            prof.excluded_domains_json = json.dumps([str(x).strip().lower() for x in sf["excluded_domains"] if str(x).strip()])

    if payload.ats_defaults is not None and isinstance(payload.ats_defaults, dict):
        cur = _load_ats_defaults(prof)
        ad = payload.ats_defaults
        if "work_authorized_countries" in ad and isinstance(ad["work_authorized_countries"], list):
            cur["work_authorized_countries"] = [str(x).strip() for x in ad["work_authorized_countries"] if str(x).strip()]
        if "requires_sponsorship" in ad:
            cur["requires_sponsorship"] = bool(ad["requires_sponsorship"])
        if "experience_years" in ad:
            cur["experience_years"] = str(ad["experience_years"]).strip()[:16]
        if "notice_period" in ad:
            cur["notice_period"] = str(ad["notice_period"]).strip()[:60]
        if "willing_to_relocate" in ad:
            cur["willing_to_relocate"] = bool(ad["willing_to_relocate"])
        if "remote_ready" in ad:
            cur["remote_ready"] = bool(ad["remote_ready"])
        if "expected_salary" in ad:
            cur["expected_salary"] = str(ad["expected_salary"]).strip()[:80]
        if "decline_eeo" in ad:
            cur["decline_eeo"] = bool(ad["decline_eeo"])
        if "privacy_consent" in ad:
            cur["privacy_consent"] = bool(ad["privacy_consent"])
        prof.ats_defaults_json = json.dumps(cur)

    if payload.onboarding_completed is not None:
        prof.onboarding_completed = bool(payload.onboarding_completed)

    with db_write_lock:
        safe_commit(db)
    db.refresh(prof)
    rescore_res = rescore_user_jobs(db, current_user.id, prof) if payload.rescore else None
    return {"ok": True, "profile": _serialize_profile(prof, sec), "rescore": rescore_res}


@router.post("/resume")
async def upload_resume(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filename = Path(file.filename or "resume.pdf").name
    ext = Path(filename).suffix.lower()
    if ext not in (".pdf", ".docx", ".tex", ".txt", ".md"):
        raise HTTPException(status_code=400, detail="Unsupported file type. Upload .pdf, .docx, .tex, .txt, or .md.")
    raw = await file.read()
    if len(raw) > MAX_RESUME_BYTES:
        mb = MAX_RESUME_BYTES // (1024 * 1024)
        raise HTTPException(status_code=400, detail=f"Resume exceeds {mb} MB limit (keeps cloud database compact).")
    try:
        text = extract_resume_text(raw, filename=filename)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not parse resume: {e}")

    prof = _get_or_init_profile(db, current_user)
    custom = json.loads(prof.custom_skills_json or "[]")
    res_skills = find_skills(text, extra_skills=custom)
    save_user_resume_file(prof, current_user.id, raw, filename, text, f"resume{ext}", res_skills)
    safe_commit(db)

    return {
        "ok": True,
        "resume_filename": filename,
        "resume_skills": res_skills,
        "all_skills": get_profile_skills(prof),
        "char_count": len(text),
    }


@router.get("/resume-file")
def download_resume_file(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Serve the user's uploaded resume binary for local browser auto-fill & Chrome extension attachment."""
    prof = _get_or_init_profile(db, current_user)
    raw = unpack_resume_blob(prof.resume_blob) if prof.resume_blob else b""
    if not raw and prof.resume_path:
        p = Path(prof.resume_path)
        if p.is_file():
            raw = p.read_bytes()
    if not raw:
        raise HTTPException(status_code=404, detail="No resume file uploaded yet.")
    fname = Path(prof.resume_filename or "resume.pdf").name
    ext = Path(fname).suffix.lower()
    mime = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".txt": "text/plain; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
    }.get(ext, "application/octet-stream")
    return Response(
        content=raw,
        media_type=mime,
        headers={
            "Content-Disposition": f'inline; filename="{fname}"',
            "X-Resume-Filename": fname,
        },
    )


class GithubSyncIn(BaseModel):
    github_user: str | None = None


@router.post("/github-sync")
def github_sync(
    payload: GithubSyncIn | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    prof = _get_or_init_profile(db, current_user)
    req_user = normalize_github_username(payload.github_user or "") if payload else ""
    gh_user = req_user or extract_github_username_from_profile(prof)
    if not gh_user:
        raise HTTPException(status_code=400, detail="Set your GitHub username first.")
    try:
        gh = sync_github_profile(gh_user)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"GitHub sync failed: {e}")
    prof.github_user = gh_user
    prof.github_cache_json = json.dumps(gh)
    safe_commit(db)
    return {"ok": True, "github": gh, "all_skills": get_profile_skills(prof)}


class SecretsIn(BaseModel):
    smtp_password: str | None = None
    gmail_bridge_url: str | None = None
    brevo_key: str | None = None
    resend_key: str | None = None
    gemini_key: str | None = None
    anthropic_key: str | None = None
    adzuna_app_id: str | None = None
    adzuna_app_key: str | None = None
    jsearch_key: str | None = None
    jooble_key: str | None = None
    clear_smtp_password: bool = False
    clear_gmail_bridge_url: bool = False
    clear_brevo_key: bool = False
    clear_resend_key: bool = False
    clear_gemini_key: bool = False
    clear_anthropic_key: bool = False


@router.put("/secrets")
def update_secrets(payload: SecretsIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sec = _get_or_init_secrets(db, current_user)
    if payload.clear_smtp_password:
        sec.smtp_password_enc = ""
    elif payload.smtp_password:
        sec.smtp_password_enc = encrypt_secret(payload.smtp_password.replace(" ", "").strip())

    if payload.clear_gmail_bridge_url:
        sec.gmail_bridge_url_enc = ""
    elif payload.gmail_bridge_url:
        sec.gmail_bridge_url_enc = encrypt_secret(payload.gmail_bridge_url.strip())

    if payload.clear_brevo_key:
        sec.brevo_api_key_enc = ""
    elif payload.brevo_key:
        sec.brevo_api_key_enc = encrypt_secret(payload.brevo_key)

    if payload.clear_resend_key:
        sec.resend_api_key_enc = ""
    elif payload.resend_key:
        sec.resend_api_key_enc = encrypt_secret(payload.resend_key)

    if payload.clear_gemini_key:
        sec.gemini_api_key_enc = ""
    elif payload.gemini_key:
        sec.gemini_api_key_enc = encrypt_secret(payload.gemini_key)

    if payload.clear_anthropic_key:
        sec.anthropic_api_key_enc = ""
    elif payload.anthropic_key:
        sec.anthropic_api_key_enc = encrypt_secret(payload.anthropic_key)

    if payload.adzuna_app_id is not None:
        sec.adzuna_app_id_enc = encrypt_secret(payload.adzuna_app_id)
    if payload.adzuna_app_key is not None:
        sec.adzuna_app_key_enc = encrypt_secret(payload.adzuna_app_key)
    if payload.jsearch_key is not None:
        sec.jsearch_api_key_enc = encrypt_secret(payload.jsearch_key)
    if payload.jooble_key is not None:
        sec.jooble_api_key_enc = encrypt_secret(payload.jooble_key)

    safe_commit(db)
    return {
        "ok": True,
        "keys": {
            "smtp_password_set": bool(sec.smtp_password_enc),
            "gmail_bridge_set": bool(getattr(sec, "gmail_bridge_url_enc", "")),
            "brevo_key_set": bool(getattr(sec, "brevo_api_key_enc", "")),
            "resend_key_set": bool(getattr(sec, "resend_api_key_enc", "")),
            "gemini_key_set": bool(sec.gemini_api_key_enc),
            "anthropic_key_set": bool(sec.anthropic_api_key_enc),
            "adzuna_set": bool(sec.adzuna_app_id_enc and sec.adzuna_app_key_enc),
            "jsearch_key_set": bool(getattr(sec, "jsearch_api_key_enc", "")),
            "jooble_key_set": bool(getattr(sec, "jooble_api_key_enc", "")),
        },
    }


@router.post("/test-smtp")
def test_smtp_conn(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    sec = _get_or_init_secrets(db, current_user)
    secrets_dict = {
        "smtp_password": decrypt_secret(sec.smtp_password_enc),
        "gmail_bridge_url": decrypt_secret(getattr(sec, "gmail_bridge_url_enc", "")),
        "brevo_api_key": decrypt_secret(getattr(sec, "brevo_api_key_enc", "")),
        "resend_api_key": decrypt_secret(getattr(sec, "resend_api_key_enc", "")),
    }
    try:
        res = test_user_smtp(prof, secrets_dict)
        return {"ok": True, **res}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/storage")
def profile_storage_stats(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return {"ok": True, **get_user_storage_stats(db, current_user.id)}


@router.post("/compact-storage")
def compact_profile_storage(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    res = prune_compact_storage(db, user_id=current_user.id, force=True)
    return {"ok": True, "compacted": res, "storage": get_user_storage_stats(db, current_user.id)}


@router.get("/export-sync")
def export_sync_history(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    bundle = export_user_sync_bundle(db, current_user.id)
    return Response(
        content=json.dumps(bundle, separators=(",", ":")),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="pinghr_sync_history.json"'},
    )


@router.post("/import-sync")
def import_sync_history(payload: dict, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        res = import_user_sync_bundle(db, current_user.id, payload)
        return {"ok": True, **res, "storage": get_user_storage_stats(db, current_user.id)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
