import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import UPLOADS_DIR
from backend.database import db_write_lock, get_db, safe_commit
from backend.models import JobListing, User, UserJob, UserProfile, UserSecrets
from backend.security import decrypt_secret, get_current_user
from backend.services.ats_checker import analyze_resume_ats
from backend.services.matcher import find_skills, get_profile_skills
from backend.services.resume_builder import (
    ai_tailor_resume,
    draft_to_docx_bytes,
    draft_to_latex,
    draft_to_pdf_bytes,
    draft_to_plain_text,
    normalize_draft,
    parse_latex_to_draft,
    parse_resume_to_draft,
)
from backend.services.scraper import rescore_user_jobs
from backend.services.storage import save_user_resume_file, unpack_resume_blob

router = APIRouter(prefix="/api/resume", tags=["resume"])


def _get_or_init_profile(db: Session, user: User) -> UserProfile:
    prof = db.query(UserProfile).filter(UserProfile.user_id == user.id).first()
    if not prof:
        prof = UserProfile(user_id=user.id, full_name=user.full_name, contact_email=user.email, smtp_user=user.email)
        db.add(prof)
        safe_commit(db)
        db.refresh(prof)
    return prof


def _secrets_dict(sec: UserSecrets | None) -> dict:
    if not sec:
        return {}
    return {
        "gemini_api_key": decrypt_secret(sec.gemini_api_key_enc),
        "anthropic_api_key": decrypt_secret(sec.anthropic_api_key_enc),
    }


def _resolve_jd(db: Session, user_id: int, user_job_id: int | None, job_description: str) -> tuple[str, str, str]:
    jd_text = (job_description or "").strip()
    job_title = ""
    company = ""
    if user_job_id:
        row = (
            db.query(UserJob, JobListing)
            .join(JobListing, UserJob.job_id == JobListing.id)
            .filter(UserJob.id == user_job_id, UserJob.user_id == user_id)
            .first()
        )
        if row:
            job_title = row[1].title or ""
            company = row[1].company or ""
            if not jd_text:
                jd_text = f"{job_title}\n{row[1].description or ''}".strip()
    return jd_text, job_title, company


def _safe_filename(draft: dict, ext: str, requested: str | None = None) -> str:
    base = (requested or "").strip()
    if not base:
        name = (draft.get("personal", {}).get("full_name") or "Resume").strip()
        slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "Resume"
        base = f"{slug}_Resume"
    else:
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(base).stem).strip("._-") or "Resume"
    return f"{base}.{ext}"


def _compute_ats(draft: dict, custom_skills: list[str], jd_text: str = "", raw_bytes: bytes | None = None, ext: str = "pdf") -> dict | None:
    plain = draft_to_plain_text(draft).strip()
    if not plain:
        return None
    try:
        return analyze_resume_ats(
            resume_text=plain,
            filename=f"resume.{ext}",
            raw_bytes=raw_bytes,
            job_description=jd_text,
            custom_skills=custom_skills,
        )
    except ValueError:
        return None


@router.get("/draft")
def get_resume_draft(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    has_saved = False
    draft = None

    if (getattr(prof, "resume_draft_json", "") or "").strip():
        try:
            draft = normalize_draft(json.loads(prof.resume_draft_json))
            has_saved = True
        except Exception:
            draft = None

    if draft is None:
        draft = parse_resume_to_draft(prof)

    ats = _compute_ats(draft, custom_skills)
    return {
        "ok": True,
        "draft": draft,
        "has_saved_draft": has_saved,
        "active_resume_filename": prof.resume_filename or "",
        "ats": ats,
    }


@router.post("/reimport")
def reimport_resume_draft(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    draft = None
    if (prof.resume_filename or "").lower().endswith(".tex"):
        raw_bytes = b""
        if prof.resume_path and Path(prof.resume_path).exists():
            try:
                raw_bytes = Path(prof.resume_path).read_bytes()
            except Exception:
                raw_bytes = b""
        if not raw_bytes and getattr(prof, "resume_blob", None):
            raw_bytes = unpack_resume_blob(prof.resume_blob)
        if raw_bytes:
            draft = parse_latex_to_draft(raw_bytes.decode("utf-8", errors="replace"), profile=prof)
    if draft is None:
        draft = parse_resume_to_draft(prof)
    ats = _compute_ats(draft, custom_skills)
    return {"ok": True, "draft": draft, "ats": ats}


class DraftPayloadIn(BaseModel):
    draft: dict
    user_job_id: int | None = None
    job_description: str = ""


@router.put("/draft")
def save_resume_draft(payload: DraftPayloadIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    draft = normalize_draft(payload.draft)
    prof.resume_draft_json = json.dumps(draft)
    with db_write_lock:
        safe_commit(db)
    jd_text, _, _ = _resolve_jd(db, current_user.id, payload.user_job_id, payload.job_description)
    ats = _compute_ats(draft, custom_skills, jd_text=jd_text)
    return {"ok": True, "draft": draft, "ats": ats}


@router.post("/ats-preview")
def preview_resume_ats(payload: DraftPayloadIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    draft = normalize_draft(payload.draft)
    jd_text, job_title, company = _resolve_jd(db, current_user.id, payload.user_job_id, payload.job_description)
    pdf_bytes = draft_to_pdf_bytes(draft)
    ats = _compute_ats(draft, custom_skills, jd_text=jd_text, raw_bytes=pdf_bytes, ext="pdf")
    return {
        "ok": True,
        "ats": ats,
        "matched_job_title": f"{job_title} @ {company}".strip(" @") if job_title else "",
    }


class ExportIn(BaseModel):
    draft: dict
    format: str = "pdf"
    filename: str | None = None


@router.post("/export")
def export_resume_file(payload: ExportIn, current_user: User = Depends(get_current_user)):
    draft = normalize_draft(payload.draft)
    fmt = (payload.format or "pdf").strip().lower()
    if fmt not in ("pdf", "docx", "tex"):
        raise HTTPException(status_code=400, detail="Unsupported export format. Choose 'pdf', 'docx', or 'tex'.")

    if fmt == "pdf":
        raw = draft_to_pdf_bytes(draft)
        media_type = "application/pdf"
    elif fmt == "tex":
        raw = draft_to_latex(draft).encode("utf-8")
        media_type = "application/x-tex; charset=utf-8"
    else:
        raw = draft_to_docx_bytes(draft)
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    fname = _safe_filename(draft, fmt, payload.filename)
    return Response(
        content=raw,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


class LatexFromDraftIn(BaseModel):
    draft: dict


@router.post("/latex/from-draft")
def convert_draft_to_latex(payload: LatexFromDraftIn, current_user: User = Depends(get_current_user)):
    draft = normalize_draft(payload.draft)
    return {"ok": True, "latex": draft_to_latex(draft)}


class LatexToDraftIn(BaseModel):
    latex: str
    job_description: str = ""
    user_job_id: int | None = None


@router.post("/latex/to-draft")
def parse_latex_source_to_draft(payload: LatexToDraftIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    tex = (payload.latex or "").strip()
    if not tex:
        raise HTTPException(status_code=400, detail="Paste LaTeX (.tex) code first.")
    prof = _get_or_init_profile(db, current_user)
    draft = parse_latex_to_draft(tex, profile=prof)
    jd_text, _, _ = _resolve_jd(db, current_user.id, payload.user_job_id, payload.job_description)
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    ats = analyze_resume_ats(
        resume_text=draft_to_plain_text(draft).strip() or " ",
        filename="resume.tex",
        raw_bytes=tex.encode("utf-8", errors="replace"),
        job_description=jd_text,
        custom_skills=custom_skills,
    ) if draft_to_plain_text(draft).strip() else None
    return {"ok": True, "draft": draft, "ats": ats}


class PublishIn(BaseModel):
    draft: dict
    format: str = "pdf"
    sync_profile: bool = True
    rescore: bool = True
    filename: str | None = None


@router.post("/publish")
def publish_resume(payload: PublishIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    draft = normalize_draft(payload.draft)
    plain_text = draft_to_plain_text(draft).strip()
    if not plain_text:
        raise HTTPException(status_code=400, detail="Resume draft is empty. Fill in at least your name and one section before saving.")

    fmt = (payload.format or "pdf").strip().lower()
    if fmt not in ("pdf", "docx"):
        fmt = "pdf"

    raw_bytes = draft_to_pdf_bytes(draft) if fmt == "pdf" else draft_to_docx_bytes(draft)
    fname = _safe_filename(draft, fmt, payload.filename)

    custom_skills = json.loads(prof.custom_skills_json or "[]")
    res_skills = find_skills(plain_text, extra_skills=custom_skills)

    prof.resume_draft_json = json.dumps(draft)
    save_user_resume_file(prof, current_user.id, raw_bytes, fname, plain_text, f"resume.{fmt}", res_skills)

    if payload.sync_profile:
        p = draft["personal"]
        if p["full_name"]:
            prof.full_name = p["full_name"]
            current_user.full_name = p["full_name"]
        if p["email"]:
            prof.contact_email = p["email"]
        if p["phone"]:
            prof.phone = p["phone"]
        if p["location"]:
            prof.location = p["location"]
        if p["headline"]:
            prof.headline = p["headline"]
        if draft["summary"]:
            prof.summary = draft["summary"]
        if p["links"]:
            prof.links_json = json.dumps(p["links"])

    with db_write_lock:
        safe_commit(db)
    db.refresh(prof)

    rescore_res = rescore_user_jobs(db, current_user.id, prof) if payload.rescore else None
    ats = _compute_ats(draft, custom_skills, raw_bytes=raw_bytes, ext=fmt)

    return {
        "ok": True,
        "draft": draft,
        "resume_filename": fname,
        "resume_skills": res_skills,
        "all_skills": get_profile_skills(prof),
        "ats": ats,
        "rescore": rescore_res,
    }


class AiTailorIn(BaseModel):
    draft: dict
    user_job_id: int | None = None
    job_description: str = ""
    mode: str = "tailor"


@router.post("/ai-tailor")
def tailor_resume(payload: AiTailorIn, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    prof = _get_or_init_profile(db, current_user)
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    draft = normalize_draft(payload.draft)
    if not draft_to_plain_text(draft).strip():
        raise HTTPException(status_code=400, detail="Add some content to your resume before running AI Polish / Tailor.")

    jd_text, job_title, company = _resolve_jd(db, current_user.id, payload.user_job_id, payload.job_description)
    suggestions = ai_tailor_resume(
        profile=prof,
        secrets_dict=_secrets_dict(sec),
        draft=draft,
        job_description=jd_text,
        job_title=job_title,
        company=company,
        mode=payload.mode or "tailor",
    )
    custom_skills = json.loads(prof.custom_skills_json or "[]")
    ats = _compute_ats(draft, custom_skills, jd_text=jd_text)
    return {
        "ok": True,
        "suggestions": suggestions,
        "ats": ats,
        "matched_job_title": f"{job_title} @ {company}".strip(" @") if job_title else "",
    }
