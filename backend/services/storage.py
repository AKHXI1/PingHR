import json
import time
import zlib
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from backend.config import DATABASE_URL, DATA_DIR, UPLOADS_DIR
from backend.database import safe_commit
from backend.models import (
    BouncedEmail,
    JobListing,
    SentHash,
    UserAutopilotState,
    UserDismissedJob,
    UserJob,
    UserProfile,
    UserSession,
    utcnow,
)

_BLOB_MAGIC = b"PZ1\x00"
_LAST_GLOBAL_PRUNE = 0.0


def pack_resume_blob(raw: bytes | None) -> bytes | None:
    """Compress resume bytes transparently when zlib shrinks storage footprint."""
    if not raw:
        return raw
    data = bytes(raw)
    if data.startswith(_BLOB_MAGIC):
        return data
    compressed = zlib.compress(data, level=6)
    if len(compressed) + len(_BLOB_MAGIC) < len(data):
        return _BLOB_MAGIC + compressed
    return data


def unpack_resume_blob(blob: bytes | memoryview | bytearray | None) -> bytes:
    """Unpack stored resume blob (supports both compressed PZ1 blobs and legacy raw bytes)."""
    if not blob:
        return b""
    data = bytes(blob)
    if data.startswith(_BLOB_MAGIC):
        try:
            return zlib.decompress(data[len(_BLOB_MAGIC) :])
        except Exception:
            return b""
    return data


def _cleanup_old_user_resume_files(user_dir: Path, keep_name: str) -> None:
    if not user_dir.is_dir():
        return
    for p in user_dir.iterdir():
        if p.is_file() and p.name != keep_name:
            try:
                p.unlink()
            except Exception:
                pass


def save_user_resume_file(
    prof: UserProfile,
    user_id: int,
    raw_bytes: bytes,
    filename: str,
    resume_text: str,
    dest_name: str,
    skills: list[str],
) -> Path:
    """Persist single active resume file on disk and compressed blob + bounded text in DB."""
    user_dir = UPLOADS_DIR / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_old_user_resume_files(user_dir, dest_name)
    dest = user_dir / dest_name
    dest.write_bytes(raw_bytes)

    prof.resume_filename = filename[:255]
    prof.resume_path = str(dest)
    prof.resume_blob = pack_resume_blob(raw_bytes)
    prof.resume_text = (resume_text or "")[:40000]
    prof.resume_skills_json = json.dumps(skills)
    return dest


def compact_user_job_row(uj: UserJob) -> bool:
    """Strip heavy draft/snippet text from non-active (bounced/skip/rejected) rows while keeping bounce & note metadata."""
    changed = False
    if uj.status in ("bounced", "skip", "rejected"):
        if uj.cover_letter:
            uj.cover_letter = ""
            changed = True
        if uj.email_subject:
            uj.email_subject = ""
            changed = True
        if uj.fit_reason:
            uj.fit_reason = ""
            changed = True
    if uj.reply_snippet and len(uj.reply_snippet) > 220:
        uj.reply_snippet = uj.reply_snippet[:220]
        changed = True
    if uj.reply_from and len(uj.reply_from) > 160:
        uj.reply_from = uj.reply_from[:160]
        changed = True
    if uj.reply_subject and len(uj.reply_subject) > 180:
        uj.reply_subject = uj.reply_subject[:180]
        changed = True
    if uj.notes and len(uj.notes) > 280:
        uj.notes = uj.notes[-280:]
        changed = True
    return changed


def prune_compact_storage(db: Session, user_id: int | None = None, force: bool = False) -> dict:
    """Compact user bounce/skip records and clean unreferenced listings/expired sessions to keep DB lean."""
    global _LAST_GLOBAL_PRUNE
    now_ts = time.time()
    if not force and user_id is None and (now_ts - _LAST_GLOBAL_PRUNE) < 1800:
        return {"skipped": True}

    now_dt = utcnow()
    stats = {
        "expired_sessions_deleted": 0,
        "compacted_jobs": 0,
        "pruned_listings": 0,
        "pruned_hashes": 0,
        "compacted_logs": 0,
    }

    # 1. Remove expired login sessions
    stats["expired_sessions_deleted"] = (
        db.query(UserSession).filter(UserSession.expires_at < now_dt).delete(synchronize_session=False)
    )

    # 2. Compact heavy text on bounced/skip/rejected UserJob rows (bounced rows STAY in DB!)
    uq = db.query(UserJob).filter(
        UserJob.status.in_(("bounced", "skip", "rejected")),
        or_(
            UserJob.cover_letter != "",
            UserJob.email_subject != "",
            UserJob.fit_reason != "",
            func.length(UserJob.reply_snippet) > 220,
            func.length(UserJob.notes) > 280,
        ),
    )
    if user_id is not None:
        uq = uq.filter(UserJob.user_id == user_id)
    for uj in uq.limit(500).all():
        if compact_user_job_row(uj):
            stats["compacted_jobs"] += 1

    # 3. Trim autopilot logs cleanly
    aq = db.query(UserAutopilotState)
    if user_id is not None:
        aq = aq.filter(UserAutopilotState.user_id == user_id)
    for ap_st in aq.all():
        try:
            logs = json.loads(ap_st.logs_json or "[]")
            if isinstance(logs, list) and len(logs) > 40:
                ap_st.logs_json = json.dumps(logs[-40:])
                stats["compacted_logs"] += 1
        except Exception:
            pass

    # 4. Global housekeeping (at most every 30m unless forced)
    if force or (now_ts - _LAST_GLOBAL_PRUNE) >= 1800:
        _LAST_GLOBAL_PRUNE = now_ts
        hash_cutoff = now_dt - timedelta(days=90)
        stats["pruned_hashes"] = (
            db.query(SentHash).filter(SentHash.created_at < hash_cutoff).delete(synchronize_session=False)
        )
        stale_cutoff = now_dt - timedelta(days=21)
        has_uj = db.query(UserJob.id).filter(UserJob.job_id == JobListing.id).exists()
        has_dm = db.query(UserDismissedJob.id).filter(UserDismissedJob.job_id == JobListing.id).exists()
        stats["pruned_listings"] = (
            db.query(JobListing)
            .filter(JobListing.fetched_at < stale_cutoff, ~has_uj, ~has_dm)
            .delete(synchronize_session=False)
        )

    safe_commit(db)
    return stats


def get_user_storage_stats(db: Session, user_id: int) -> dict:
    """Return compact per-user storage and bounce retention metrics."""
    prof = db.query(UserProfile).filter(UserProfile.user_id == user_id).first()
    blob_bytes = len(prof.resume_blob) if (prof and prof.resume_blob) else 0
    raw_bytes = len(unpack_resume_blob(prof.resume_blob)) if (prof and prof.resume_blob) else 0
    user_jobs_total = db.query(UserJob).filter(UserJob.user_id == user_id).count()
    bounced_jobs = db.query(UserJob).filter(UserJob.user_id == user_id, UserJob.status == "bounced").count()
    bounced_emails = db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id).count()
    dismissed_jobs = db.query(UserDismissedJob).filter(UserDismissedJob.user_id == user_id).count()
    shared_catalog = db.query(JobListing).count()

    db_file_kb = None
    if DATABASE_URL.startswith("sqlite"):
        db_path = Path(DATA_DIR) / "jobpilot.db"
        if db_path.is_file():
            db_file_kb = round(db_path.stat().st_size / 1024.0, 1)

    return {
        "resume_stored_kb": round(blob_bytes / 1024.0, 1),
        "resume_original_kb": round(raw_bytes / 1024.0, 1),
        "user_jobs_count": user_jobs_total,
        "bounced_jobs_kept": bounced_jobs,
        "bounced_emails_blocked": bounced_emails,
        "dismissed_compact_count": dismissed_jobs,
        "shared_catalog_count": shared_catalog,
        "db_file_kb": db_file_kb,
    }
