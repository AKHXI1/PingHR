import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from backend.config import MAX_RESUME_BYTES, UPLOADS_DIR
from backend.database import get_db, safe_commit
from backend.models import JobListing, User, UserJob, UserProfile, UserSecrets
from backend.security import decrypt_secret, get_current_user, is_user_premium
from backend.services.ats_checker import analyze_resume_ats, run_ai_ats_review
from backend.services.matcher import extract_resume_text, find_skills
from backend.services.storage import save_user_resume_file, unpack_resume_blob

router = APIRouter(prefix="/api/ats", tags=["ats"])


def _secrets_dict(sec: UserSecrets | None) -> dict:
    if not sec:
        return {}
    return {
        "gemini_api_key": decrypt_secret(sec.gemini_api_key_enc),
        "anthropic_api_key": decrypt_secret(sec.anthropic_api_key_enc),
    }


@router.post("/analyze")
async def analyze_ats(
    file: UploadFile | None = File(default=None),
    job_description: str = Form(default=""),
    user_job_id: int | None = Form(default=None),
    set_as_profile_resume: bool = Form(default=False),
    include_ai: bool = Form(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if include_ai and not is_user_premium(current_user):
        raise HTTPException(
            status_code=403,
            detail="AI Deep Review & Bullet Rewrites are Premium features. Request Premium access in the Feedback tab!",
        )

    prof = db.query(UserProfile).filter(UserProfile.user_id == current_user.id).first()
    sec = db.query(UserSecrets).filter(UserSecrets.user_id == current_user.id).first()
    custom_skills = json.loads(prof.custom_skills_json or "[]") if prof else []

    raw_bytes: bytes | None = None
    filename = "resume.txt"
    resume_text = ""

    if file is not None and file.filename:
        filename = Path(file.filename).name
        ext = Path(filename).suffix.lower()
        if ext not in (".pdf", ".docx", ".tex", ".txt", ".md"):
            raise HTTPException(status_code=400, detail="Unsupported file type. Upload .pdf, .docx, .tex, .txt, or .md.")
        raw_bytes = await file.read()
        if len(raw_bytes) > MAX_RESUME_BYTES:
            mb = MAX_RESUME_BYTES // (1024 * 1024)
            raise HTTPException(status_code=400, detail=f"Resume exceeds {mb} MB limit (keeps cloud database compact).")
        try:
            resume_text = extract_resume_text(raw_bytes, filename=filename)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not parse resume: {e}")

        if set_as_profile_resume and prof:
            save_user_resume_file(
                prof,
                current_user.id,
                raw_bytes,
                filename,
                resume_text,
                f"resume{ext}",
                find_skills(resume_text, extra_skills=custom_skills),
            )
            safe_commit(db)
    else:
        if not prof or not (prof.resume_text or "").strip():
            raise HTTPException(status_code=400, detail="No saved resume found. Upload a resume file to run the ATS check.")
        filename = prof.resume_filename or "resume.txt"
        resume_text = prof.resume_text
        if prof.resume_path and Path(prof.resume_path).exists():
            try:
                raw_bytes = Path(prof.resume_path).read_bytes()
            except Exception:
                raw_bytes = None
        if raw_bytes is None and getattr(prof, "resume_blob", None):
            raw_bytes = unpack_resume_blob(prof.resume_blob)

    jd_text = (job_description or "").strip()
    matched_job_title = ""
    if user_job_id:
        row = (
            db.query(UserJob, JobListing)
            .join(JobListing, UserJob.job_id == JobListing.id)
            .filter(UserJob.id == user_job_id, UserJob.user_id == current_user.id)
            .first()
        )
        if row:
            matched_job_title = f"{row[1].title} @ {row[1].company}"
            if not jd_text:
                jd_text = f"{row[1].title}\n{row[1].description}"

    try:
        report = analyze_resume_ats(
            resume_text=resume_text,
            filename=filename,
            raw_bytes=raw_bytes,
            job_description=jd_text,
            custom_skills=custom_skills,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    ai_review = None
    if include_ai and prof:
        ai_review = run_ai_ats_review(prof, _secrets_dict(sec), resume_text, report, jd_text)

    return {
        "ok": True,
        "report": report,
        "ai_review": ai_review,
        "matched_job_title": matched_job_title,
        "updated_profile_resume": bool(file is not None and set_as_profile_resume),
    }
