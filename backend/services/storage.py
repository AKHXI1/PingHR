import json
import time
import zlib
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from backend.config import DATABASE_URL, DATA_DIR, UPLOADS_DIR
from backend.database import safe_commit
from backend.models import (
    BouncedEmail,
    JobListing,
    SentHash,
    SentRecipient,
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
        stale_cutoff = now_dt - timedelta(days=3)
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
    sent_recipients = db.query(SentRecipient).filter(SentRecipient.user_id == user_id).count()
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
        "sent_recipients_kept": sent_recipients,
        "dismissed_compact_count": dismissed_jobs,
        "shared_catalog_count": shared_catalog,
        "db_file_kb": db_file_kb,
    }


def _parse_iso_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).strip().replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    except Exception:
        return None


def export_user_sync_bundle(db: Session, user_id: int) -> dict:
    """Export compact portable history (applied, bounced, replies, sent recipients, dismissed, preferences) without heavy blobs."""
    prof = db.query(UserProfile).filter(UserProfile.user_id == user_id).first()
    profile_sync = {}
    if prof:
        try:
            boards = json.loads(getattr(prof, "ats_boards_json", "{}") or "{}")
        except Exception:
            boards = {}
        try:
            excluded = json.loads(prof.excluded_domains_json or "[]")
        except Exception:
            excluded = []
        try:
            custom_skills = json.loads(prof.custom_skills_json or "[]")
        except Exception:
            custom_skills = []
        profile_sync = {
            "career_sites": boards.get("career_sites") or [],
            "excluded_domains": excluded,
            "custom_skills": custom_skills,
        }

    job_rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(
            UserJob.user_id == user_id,
            UserJob.status.in_(("applied", "interview", "offer", "rejected", "bounced", "skip")),
        )
        .all()
    )
    jobs_out = []
    for uj, l in job_rows:
        jobs_out.append({
            "source": l.source,
            "ext_id": l.ext_id,
            "title": l.title,
            "company": l.company,
            "location": l.location,
            "url": l.url,
            "apply_url": getattr(l, "apply_url", "") or "",
            "email": uj.email_override or l.email or "",
            "exp_label": uj.exp_label or l.exp_label or "",
            "score": uj.score,
            "status": uj.status,
            "applied_at": uj.applied_at.isoformat(timespec="seconds") if uj.applied_at else "",
            "message_id": uj.message_id or "",
            "reply_from": (uj.reply_from or "")[:160],
            "reply_subject": (uj.reply_subject or "")[:180],
            "reply_kind": uj.reply_kind or "",
            "replied_at": uj.replied_at.isoformat(timespec="seconds") if uj.replied_at else "",
            "notes": (uj.notes or "")[:240],
        })

    bounced_rows = [
        {"email": b.email, "reason": b.reason, "created_at": b.created_at.isoformat(timespec="seconds") if b.created_at else ""}
        for b in db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id).all()
    ]
    sr_rows = [
        {
            "email": s.email,
            "job_key": getattr(s, "job_key", "") or "",
            "company_key": s.company_key,
            "role_key": s.role_key,
            "company": s.company,
            "title": s.title,
            "source_tag": s.source_tag,
            "sent_at": s.sent_at.isoformat(timespec="seconds") if s.sent_at else "",
        }
        for s in db.query(SentRecipient).filter(SentRecipient.user_id == user_id).all()
    ]
    hash_rows = [h[0] for h in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()]
    dm_rows = []
    for d, l in (
        db.query(UserDismissedJob, JobListing)
        .join(JobListing, UserDismissedJob.job_id == JobListing.id)
        .filter(UserDismissedJob.user_id == user_id)
        .all()
    ):
        dm_rows.append({
            "source": l.source,
            "ext_id": l.ext_id,
            "title": l.title,
            "company": l.company,
            "url": l.url,
            "apply_url": d.apply_url_snap or getattr(l, "apply_url", "") or "",
            "email_snap": d.email_snap or l.email or "",
            "reason": d.reason,
        })

    return {
        "version": 1,
        "exported_at": utcnow().isoformat(timespec="seconds"),
        "profile_sync": profile_sync,
        "jobs": jobs_out,
        "bounced_emails": bounced_rows,
        "sent_recipients": sr_rows,
        "sent_hashes": hash_rows,
        "dismissed_jobs": dm_rows,
    }


def import_user_sync_bundle(db: Session, user_id: int, bundle: dict) -> dict:
    """Import compact sync history into current user's workspace and reconcile queued jobs to prevent duplicate applies."""
    import hashlib
    from backend.services.outreach import (
        make_job_key,
        normalize_company_key,
        normalize_role_key,
        reconcile_queue_with_sent_history,
        record_sent_recipient,
    )

    if not isinstance(bundle, dict):
        raise ValueError("Invalid sync bundle JSON.")

    status_rank = {"new": 0, "skip": 1, "bounced": 2, "applied": 3, "rejected": 4, "interview": 5, "offer": 6}
    prof = db.query(UserProfile).filter(UserProfile.user_id == user_id).first()

    # 1. Merge bounced_emails
    existing_bounced = {
        b.email.strip().lower(): b
        for b in db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id).all()
        if b.email
    }
    bounced_added = 0
    for b in bundle.get("bounced_emails") or []:
        em = str((b.get("email") if isinstance(b, dict) else b) or "").strip().lower()[:255]
        if not em or "@" not in em or em in existing_bounced:
            continue
        rsn = str(b.get("reason") or "imported bounce")[:250] if isinstance(b, dict) else "imported bounce"
        row = BouncedEmail(user_id=user_id, email=em, reason=rsn)
        db.add(row)
        existing_bounced[em] = row
        bounced_added += 1

    # 2. Merge sent_hashes
    existing_hashes = {
        h[0] for h in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()
    }
    hashes_added = 0
    for hv in bundle.get("sent_hashes") or []:
        hclean = str(hv or "").strip()[:64]
        if hclean and hclean not in existing_hashes:
            db.add(SentHash(user_id=user_id, hash_val=hclean))
            existing_hashes.add(hclean)
            hashes_added += 1

    # 3. Merge explicit sent_recipients
    seen_sr = {
        r[0] for r in db.query(SentRecipient.dedupe_key).filter(SentRecipient.user_id == user_id).all()
    }
    sr_added = 0
    for sr in bundle.get("sent_recipients") or []:
        if not isinstance(sr, dict):
            continue
        if record_sent_recipient(
            db,
            user_id,
            email_addr=str(sr.get("email") or ""),
            company=str(sr.get("company") or ""),
            title=str(sr.get("title") or ""),
            source_tag=str(sr.get("source_tag") or "local_sync"),
            sent_at=_parse_iso_dt(sr.get("sent_at")),
            company_key=str(sr.get("company_key") or ""),
            role_key=str(sr.get("role_key") or ""),
            job_key=str(sr.get("job_key") or ""),
            seen_keys=seen_sr,
        ):
            sr_added += 1

    # 4. Merge profile preferences (career_sites, excluded_domains, custom_skills)
    ps = bundle.get("profile_sync") or {}
    if prof and isinstance(ps, dict):
        if ps.get("career_sites"):
            try:
                boards = json.loads(getattr(prof, "ats_boards_json", "{}") or "{}")
            except Exception:
                boards = {}
            cur_sites = boards.get("career_sites") or []
            seen_u = {s.get("url") if isinstance(s, dict) else s for s in cur_sites}
            for s in ps["career_sites"]:
                u_val = s.get("url") if isinstance(s, dict) else s
                if u_val and u_val not in seen_u:
                    cur_sites.append(s)
                    seen_u.add(u_val)
            boards["career_sites"] = cur_sites
            prof.ats_boards_json = json.dumps(boards)
        if ps.get("excluded_domains"):
            try:
                cur_ex = set(json.loads(prof.excluded_domains_json or "[]"))
            except Exception:
                cur_ex = set()
            cur_ex.update(str(x).strip().lower() for x in ps["excluded_domains"] if str(x).strip())
            prof.excluded_domains_json = json.dumps(sorted(cur_ex))
        if ps.get("custom_skills"):
            try:
                cur_sk = set(json.loads(prof.custom_skills_json or "[]"))
            except Exception:
                cur_sk = set()
            cur_sk.update(str(x).strip().lower() for x in ps["custom_skills"] if str(x).strip())
            prof.custom_skills_json = json.dumps(sorted(cur_sk))

    # 5. Index existing listings & user jobs to upsert imported history compactly
    by_src_ext: dict[tuple[str, str], JobListing] = {}
    by_url: dict[str, JobListing] = {}
    for l in db.query(JobListing).all():
        by_src_ext[(l.source, l.ext_id)] = l
        if l.url:
            by_url[l.url.strip()] = l
        if getattr(l, "apply_url", ""):
            by_url[l.apply_url.strip()] = l

    existing_ujs = {
        uj.job_id: uj
        for uj in db.query(UserJob).filter(UserJob.user_id == user_id).all()
    }

    def _get_or_make_listing(item: dict) -> JobListing:
        src = str(item.get("source") or "local_sync").strip()[:50] or "local_sync"
        u_url = str(item.get("url") or "").strip()
        a_url = str(item.get("apply_url") or "").strip()
        raw_ext = str(item.get("ext_id") or "").strip()[:255]
        if not raw_ext:
            basis = u_url or f"{item.get('company','')}|{item.get('title','')}|{item.get('email','')}"
            raw_ext = f"sync-{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:20]}"
        found = by_src_ext.get((src, raw_ext)) or (by_url.get(u_url) if u_url else None) or (by_url.get(a_url) if a_url else None)
        if found:
            return found
        jl = JobListing(
            source=src,
            ext_id=raw_ext,
            title=str(item.get("title") or "Job Opening")[:300],
            company=str(item.get("company") or "")[:200],
            location=str(item.get("location") or "")[:250],
            url=u_url,
            apply_url=a_url,
            description="",
            posted="",
            email=str(item.get("email") or "")[:255],
            exp_label=str(item.get("exp_label") or "")[:80],
        )
        db.add(jl)
        db.flush()
        by_src_ext[(jl.source, jl.ext_id)] = jl
        if jl.url:
            by_url[jl.url] = jl
        return jl

    jobs_imported = 0
    jobs_updated = 0
    for item in bundle.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        st_in = str(item.get("status") or "applied").strip().lower()
        if st_in not in status_rank:
            continue
        jl = _get_or_make_listing(item)
        uj = existing_ujs.get(jl.id)
        em_in = str(item.get("email") or "").strip()[:255]
        app_dt = _parse_iso_dt(item.get("applied_at"))
        rep_dt = _parse_iso_dt(item.get("replied_at"))

        if uj is None:
            uj = UserJob(
                user_id=user_id,
                job_id=jl.id,
                score=float(item.get("score") or 60.0),
                exp_label=str(item.get("exp_label") or "")[:80],
                status=st_in,
                email_override=em_in if em_in and em_in != jl.email else "",
                applied_at=app_dt or (utcnow() if st_in in ("applied", "interview", "offer", "rejected") else None),
                message_id=str(item.get("message_id") or "")[:255],
                reply_from=str(item.get("reply_from") or "")[:160],
                reply_subject=str(item.get("reply_subject") or "")[:180],
                reply_kind=str(item.get("reply_kind") or "")[:20],
                replied_at=rep_dt,
                notes=str(item.get("notes") or "")[:240],
            )
            compact_user_job_row(uj)
            db.add(uj)
            existing_ujs[jl.id] = uj
            jobs_imported += 1
        else:
            if status_rank.get(st_in, 0) > status_rank.get(uj.status, 0):
                uj.status = st_in
                if app_dt and not uj.applied_at:
                    uj.applied_at = app_dt
                if em_in and not uj.email_override:
                    uj.email_override = em_in
                if item.get("message_id") and not uj.message_id:
                    uj.message_id = str(item["message_id"])[:255]
                if item.get("notes"):
                    uj.notes = str(item["notes"])[:240]
                compact_user_job_row(uj)
                jobs_updated += 1

        if st_in in ("applied", "interview", "offer", "rejected"):
            if record_sent_recipient(
                db,
                user_id,
                email_addr=em_in or jl.email,
                company=jl.company,
                title=jl.title,
                source_tag="local_sync",
                sent_at=app_dt,
                job_key=make_job_key(jl.source, jl.ext_id),
                seen_keys=seen_sr,
            ):
                sr_added += 1

    # 6. Merge compact dismissed jobs
    existing_dm = {
        d.job_id for d in db.query(UserDismissedJob).filter(UserDismissedJob.user_id == user_id).all()
    }
    dm_added = 0
    for d in bundle.get("dismissed_jobs") or []:
        if not isinstance(d, dict):
            continue
        jl = _get_or_make_listing(d)
        if jl.id not in existing_dm and jl.id not in existing_ujs:
            db.add(UserDismissedJob(
                user_id=user_id,
                job_id=jl.id,
                reason=str(d.get("reason") or "synced_skip")[:200],
                email_snap=str(d.get("email_snap") or "")[:255],
                apply_url_snap=str(d.get("apply_url") or "")[:500],
                profile_sig="sync",
            ))
            existing_dm.add(jl.id)
            dm_added += 1

    safe_commit(db)
    rec = reconcile_queue_with_sent_history(db, user_id)
    prune_compact_storage(db, user_id=user_id, force=False)
    return {
        "jobs_imported": jobs_imported,
        "jobs_updated": jobs_updated,
        "bounced_emails_added": bounced_added,
        "sent_recipients_added": sr_added,
        "sent_hashes_added": hashes_added,
        "dismissed_added": dm_added,
        "queue_marked_applied": rec["marked_applied"],
        "queue_marked_bounced": rec["marked_bounced"],
    }
