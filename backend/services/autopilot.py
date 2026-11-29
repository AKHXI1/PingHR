import json
import threading
import time
from datetime import datetime, timedelta

from backend.database import SessionLocal, db_write_lock, safe_commit
from backend.models import BouncedEmail, JobListing, User, UserAutopilotState, UserJob, UserProfile, UserSecrets, utcnow
from backend.security import decrypt_secret, is_user_premium
from backend.services.form_filler import auto_fill_application_form, build_applicant_kit, is_playwright_available
from backend.services.outreach import (
    analyze_and_recover_bounced_jobs,
    applied_today_count,
    apply_user_jobs_batch,
    check_user_replies,
    discover_and_assign_hr_email,
    extract_domain,
    get_region_schedule_info,
    normalize_company_key,
    normalize_role_key,
    recent_applied_keys,
)
from backend.services.scraper import REGION_DEFS, ROLE_PRESETS, fetch_and_score_for_user


def _get_secrets_dict(secrets: UserSecrets | None) -> dict:
    if not secrets:
        return {}
    return {
        "smtp_password": decrypt_secret(secrets.smtp_password_enc),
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
            is_running = is_alive and not self._stop_event.is_set()
            db = SessionLocal()
            try:
                st = self._ensure_state(db)
                return {
                    "running": is_running,
                    "stopping": is_alive and self._stop_event.is_set(),
                    "cycle_running": self._cycle_running,
                    "interval_min": st.interval_min,
                    "max_per_cycle": st.max_per_cycle,
                    "regions": json.loads(st.regions_json or "[]"),
                    "role": st.role,
                    "weekend_policy": getattr(st, "weekend_policy", "smart") or "smart",
                    "last_run": st.last_run,
                    "next_run": st.next_run if is_running else "",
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
                    st.max_per_cycle = max(1, min(20, int(max_per_cycle)))
                if regions is not None:
                    st.regions_json = json.dumps(list(regions))
                if role is not None:
                    st.role = str(role or "").strip()
                if weekend_policy in ("smart", "pause_all", "allow_all"):
                    st.weekend_policy = weekend_policy
                st.enabled = True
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

            if self._thread is not None and self._thread.is_alive():
                was_stopping = self._stop_event.is_set()
                self._stop_event.clear()
                if was_stopping:
                    self.log("AUTOPILOT", "Resumed 24/7 loop.")
                return self.status()
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name=f"autopilot-u{self.user_id}")
            self._thread.start()
            self.log(
                "AUTOPILOT",
                f"Started 24/7 loop (every {cfg_snap[0]}m, max {cfg_snap[1]}/cycle, regions={cfg_snap[2] or ['all']}, role='{cfg_snap[3] or 'all'}', policy={cfg_snap[4]}).",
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
                    st.max_per_cycle = max(1, min(20, int(max_per_cycle)))
                if weekend_policy in ("smart", "pause_all", "allow_all"):
                    st.weekend_policy = weekend_policy
                st.enabled = True
                db.commit()
            finally:
                db.close()
            if self._cycle_running:
                return {"started": False, "message": "Cycle already running."}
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
            self.log("SLEEP", f"Sleeping {mins}m until {next_run_str}...")
            for _ in range(mins * 60):
                if self._stop_event.is_set():
                    break
                time.sleep(1)

    def run_cycle(self) -> dict:
        with self._lock:
            if self._cycle_running:
                return {"skipped": "already_running"}
            self._cycle_running = True

        stats = {"sent": 0, "bounces": 0, "fetched": 0, "skipped": 0, "held": 0}
        db = SessionLocal()
        try:
            st = self._ensure_state(db)
            st.last_run = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            regions = json.loads(st.regions_json or "[]")
            role = st.role or ""
            max_cycle = int(st.max_per_cycle or 3)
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
            has_imap = bool((profile.smtp_user or profile.contact_email) and secrets_dict.get("smtp_password"))
            has_send = bool(
                secrets_dict.get("gmail_bridge_url")
                or (
                    (profile.smtp_user or profile.contact_email)
                    and (secrets_dict.get("smtp_password") or secrets_dict.get("brevo_api_key") or secrets_dict.get("resend_api_key"))
                )
            )

            # Step 1: Replies & bounces
            if has_imap:
                try:
                    rep = check_user_replies(db, self.user_id, profile, secrets_dict)
                    stats["bounces"] = rep.get("bounces", 0)
                    self.log("BOUNCE-GUARD", f"Checked {rep['checked']} inbox msgs -> {rep['new_replies']} replies, {stats['bounces']} bounce(s).")
                except Exception as e:
                    self.log("BOUNCE-GUARD", f"IMAP check skipped: {e}")
            else:
                self.log("AUTH", "IMAP App Password not set — skipping inbox reply check.")

            # Step 2: Scout jobs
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

            # Step 2b: Auto-discover HR emails for up to 5 URL-only queued jobs
            excluded_domains = json.loads(profile.excluded_domains_json or "[]")
            probe_candidates = [
                (uj, listing)
                for uj, listing in (
                    db.query(UserJob, JobListing)
                    .join(JobListing, UserJob.job_id == JobListing.id)
                    .filter(UserJob.user_id == self.user_id, UserJob.status == "new")
                    .order_by(UserJob.score.desc())
                    .limit(40)
                    .all()
                )
                if not (uj.email_override or listing.email or "").strip()
                and (listing.url or "").strip()
                and "[Email-Probe:" not in (uj.notes or "")
            ]
            probed = 0
            for uj, listing in probe_candidates:
                if probed >= 5 or self._stop_event.is_set():
                    break
                probed += 1
                try:
                    found_email = discover_and_assign_hr_email(
                        db,
                        self.user_id,
                        uj,
                        listing,
                        excluded_domains=excluded_domains,
                        check_mx=bool(profile.verify_mx),
                        mark_attempted=True,
                    )
                    if found_email:
                        self.log("EMAIL-FINDER", f"Discovered {found_email} for {listing.company} ({listing.title})")
                except Exception:
                    continue

            # Step 2c: Analyze & recover bounced jobs (typos, alternate emails, or Web-Apply fallback)
            try:
                rec = analyze_and_recover_bounced_jobs(db, self.user_id, profile, limit=5, force=False)
                if rec["fixed_typo"] or rec["found_alt_email"] or rec["converted_web_apply"]:
                    self.log(
                        "BOUNCE-RECOVER",
                        f"Recovered {rec['fixed_typo']} typo(s), {rec['found_alt_email']} alt email(s), {rec['converted_web_apply']} web-apply fallback(s).",
                    )
            except Exception:
                pass

            # Step 3: Select candidates prioritized by HR timezone
            if self._stop_event.is_set():
                st.last_stats_json = json.dumps(stats)
                safe_commit(db)
                return stats
            max_day = int(profile.max_per_day or 25)
            rem = max(0, max_day - applied_today_count(db, self.user_id))
            if rem <= 0:
                self.log("QUOTA", f"Daily quota reached ({max_day}/{max_day}). Holding sends until tomorrow.")
                st.last_stats_json = json.dumps(stats)
                safe_commit(db)
                return stats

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
            recent = recent_applied_keys(db, self.user_id, days=15) if bool(profile.dedupe_domain) else {"role_company_keys": set(), "recent_emails": set()}
            recent_role_keys = recent["role_company_keys"]
            recent_emails = recent["recent_emails"]

            candidates = []
            for uj, listing in rows:
                em = (uj.email_override or listing.email or "").strip().lower()
                if not em or em in bounced_set:
                    continue
                if em in recent_emails:
                    continue
                rk = (normalize_company_key(listing.company), normalize_role_key(listing.title))
                if rk[0] and rk[1] and rk in recent_role_keys:
                    continue
                candidates.append((uj, listing))
            if regions:
                reg_kws = [kw for reg in regions for kw in REGION_DEFS.get(reg, {}).get("keywords", [])]
                reg_srcs = [src for reg in regions for src in REGION_DEFS.get(reg, {}).get("sources", [])]
                candidates = [
                    (uj, listing) for uj, listing in candidates
                    if listing.source in reg_srcs or any(kw in (listing.location or "").lower() for kw in reg_kws)
                ]
            if role:
                role_kws = ROLE_PRESETS.get(role.lower(), [role.lower()])
                candidates = [
                    (uj, listing) for uj, listing in candidates
                    if any(rk in (listing.title or "").lower() for rk in role_kws)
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
            cycle_keys = set()
            for uj, listing, tz_info in ordered:
                if len(picked_ids) >= min(max_cycle, rem) or self._stop_event.is_set():
                    break
                em_low = (uj.email_override or listing.email or "").strip().lower()
                rk = (normalize_company_key(listing.company), normalize_role_key(listing.title))
                if bool(profile.dedupe_domain) and (em_low in cycle_keys or (rk[0] and rk[1] and rk in cycle_keys)):
                    continue
                if em_low:
                    cycle_keys.add(em_low)
                if rk[0] and rk[1]:
                    cycle_keys.add(rk)
                self.log("TARGET", f"[{uj.id}] {listing.title} @ {listing.company} ({tz_info['label']} · {tz_info['badge']})")
                picked_ids.append(uj.id)

            if picked_ids:
                res = apply_user_jobs_batch(
                    db, self.user_id, profile, secrets_dict, picked_ids,
                    ignore_limit=False, delay_range=(15, 35),
                    dedupe_domain=bool(profile.dedupe_domain),
                    verify_mx=bool(profile.verify_mx),
                )
                stats["sent"] = len(res["sent"])
                stats["skipped"] = len(res["skipped"])
                for item in res["sent"]:
                    self.log("DISPATCH", f"Sent -> {item['company']} ({item['email']}) for {item['title']}")
                for sk in res["skipped"]:
                    self.log("MX-GUARD", f"Skipped [{sk['id']}]: {sk['reason']}")
                for er in res["errors"]:
                    self.log("ERROR", f"Stopped [{er['id']}]: {er['error']}")
            elif held_count > 0:
                self.log(
                    "HOLD",
                    f"Holding {held_count} queued job(s) — outside HR hours / 5-day weekend (policy={weekend_policy}). Waiting for next HR window.",
                )
            else:
                self.log("QUEUE", "No eligible uncontacted email jobs matching current filters.")

            # Step 4: Auto-fill & submit eligible URL-only ATS forms locally via Playwright (if installed)
            rem_after_email = max(0, rem - stats["sent"])
            if rem_after_email > 0 and is_playwright_available() and not self._stop_event.is_set():
                web_candidates = []
                for uj, listing in rows:
                    if (uj.email_override or listing.email or "").strip():
                        continue
                    if not (listing.url or "").strip() or "[Web-Auto-Apply:" in (uj.notes or ""):
                        continue
                    url_low = (listing.url or "").lower()
                    if listing.source == "linkedin" or any(
                        h in url_low
                        for h in (
                            "myworkdayjobs.com", "linkedin.com", "indeed.com", "naukri.com",
                            "remotive.com", "remoteok.com", "arbeitnow.com", "jobicy.com",
                            "weworkremotely.com", "himalayas.app", "workingnomads.com",
                            "ycombinator.com", "technopark.in", "infopark.in", "ulcyberpark.com",
                            "cyberparkkerala.org", "adzuna.", "jooble.", "glassdoor.com", "wellfound.com",
                        )
                    ):
                        continue
                    rk = (normalize_company_key(listing.company), normalize_role_key(listing.title))
                    if rk[0] and rk[1] and rk in recent_role_keys:
                        continue
                    web_candidates.append((uj, listing))
                if regions:
                    reg_kws = [kw for reg in regions for kw in REGION_DEFS.get(reg, {}).get("keywords", [])]
                    reg_srcs = [src for reg in regions for src in REGION_DEFS.get(reg, {}).get("sources", [])]
                    web_candidates = [
                        (uj, listing) for uj, listing in web_candidates
                        if listing.source in reg_srcs or any(kw in (listing.location or "").lower() for kw in reg_kws)
                    ]
                if role:
                    role_kws = ROLE_PRESETS.get(role.lower(), [role.lower()])
                    web_candidates = [
                        (uj, listing) for uj, listing in web_candidates
                        if any(rk in (listing.title or "").lower() for rk in role_kws)
                    ]
                _DIRECT_ATS_PRIORITY = {"greenhouse": 3, "lever": 3, "ashby": 3, "smartrecruiters": 2}
                web_candidates.sort(
                    key=lambda item: (_DIRECT_ATS_PRIORITY.get(item[1].source, 0), float(item[0].score or 0)),
                    reverse=True,
                )
                for uj, listing in web_candidates[: min(max_cycle, rem_after_email)]:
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
                    if wres.get("submitted"):
                        uj.status = "applied"
                        uj.applied_at = utcnow()
                        uj.notes = ((uj.notes or "") + f" [Web-Auto-Apply: submitted ({len(wres.get('filled', []))} fields)]").strip()
                        safe_commit(db)
                        stats["sent"] += 1
                        rk = (normalize_company_key(listing.company), normalize_role_key(listing.title))
                        if rk[0] and rk[1]:
                            recent_role_keys.add(rk)
                        self.log("WEB-APPLY", f"Auto-submitted -> {listing.company} ({listing.title})")
                    else:
                        uj.notes = ((uj.notes or "") + f" [Web-Auto-Apply: {wres.get('message', 'manual needed')[:120]}]").strip()
                        safe_commit(db)
                        self.log("WEB-APPLY", f"Skipped {listing.company}: {wres.get('message', 'manual review needed')}")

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

    def get_worker(self, user_id: int) -> UserAutopilotWorker:
        with self._lock:
            if user_id not in self._workers:
                self._workers[user_id] = UserAutopilotWorker(user_id)
            return self._workers[user_id]

    def stop_all(self, persist_disable: bool = False):
        with self._lock:
            for w in self._workers.values():
                w.stop(persist_disable=persist_disable)

    def resume_enabled_workers(self):
        """Auto-resume Autopilot workers that were enabled before server restart."""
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


autopilot_manager = AutopilotManager()
