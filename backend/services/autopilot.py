import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from backend.config import IS_VERCEL
from backend.database import SessionLocal, db_write_lock, safe_commit
from backend.models import BouncedEmail, JobListing, User, UserAutopilotState, UserJob, UserProfile, UserSecrets, utcnow
from backend.security import decrypt_secret, is_user_premium
from backend.services.form_filler import auto_fill_application_form, build_applicant_kit, is_playwright_available
from backend.services.matcher import extract_experience, matches_target_regions
from backend.services.outreach import (
    _load_applied_records,
    _match_applied_record,
    analyze_and_recover_bounced_jobs,
    applied_today_count,
    apply_probe_result_to_job,
    apply_user_jobs_batch,
    check_user_replies,
    follow_ups_today_count,
    get_region_schedule_info,
    has_email_delivery_configured,
    has_inbox_monitoring_configured,
    is_closed_job_posting,
    is_non_hr_email,
    make_job_key,
    maybe_sync_user_sent_mail,
    normalize_company_key,
    normalize_role_key,
    probe_hr_email_data,
    recent_applied_keys,
    recheck_skipped_and_failed_jobs,
    record_sent_recipient,
    refresh_job_next_step_notes,
    resolve_job_destination_url,
    send_follow_ups_batch,
    verify_email_deliverability,
)
from backend.services.scraper import REGION_DEFS, ROLE_PRESETS, fetch_and_score_for_user
from backend.services.storage import prune_compact_storage


def _get_secrets_dict(secrets: UserSecrets | None) -> dict:
    if not secrets:
        return {}
    return {
        "smtp_password": decrypt_secret(secrets.smtp_password_enc),
        "gmail_oauth_json": decrypt_secret(getattr(secrets, "gmail_oauth_json_enc", "")),
        "gmail_bridge_url": decrypt_secret(getattr(secrets, "gmail_bridge_url_enc", "")),
        "brevo_api_key": decrypt_secret(getattr(secrets, "brevo_api_key_enc", "")),
        "resend_api_key": decrypt_secret(getattr(secrets, "resend_api_key_enc", "")),
        "gemini_api_key": decrypt_secret(secrets.gemini_api_key_enc),
        "anthropic_api_key": decrypt_secret(secrets.anthropic_api_key_enc),
        "adzuna_app_id": decrypt_secret(secrets.adzuna_app_id_enc),
        "adzuna_app_key": decrypt_secret(secrets.adzuna_app_key_enc),
        "jsearch_api_key": decrypt_secret(getattr(secrets, "jsearch_api_key_enc", "")),
        "jooble_api_key": decrypt_secret(getattr(secrets, "jooble_api_key_enc", "")),
    }


class UserAutopilotWorker:
    def __init__(self, user_id: int):
        self.user_id = user_id
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._cycle_running = False

    def _ensure_state(self, db) -> UserAutopilotState:
        st = db.query(UserAutopilotState).filter(UserAutopilotState.user_id == self.user_id).first()
        if not st:
            st = UserAutopilotState(user_id=self.user_id)
            db.add(st)
            db.commit()
            db.refresh(st)
        return st

    def log(self, tag: str, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] [{tag}] {msg}"
        with self._lock:
            with db_write_lock:
                db = SessionLocal()
                try:
                    st = self._ensure_state(db)
                    logs = json.loads(st.logs_json or "[]")
                    logs.append(line)
                    st.logs_json = json.dumps(logs[-80:])
                    safe_commit(db)
                except Exception:
                    pass
                finally:
                    db.close()

    def status(self) -> dict:
        with self._lock:
            is_alive = self._thread is not None and self._thread.is_alive()
            db = SessionLocal()
            try:
                st = self._ensure_state(db)
                is_running = bool(st.enabled) if IS_VERCEL else (is_alive and not self._stop_event.is_set())
                return {
                    "running": is_running,
                    "stopping": False if IS_VERCEL else (is_alive and self._stop_event.is_set()),
                    "serverless": IS_VERCEL,
                    "cycle_running": self._cycle_running,
                    "interval_min": st.interval_min,
                    "max_per_cycle": st.max_per_cycle,
                    "regions": json.loads(st.regions_json or "[]"),
                    "role": st.role,
                    "weekend_policy": getattr(st, "weekend_policy", "smart") or "smart",
                    "last_run": st.last_run,
                    "next_run": (st.next_run or "Vercel Schedule (~15m)") if is_running else "",
                    "last_recheck_at": getattr(st, "last_recheck_at", "") or "",
                    "last_stats": json.loads(st.last_stats_json or "{}"),
                    "logs": json.loads(st.logs_json or "[]")[-50:],
                }
            finally:
                db.close()

    def start(self, interval_min=None, max_per_cycle=None, regions=None, role=None, weekend_policy=None) -> dict:
        with self._lock:
            db = SessionLocal()
            try:
                st = self._ensure_state(db)
                if interval_min is not None:
                    st.interval_min = max(5, int(interval_min))
                if max_per_cycle is not None:
                    st.max_per_cycle = max(0, min(100, int(max_per_cycle)))
                if regions is not None:
                    st.regions_json = json.dumps(list(regions))
                if role is not None:
                    st.role = str(role or "").strip()
                if weekend_policy in ("smart", "pause_all", "allow_all"):
                    st.weekend_policy = weekend_policy
                st.enabled = True
                if IS_VERCEL:
                    st.next_run = "Vercel Schedule (~15m)"
                db.commit()
                cfg_snap = (
                    st.interval_min,
                    st.max_per_cycle,
                    json.loads(st.regions_json or "[]"),
                    st.role,
                    getattr(st, "weekend_policy", "smart") or "smart",
                )
            finally:
                db.close()

            if IS_VERCEL:
                mode_label = "instant (all eligible)" if cfg_snap[1] == 0 else f"max {cfg_snap[1]}/cycle"
                self.log(
                    "AUTOPILOT",
                    f"Enabled scheduled Autopilot (~15m Vercel Schedule, {mode_label}, regions={cfg_snap[2] or ['all']}, role='{cfg_snap[3] or 'all'}', policy={cfg_snap[4]}).",
                )
                return self.status()

            if self._thread is not None and self._thread.is_alive():
                was_stopping = self._stop_event.is_set()
                self._stop_event.clear()
                if was_stopping:
                    self.log("AUTOPILOT", "Resumed 24/7 loop.")
                return self.status()
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name=f"autopilot-u{self.user_id}")
            self._thread.start()
            mode_label = "instant (all eligible)" if cfg_snap[1] == 0 else f"max {cfg_snap[1]}/cycle"
            self.log(
                "AUTOPILOT",
                f"Started 24/7 loop (refresh every {cfg_snap[0]}m, {mode_label}, regions={cfg_snap[2] or ['all']}, role='{cfg_snap[3] or 'all'}', policy={cfg_snap[4]}).",
            )
            return self.status()

    def stop(self, persist_disable: bool = True) -> dict:
        with self._lock:
            was_running = self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()
            self._stop_event.set()
            db = SessionLocal()
            try:
                st = self._ensure_state(db)
                st.next_run = ""
                if persist_disable:
                    st.enabled = False
                db.commit()
            finally:
                db.close()
            if was_running:
                self.log("AUTOPILOT", "Paused by user.")
            return self.status()

    def run_once_async(self, regions=None, role=None, max_per_cycle=None, weekend_policy=None) -> dict:
        with self._lock:
            db = SessionLocal()
            try:
                st = self._ensure_state(db)
                if regions is not None:
                    st.regions_json = json.dumps(list(regions))
                if role is not None:
                    st.role = str(role or "").strip()
                if max_per_cycle is not None:
                    st.max_per_cycle = max(0, min(100, int(max_per_cycle)))
                if weekend_policy in ("smart", "pause_all", "allow_all"):
                    st.weekend_policy = weekend_policy
                st.enabled = True
                if IS_VERCEL:
                    st.next_run = "Vercel Schedule (~15m)"
                db.commit()
            finally:
                db.close()
            if self._cycle_running:
                return {"started": False, "message": "Cycle already running."}
        if IS_VERCEL:
            stats = self.run_cycle()
            return {"started": True, "completed": True, "stats": stats, "message": "Autopilot cycle completed."}
        t = threading.Thread(target=self.run_cycle, daemon=True, name=f"autopilot-once-u{self.user_id}")
        t.start()
        return {"started": True, "message": "Instant autopilot cycle started."}

    def _loop(self):
        time.sleep(1.5)
        while not self._stop_event.is_set():
            try:
                self.run_cycle()
            except Exception as e:
                self.log("ERROR", f"Cycle error: {e}")
            db = SessionLocal()
            try:
                st = self._ensure_state(db)
                mins = st.interval_min
                nxt = datetime.now() + timedelta(minutes=mins)
                st.next_run = nxt.strftime("%I:%M %p")
                db.commit()
                next_run_str = st.next_run
            finally:
                db.close()
            self.log("SLEEP", f"Sleeping {mins}m until {next_run_str} (instant reply watch active)...")
            for sec_i in range(mins * 60):
                if self._stop_event.is_set():
                    break
                time.sleep(1)
                if sec_i > 0 and sec_i % 30 == 0 and not self._cycle_running:
                    try:
                        wdb = SessionLocal()
                        try:
                            prof_w = wdb.query(UserProfile).filter(UserProfile.user_id == self.user_id).first()
                            sec_w = wdb.query(UserSecrets).filter(UserSecrets.user_id == self.user_id).first()
                            sd_w = _get_secrets_dict(sec_w)
                            if has_inbox_monitoring_configured(prof_w, sd_w):
                                rep_w = check_user_replies(
                                    wdb,
                                    self.user_id,
                                    prof_w,
                                    sd_w,
                                    incremental=True,
                                    refresh_only_replied=True,
                                )
                                if rep_w.get("new_replies") or rep_w.get("bounces"):
                                    self.log(
                                        "INSTANT-REPLY",
                                        f"Analyzed {rep_w.get('new_replies', 0)} new reply(ies), {rep_w.get('bounces', 0)} bounce(s) immediately.",
                                    )
                        finally:
                            wdb.close()
                    except Exception:
                        pass

    def _dispatch_eligible_emails(
        self,
        db,
        profile: UserProfile,
        secrets_dict: dict,
        regions: list[str],
        role: str,
        weekend_policy: str,
        max_cycle: int,
        stats: dict,
        log_empty: bool = False,
    ) -> tuple[int, int]:
        """Select eligible HR-email jobs and dispatch immediately up to cycle/daily quota. Returns (rem, max_day)."""
        max_day = int(profile.max_per_day or 25)
        rem = max(0, max_day - applied_today_count(db, self.user_id))
        if rem <= 0:
            self.log("QUOTA", f"Daily quota reached ({max_day}/{max_day}). Holding sends until tomorrow.")
            return 0, max_day

        rows = (
            db.query(UserJob, JobListing)
            .join(JobListing, UserJob.job_id == JobListing.id)
            .filter(UserJob.user_id == self.user_id, UserJob.status == "new")
            .order_by(UserJob.score.desc())
            .all()
        )
        bounced_set = {
            b[0].strip().lower()
            for b in db.query(BouncedEmail.email).filter(BouncedEmail.user_id == self.user_id).all()
            if b[0]
        }
        use_dedupe = bool(profile.dedupe_domain)
        applied_records = _load_applied_records(db, self.user_id, days=15, sent_days=180, include_synced_user_jobs=True) if use_dedupe else []

        min_ap_score = max(float(profile.min_score or 35), 35.0)
        min_ap_email_score = min(min_ap_score, 25.0)
        max_exp_yrs = int(profile.max_experience_years or 3)
        candidates = []
        for uj, listing in rows:
            em = (uj.email_override or listing.email or "").strip().lower()
            if not em or em in bounced_set or is_non_hr_email(em):
                continue
            if float(uj.score or 0) < min_ap_email_score:
                continue
            if max_exp_yrs <= 3:
                exp_yrs, _ = extract_experience({"title": listing.title, "description": listing.description})
                if exp_yrs > max_exp_yrs:
                    continue
            if use_dedupe and _match_applied_record(listing, uj.email_override or "", applied_records):
                continue
            candidates.append((uj, listing))

        if regions:
            candidates = [
                (uj, listing) for uj, listing in candidates
                if matches_target_regions(
                    listing.location,
                    description=listing.description,
                    title=listing.title,
                    regions=regions,
                    source=listing.source,
                )
            ]
        if role:
            role_kws = ROLE_PRESETS.get(role.lower(), [role.lower()])
            candidates = [
                (uj, listing) for uj, listing in candidates
                if any(rk_w in (listing.title or "").lower() for rk_w in role_kws)
            ]

        scored_candidates = []
        for uj, listing in candidates:
            tz_info = get_region_schedule_info(
                listing.location or "",
                source=listing.source,
                company=listing.company,
                description=listing.description,
                workweek_override=getattr(uj, "workweek_override", "auto"),
                weekend_policy=weekend_policy,
            )
            scored_candidates.append((uj, listing, tz_info))

        eligible = [item for item in scored_candidates if item[2].get("autopilot_eligible")]
        held_count = len(scored_candidates) - len(eligible)
        stats["held"] = held_count

        ordered = sorted(
            eligible,
            key=lambda item: (item[2].get("weight", 0), float(item[0].score or 0)),
            reverse=True,
        )
        picked_ids = []
        cycle_records = []
        email_cap = rem if max_cycle == 0 else min(max_cycle, rem)
        for uj, listing, tz_info in ordered:
            if len(picked_ids) >= email_cap or self._stop_event.is_set():
                break
            em_low = (uj.email_override or listing.email or "").strip().lower()
            if bool(profile.dedupe_domain) and _match_applied_record(listing, uj.email_override or "", cycle_records):
                continue
            cycle_records.append({
                "source": (listing.source or "").strip().lower(),
                "ext_id": (listing.ext_id or "").strip(),
                "job_key": make_job_key(listing.source, listing.ext_id),
                "urls": {u for u in ((getattr(listing, "apply_url", "") or "").strip(), (listing.url or "").strip()) if u},
                "email": em_low,
                "company_key": normalize_company_key(listing.company),
                "role_key": normalize_role_key(listing.title),
                "sent_at": utcnow(),
                "source_tag": "direct_send",
                "within_15d": True,
            })
            self.log("TARGET", f"[{uj.id}] {listing.title} @ {listing.company} ({tz_info['label']} · {tz_info['badge']})")
            picked_ids.append(uj.id)

        if picked_ids:
            res = apply_user_jobs_batch(
                db, self.user_id, profile, secrets_dict, picked_ids,
                ignore_limit=False, delay_range=(2, 5),
                dedupe_domain=bool(profile.dedupe_domain),
                verify_mx=bool(profile.verify_mx),
            )
            stats["sent"] += len(res["sent"])
            stats["skipped"] += len(res["skipped"])
            for item in res["sent"]:
                self.log("DISPATCH", f"Sent -> {item['company']} ({item['email']}) for {item['title']}")
            for sk in res["skipped"]:
                self.log("MX-GUARD", f"Skipped [{sk['id']}]: {sk['reason']}")
            for er in res["errors"]:
                self.log("ERROR", f"Stopped [{er['id']}]: {er['error']}")
            if res["sent"]:
                autopilot_manager.schedule_post_send_reply_check(self.user_id)
        elif log_empty:
            if held_count > 0:
                self.log(
                    "HOLD",
                    f"Holding {held_count} queued job(s) — outside HR hours / 5-day weekend (policy={weekend_policy}). Waiting for next HR window.",
                )
            else:
                self.log("QUEUE", "No eligible uncontacted email jobs matching current filters.")

        rem_now = max(0, max_day - applied_today_count(db, self.user_id))
        return rem_now, max_day

    def run_cycle(self) -> dict:
        with self._lock:
            if self._cycle_running:
                return {"skipped": "already_running"}
            self._cycle_running = True

        stats = {"sent": 0, "bounces": 0, "fetched": 0, "skipped": 0, "held": 0, "rechecked": 0, "recheck_recovered": 0, "recheck_discarded": 0}
        db = SessionLocal()
        try:
            st = self._ensure_state(db)
            st.last_run = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            regions = json.loads(st.regions_json or "[]")
            role = st.role or ""
            max_cycle = 0 if st.max_per_cycle == 0 else int(st.max_per_cycle or 0)
            weekend_policy = getattr(st, "weekend_policy", "smart") or "smart"
            db.commit()

            user_row = db.query(User).filter(User.id == self.user_id).first()
            if not user_row or not getattr(user_row, "is_active", True) or not is_user_premium(user_row):
                self.log("PREMIUM", "Autopilot paused — active Premium membership required.")
                self._stop_event.set()
                return stats
            profile = db.query(UserProfile).filter(UserProfile.user_id == self.user_id).first()
            secrets = db.query(UserSecrets).filter(UserSecrets.user_id == self.user_id).first()
            if not profile:
                self.log("ERROR", "User profile missing.")
                return stats
            secrets_dict = _get_secrets_dict(secrets)
            has_imap = has_inbox_monitoring_configured(profile, secrets_dict)
            has_send = has_email_delivery_configured(profile, secrets_dict)

            # Step 1: Replies & failure/bounce detection (auto-moves failed emails to Manual Apply when needed)
            if has_imap:
                try:
                    rep = check_user_replies(db, self.user_id, profile, secrets_dict)
                    stats["bounces"] = rep.get("bounces", 0)
                    rec_rep = rep.get("recovered") or {}
                    rec_note = ""
                    if rec_rep.get("converted_web_apply") or rec_rep.get("found_alt_email") or rec_rep.get("fixed_typo"):
                        rec_note = (
                            f" -> auto-routed {rec_rep.get('converted_web_apply', 0)} to Manual Apply, "
                            f"{rec_rep.get('found_alt_email', 0) + rec_rep.get('fixed_typo', 0)} alt email(s)."
                        )
                    self.log("BOUNCE-GUARD", f"Checked {rep['checked']} inbox msgs -> {rep['new_replies']} replies, {stats['bounces']} failure/bounce(s).{rec_note}")
                except Exception as e:
                    self.log("BOUNCE-GUARD", f"Inbox reply check skipped: {e}")
            else:
                self.log("AUTH", "Connect Gmail (1-click) or add an App Password in Settings to enable inbox reply checks.")

            # Step 1b: Recover any remaining un-analyzed bounced jobs
            try:
                rec = analyze_and_recover_bounced_jobs(db, self.user_id, profile, limit=25, force=False)
                if rec["fixed_typo"] or rec["found_alt_email"] or rec["converted_web_apply"]:
                    self.log(
                        "BOUNCE-RECOVER",
                        f"Recovered {rec['fixed_typo']} typo(s), {rec['found_alt_email']} alt email(s), {rec['converted_web_apply']} moved to Manual Apply.",
                    )
            except Exception:
                pass

            # Step 1c: Within-24h daily recheck of skipped/failed jobs — recover apply-able or discard dead ones
            try:
                rec_daily = recheck_skipped_and_failed_jobs(
                    db, self.user_id, profile, secrets_dict=secrets_dict, regions=regions, role=role, force=False, allow_probe=True
                )
                if rec_daily.get("due"):
                    stats["rechecked"] = rec_daily.get("checked", 0)
                    stats["recheck_recovered"] = rec_daily.get("recovered", 0)
                    stats["recheck_discarded"] = rec_daily.get("discarded", 0)
                    self.log(
                        "RECHECK-24H",
                        f"Rechecked {rec_daily['checked']} skipped/failed job(s) -> {rec_daily['recovered']} recovered to apply, {rec_daily['discarded']} unapply-able removed.",
                    )
            except Exception as e:
                self.log("RECHECK-24H", f"Recheck note: {e}")

            # Step 1d: Incremental Sent Mail cross-check (marks older openings Applied without blocking new Job IDs)
            try:
                sm_res = maybe_sync_user_sent_mail(db, self.user_id, profile, secrets_dict, min_interval_sec=60)
                if sm_res and (sm_res.get("queue_marked_applied") or sm_res.get("queue_restored")):
                    self.log(
                        "SENT-SYNC",
                        f"Checked {sm_res.get('scanned_sent', 0)} sent mail(s) -> {sm_res.get('queue_marked_applied', 0)} marked Applied, {sm_res.get('queue_restored', 0)} new Job ID(s) restored.",
                    )
            except Exception:
                pass

            # Step 2: Scout live sources
            try:
                f_res = fetch_and_score_for_user(db, self.user_id, profile, secrets_dict, regions=regions, role=role)
                stats["fetched"] = f_res.get("added", 0)
                self.log("SCOUT", f"Scanned sources -> {stats['fetched']} new matching job(s) added.")
            except Exception as e:
                self.log("SCOUT", f"Fetch note: {e}")

            if self._stop_event.is_set() or not has_send:
                st.last_stats_json = json.dumps(stats)
                safe_commit(db)
                return stats

            # Step 2a: Auto-clean closed / out-of-region / over-experience / blocked-email stale items from 'new' queue
            excluded_domains = json.loads(profile.excluded_domains_json or "[]")
            max_exp_yrs = int(profile.max_experience_years or 3)
            all_new_rows = (
                db.query(UserJob, JobListing)
                .join(JobListing, UserJob.job_id == JobListing.id)
                .filter(UserJob.user_id == self.user_id, UserJob.status == "new")
                .order_by(UserJob.score.desc())
                .all()
            )
            cleaned_skips = 0
            for uj, listing in all_new_rows:
                existing_em = (uj.email_override or listing.email or "").strip().lower()
                if existing_em:
                    ok_em, _ = verify_email_deliverability(
                        db, self.user_id, existing_em, excluded_domains=excluded_domains, check_mx=False, allow_freemail=True
                    )
                    if not ok_em:
                        if uj.email_override and uj.email_override.strip().lower() == existing_em:
                            uj.email_override = ""
                        if listing.email and listing.email.strip().lower() == existing_em:
                            listing.email = ""
                if is_closed_job_posting(listing.title or "", listing.description or ""):
                    uj.status = "skip"
                    uj.notes = ((uj.notes or "") + " [Auto-Skipped: closed posting]").strip()
                    cleaned_skips += 1
                    continue
                if regions and not matches_target_regions(
                    listing.location,
                    description=listing.description,
                    title=listing.title,
                    regions=regions,
                    source=listing.source,
                ):
                    uj.status = "skip"
                    uj.notes = ((uj.notes or "") + " [Auto-Skipped: outside target regions]").strip()
                    cleaned_skips += 1
                    continue
                if max_exp_yrs <= 3:
                    exp_yrs, _ = extract_experience({"title": listing.title, "description": listing.description})
                    if exp_yrs > max_exp_yrs:
                        uj.status = "skip"
                        uj.notes = ((uj.notes or "") + f" [Auto-Skipped: experience > {max_exp_yrs} yrs]").strip()
                        cleaned_skips += 1
            if cleaned_skips:
                safe_commit(db)
                self.log("CLEANUP", f"Filtered {cleaned_skips} non-matching/closed job(s) out of active pending queue.")

            # Step 3a: Send ALL already-ready HR emails IMMEDIATELY before crawling pending websites
            rem, max_day = self._dispatch_eligible_emails(
                db, profile, secrets_dict, regions, role, weekend_policy, max_cycle, stats, log_empty=False
            )
            if rem <= 0 or self._stop_event.is_set():
                st.last_stats_json = json.dumps(stats)
                safe_commit(db)
                return stats

            # Step 3b: Fast concurrent HR email discovery across ALL pending needs_probe jobs
            _MANUAL_PORTAL_SOURCES = ("linkedin", "workday", "indeed", "naukri", "glassdoor", "wellfound")
            probe_candidates = [
                (uj, listing)
                for uj, listing in (
                    db.query(UserJob, JobListing)
                    .join(JobListing, UserJob.job_id == JobListing.id)
                    .filter(UserJob.user_id == self.user_id, UserJob.status == "new")
                    .order_by(UserJob.score.desc())
                    .limit(200)
                    .all()
                )
                if not (uj.email_override or listing.email or "").strip()
                and ((listing.url or "").strip() or (listing.description or "").strip())
                and "[Email-Probe:" not in (uj.notes or "")
                and "[Web-Apply-Fallback:" not in (uj.notes or "")
                and "[Auto-Fill Ready:" not in (uj.notes or "")
                and listing.source not in _MANUAL_PORTAL_SOURCES
            ]
            probe_limit = 100 if max_cycle == 0 else 25
            to_probe = probe_candidates[:probe_limit]
            discovered_cnt = 0
            if to_probe and not self._stop_event.is_set():
                probe_inputs = [
                    (
                        uj.id,
                        (getattr(listing, "apply_url", "") or listing.url or "").strip(),
                        (listing.url or "").strip(),
                        listing.description or "",
                        listing.company or "",
                    )
                    for uj, listing in to_probe
                ]
                results_map: dict[int, dict] = {}
                with ThreadPoolExecutor(max_workers=6) as pool:
                    futures = [
                        (uid_j, pool.submit(probe_hr_email_data, purl, lurl, desc, comp, False))
                        for uid_j, purl, lurl, desc, comp in probe_inputs
                    ]
                    for uid_j, fut in futures:
                        if self._stop_event.is_set():
                            break
                        try:
                            results_map[uid_j] = fut.result(timeout=20)
                        except Exception:
                            pass
                for uj, listing in to_probe:
                    if self._stop_event.is_set():
                        break
                    pdata = results_map.get(uj.id)
                    if not pdata:
                        continue
                    found_email = apply_probe_result_to_job(
                        db,
                        self.user_id,
                        uj,
                        listing,
                        pdata,
                        excluded_domains=excluded_domains,
                        check_mx=bool(profile.verify_mx),
                        mark_attempted=True,
                    )
                    if found_email:
                        discovered_cnt += 1
                        self.log("EMAIL-FINDER", f"Discovered {found_email} for {listing.company} ({listing.title})")

            # Step 3c: Dispatch newly discovered HR emails IMMEDIATELY in this exact same cycle
            if discovered_cnt > 0 and not self._stop_event.is_set():
                rem, max_day = self._dispatch_eligible_emails(
                    db, profile, secrets_dict, regions, role, weekend_policy, max_cycle, stats, log_empty=True
                )
            elif stats["sent"] == 0:
                self.log("QUEUE", "No eligible uncontacted email jobs matching current filters.")

            # Step 3b: Send polite 5-day follow-ups for unanswered direct-HR applications (respects total & daily follow-up cap)
            rem_for_followup = max(0, max_day - applied_today_count(db, self.user_id) - follow_ups_today_count(db, self.user_id))
            if rem_for_followup > 0 and not self._stop_event.is_set():
                try:
                    fu_cap = min(5 if max_cycle == 0 else 2, rem_for_followup)
                    fu_res = send_follow_ups_batch(
                        db,
                        self.user_id,
                        profile,
                        secrets_dict,
                        limit=fu_cap,
                        max_per_day_override=max_day,
                    )
                    for fu in fu_res["sent"]:
                        stats["sent"] += 1
                        self.log("FOLLOW-UP", f"Sent 5d+ follow-up -> {fu['company']} ({fu['email']}) for {fu['title']}")
                except Exception:
                    pass

            # Step 4: Auto-fill & submit eligible URL-only ATS forms locally via Playwright (if installed)
            min_ap_score = max(float(profile.min_score or 35), 35.0)
            rem_after_email = max(0, max_day - applied_today_count(db, self.user_id))
            if rem_after_email > 0 and is_playwright_available() and not self._stop_event.is_set():
                rows_web = (
                    db.query(UserJob, JobListing)
                    .join(JobListing, UserJob.job_id == JobListing.id)
                    .filter(UserJob.user_id == self.user_id, UserJob.status == "new")
                    .order_by(UserJob.score.desc())
                    .all()
                )
                use_dedupe_web = bool(profile.dedupe_domain)
                applied_web_records = _load_applied_records(db, self.user_id, days=15, sent_days=180, include_synced_user_jobs=True) if use_dedupe_web else []
                _UNSUPPORTED_HOSTS = (
                    "myworkdayjobs.com", "linkedin.com", "indeed.com", "naukri.com",
                    "technopark.in", "infopark.in", "ulcyberpark.com", "cyberparkkerala.org",
                    "adzuna.", "jooble.", "glassdoor.com", "wellfound.com",
                    "tally.so", "typeform.com", "airtable.com", "forms.gle",
                    "docs.google.com", "jotform.com", "calendly.com", "notion.site",
                )
                _AGG_HOSTS = (
                    "remotive.com", "remoteok.com", "arbeitnow.", "jobicy.com",
                    "weworkremotely.com", "himalayas.app", "workingnomads.com",
                    "ycombinator.com", "news.ycombinator.com",
                )
                web_candidates = []
                resolved_budget = 0
                for uj, listing in rows_web:
                    if (uj.email_override or listing.email or "").strip():
                        continue
                    notes_str = uj.notes or ""
                    if "[Web-Auto-Apply:" in notes_str or "[Auto-Fill Ready:" in notes_str:
                        continue
                    if not (listing.url or "").strip():
                        continue
                    if float(uj.score or 0) < min_ap_score:
                        continue
                    if max_exp_yrs <= 3:
                        exp_yrs, _ = extract_experience({"title": listing.title, "description": listing.description})
                        if exp_yrs > max_exp_yrs:
                            continue
                    if regions and not matches_target_regions(
                        listing.location,
                        description=listing.description,
                        title=listing.title,
                        regions=regions,
                        source=listing.source,
                    ):
                        continue
                    if role:
                        role_kws = ROLE_PRESETS.get(role.lower(), [role.lower()])
                        if not any(rk_w in (listing.title or "").lower() for rk_w in role_kws):
                            continue
                    if use_dedupe_web and _match_applied_record(listing, uj.email_override or "", applied_web_records):
                        continue
                    target_url = (getattr(listing, "apply_url", "") or listing.url or "").strip()
                    t_low = target_url.lower()
                    if listing.source == "linkedin" or any(h in t_low for h in _UNSUPPORTED_HOSTS):
                        continue
                    if any(h in t_low for h in _AGG_HOSTS):
                        resolve_cap = 20 if max_cycle == 0 else 8
                        if resolved_budget >= resolve_cap:
                            continue
                        resolved_budget += 1
                        res_dest = resolve_job_destination_url(listing.url, listing.description or "")
                        if res_dest.get("apply_url"):
                            listing.apply_url = res_dest["apply_url"]
                            safe_commit(db)
                            target_url = res_dest["apply_url"]
                            t_low = target_url.lower()
                        if any(h in t_low for h in _UNSUPPORTED_HOSTS):
                            continue
                    web_candidates.append((uj, listing))

                def _ats_rank(url_str: str, src_str: str) -> int:
                    ul = (url_str or "").lower()
                    if "greenhouse.io" in ul or src_str == "greenhouse":
                        return 4
                    if "lever.co" in ul or src_str == "lever":
                        return 4
                    if "smartrecruiters.com" in ul or src_str == "smartrecruiters":
                        return 3
                    if "ashbyhq.com" in ul or src_str == "ashby":
                        return 2
                    return 1

                web_candidates.sort(
                    key=lambda item: (
                        _ats_rank(getattr(item[1], "apply_url", "") or item[1].url, item[1].source),
                        float(item[0].score or 0),
                    ),
                    reverse=True,
                )
                web_budget = min(20, rem_after_email) if max_cycle == 0 else min(max(max_cycle, 6), 8, rem_after_email)
                for uj, listing in web_candidates[:web_budget]:
                    if self._stop_event.is_set():
                        break
                    kit = build_applicant_kit(user_row, profile, uj, listing)
                    wres = auto_fill_application_form(
                        kit,
                        resume_path=profile.resume_path or "",
                        resume_blob=profile.resume_blob,
                        resume_filename=profile.resume_filename or "",
                        headless=True,
                        auto_submit=True,
                    )
                    final_url = (wres.get("final_url") or "").strip()
                    if (
                        final_url
                        and final_url != (listing.url or "").strip()
                        and not any(h in final_url.lower() for h in _AGG_HOSTS)
                        and not getattr(listing, "apply_url", "")
                    ):
                        listing.apply_url = final_url
                    if wres.get("submitted"):
                        uj.status = "applied"
                        uj.applied_at = utcnow()
                        uj.notes = ((uj.notes or "") + f" [Web-Auto-Apply: submitted ({len(wres.get('filled', []))} fields)]").strip()
                        web_jk = make_job_key(listing.source, listing.ext_id)
                        record_sent_recipient(
                            db,
                            self.user_id,
                            email_addr="",
                            company=listing.company,
                            title=listing.title,
                            source_tag="web_auto",
                            sent_at=uj.applied_at,
                            job_key=web_jk,
                        )
                        safe_commit(db)
                        stats["sent"] += 1
                        applied_web_records.append({
                            "source": (listing.source or "").strip().lower(),
                            "ext_id": (listing.ext_id or "").strip(),
                            "job_key": web_jk,
                            "urls": {u for u in ((getattr(listing, "apply_url", "") or "").strip(), (listing.url or "").strip()) if u},
                            "email": "",
                            "company_key": normalize_company_key(listing.company),
                            "role_key": normalize_role_key(listing.title),
                            "sent_at": uj.applied_at,
                            "source_tag": "web_auto",
                            "within_15d": True,
                        })
                        self.log("WEB-APPLY", f"Auto-submitted -> {listing.company} ({listing.title})")
                    elif wres.get("gate_detected") or wres.get("missing_required"):
                        uj.notes = ((uj.notes or "") + f" [{wres.get('message', 'Auto-Fill Ready')[:140]}]").strip()
                        safe_commit(db)
                        self.log("AUTO-FILL-QUEUE", f"Queued 1-Click Auto-Fill for {listing.company}: {wres.get('message', '')[:110]}")
                    else:
                        msg_txt = wres.get("message", "manual needed")[:120]
                        uj.notes = ((uj.notes or "") + f" [Web-Auto-Apply: {msg_txt}]").strip()
                        if "aggregator listing did not expose" in msg_txt.lower():
                            uj.status = "skip"
                            uj.notes = (uj.notes + " [Auto-Archived: dead aggregator]").strip()
                            self.log("ARCHIVE", f"Auto-archived unreachable aggregator -> {listing.company} ({listing.title})")
                        else:
                            self.log("WEB-APPLY", f"Skipped {listing.company}: {wres.get('message', 'manual review needed')}")
                        safe_commit(db)

            # Step 4b: Route failed/manual external ATS jobs to Manual Apply Queue; only archive genuine dead aggregator stubs
            archived_cnt = 0
            moved_manual_cnt = 0
            rows_cleanup = (
                db.query(UserJob, JobListing)
                .join(JobListing, UserJob.job_id == JobListing.id)
                .filter(UserJob.user_id == self.user_id, UserJob.status == "new")
                .all()
            )
            _AGG_DOMS_STEP4B = (
                "remotive.com", "remoteok.com", "arbeitnow.", "jobicy.com",
                "weworkremotely.com", "himalayas.app", "workingnomads.com",
                "ycombinator.com", "news.ycombinator.com",
            )
            for uj, listing in rows_cleanup:
                if uj.status != "new" or (uj.email_override or listing.email or "").strip():
                    continue
                nl = (uj.notes or "").lower()
                apply_u = (getattr(listing, "apply_url", "") or "").strip()
                orig_u = (listing.url or "").strip()
                has_external_form = bool(apply_u) or (
                    bool(orig_u) and not any(h in orig_u.lower() for h in _AGG_DOMS_STEP4B)
                )
                if "aggregator listing did not expose" in nl and not apply_u:
                    uj.status = "skip"
                    if "[auto-archived:" not in nl:
                        uj.notes = ((uj.notes or "") + " [Auto-Archived: unreachable]").strip()
                    archived_cnt += 1
                elif "[email-probe:" in nl and "[web-auto-apply:" in nl and "auto-fill ready" not in nl and "captcha" not in nl:
                    if has_external_form or "[email-probe: ats-portal]" in nl or "[web-apply-fallback:" in nl:
                        uj.notes = ((uj.notes or "") + " [Auto-Fill Ready: External ATS/career site — Apply manually via link]").strip()
                        moved_manual_cnt += 1
                    else:
                        uj.status = "skip"
                        if "[auto-archived:" not in nl:
                            uj.notes = ((uj.notes or "") + " [Auto-Archived: unreachable]").strip()
                        archived_cnt += 1
            if archived_cnt or moved_manual_cnt:
                safe_commit(db)
                if moved_manual_cnt:
                    self.log("MANUAL-QUEUE", f"Moved {moved_manual_cnt} external portal job(s) to Manual Apply Portal.")
                if archived_cnt:
                    self.log("ARCHIVE", f"Auto-archived {archived_cnt} unreachable URL stub(s) out of active queue.")

            # Step 4c: Keep clear [Next Action: ...] guidance notes updated on every job
            try:
                notes_updated = refresh_job_next_step_notes(db, self.user_id, weekend_policy=weekend_policy, only_replied=False)
                if notes_updated:
                    self.log("ANALYZER", f"Updated Next-Action notes on {notes_updated} job(s).")
            except Exception:
                pass

            try:
                prune_compact_storage(db, user_id=self.user_id, force=False)
            except Exception:
                pass

            st.last_stats_json = json.dumps(stats)
            safe_commit(db)
            return stats
        finally:
            db.close()
            with self._lock:
                self._cycle_running = False


class AutopilotManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._workers: dict[int, UserAutopilotWorker] = {}
        self._watch_last: dict[int, float] = {}
        self._watch_locks: dict[int, threading.Lock] = {}
        self._post_send_gen: dict[int, int] = {}

    def get_worker(self, user_id: int) -> UserAutopilotWorker:
        with self._lock:
            if user_id not in self._workers:
                self._workers[user_id] = UserAutopilotWorker(user_id)
            return self._workers[user_id]

    def _get_watch_lock(self, user_id: int) -> threading.Lock:
        with self._lock:
            if user_id not in self._watch_locks:
                self._watch_locks[user_id] = threading.Lock()
            return self._watch_locks[user_id]

    def _run_incremental_reply_check(self, db, user_id: int) -> dict:
        prof = db.query(UserProfile).filter(UserProfile.user_id == user_id).first()
        sec = db.query(UserSecrets).filter(UserSecrets.user_id == user_id).first()
        sd = _get_secrets_dict(sec)
        if not has_inbox_monitoring_configured(prof, sd):
            return {"ok": True, "skipped": True, "checked": 0, "matched": 0, "new_replies": 0, "bounces": 0}
        res = check_user_replies(db, user_id, prof, sd, incremental=True, refresh_only_replied=True)
        self._watch_last[user_id] = time.time()
        return {"ok": True, "skipped": False, **res}

    def schedule_post_send_reply_check(self, user_id: int, delays: tuple[int, ...] = (12, 45)) -> None:
        """Schedule fast debounced incremental IMAP reply checks right after sending emails."""
        if IS_VERCEL:
            return
        with self._lock:
            gen = self._post_send_gen.get(user_id, 0) + 1
            self._post_send_gen[user_id] = gen

        def _runner():
            prev_delay = 0
            for d in delays:
                time.sleep(max(1, d - prev_delay))
                prev_delay = d
                with self._lock:
                    if self._post_send_gen.get(user_id) != gen:
                        return
                wlock = self._get_watch_lock(user_id)
                if not wlock.acquire(blocking=False):
                    continue
                db = SessionLocal()
                try:
                    rep = self._run_incremental_reply_check(db, user_id)
                    if rep.get("new_replies") or rep.get("bounces"):
                        self.get_worker(user_id).log(
                            "INSTANT-REPLY",
                            f"Post-send watch: {rep.get('new_replies', 0)} reply(ies), {rep.get('bounces', 0)} bounce(s) analyzed.",
                        )
                except Exception:
                    pass
                finally:
                    db.close()
                    wlock.release()

        threading.Thread(target=_runner, daemon=True, name=f"reply-watch-u{user_id}").start()

    def watch_replies_if_due(self, db, user_id: int, min_interval_sec: int = 20) -> dict:
        """Throttled fast UI reply watch using IMAP UID delta (skipped if checked recently or no IMAP)."""
        now_ts = time.time()
        last_ts = self._watch_last.get(user_id, 0.0)
        if (now_ts - last_ts) < min_interval_sec:
            return {"ok": True, "throttled": True, "checked": 0, "matched": 0, "new_replies": 0, "bounces": 0}
        wlock = self._get_watch_lock(user_id)
        if not wlock.acquire(blocking=False):
            return {"ok": True, "throttled": True, "checked": 0, "matched": 0, "new_replies": 0, "bounces": 0}
        try:
            self._watch_last[user_id] = time.time()
            return self._run_incremental_reply_check(db, user_id)
        finally:
            wlock.release()

    def stop_all(self, persist_disable: bool = False):
        with self._lock:
            for w in self._workers.values():
                w.stop(persist_disable=persist_disable)

    def resume_enabled_workers(self):
        """Auto-resume Autopilot workers that were enabled before server restart."""
        if IS_VERCEL:
            return
        db = SessionLocal()
        try:
            enabled_rows = db.query(UserAutopilotState).filter(UserAutopilotState.enabled == True).all()  # noqa: E712
            user_ids = [r.user_id for r in enabled_rows]
        finally:
            db.close()
        for uid in user_ids:
            db = SessionLocal()
            try:
                user_row = db.query(User).filter(User.id == uid).first()
                if not user_row or not getattr(user_row, "is_active", True) or not is_user_premium(user_row):
                    continue
            finally:
                db.close()
            self.get_worker(uid).start()

    def run_due_scheduled_cycles(self) -> dict:
        """Run one Autopilot cycle for each enabled active Premium user whose interval has elapsed (for Vercel Schedules)."""
        db = SessionLocal()
        candidates: list[tuple[int, int, str]] = []
        try:
            enabled_rows = db.query(UserAutopilotState).filter(UserAutopilotState.enabled == True).all()  # noqa: E712
            for row in enabled_rows:
                candidates.append((row.user_id, int(row.interval_min or 15), (row.last_run or "").strip()))
        finally:
            db.close()

        ran = 0
        skipped = 0
        details: list[dict] = []
        now_local = datetime.now()
        for uid, interval_min, last_run in candidates:
            if last_run:
                try:
                    last_dt = datetime.strptime(last_run, "%Y-%m-%d %H:%M:%S")
                    if (now_local - last_dt).total_seconds() < max(0, (interval_min - 2) * 60):
                        skipped += 1
                        continue
                except Exception:
                    pass
            udb = SessionLocal()
            try:
                user_row = udb.query(User).filter(User.id == uid).first()
                if not user_row or not getattr(user_row, "is_active", True) or not is_user_premium(user_row):
                    skipped += 1
                    continue
            finally:
                udb.close()
            stats = self.get_worker(uid).run_cycle()
            ran += 1
            details.append({"user_id": uid, "stats": stats})
        return {"ok": True, "ran": ran, "skipped": skipped, "details": details}


autopilot_manager = AutopilotManager()
