#!/usr/bin/env python3
"""Deliverability guardrails, website email extractor, HR timezone scheduler, and 24/7 autopilot worker."""
import json
import os
import random
import re
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

HERE = Path(__file__).resolve().parent
BOUNCED_FILE = HERE / "bounced_emails.json"
AUTOPILOT_STATE_FILE = HERE / "autopilot_state.json"

EMAIL_STRICT_RE = re.compile(r"^[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+$")
EMAIL_SCAN_RE = re.compile(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9-.]+")

BLOCKED_PREFIXES = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "postmaster",
    "abuse", "mailer-daemon", "root", "webmaster", "privacy", "compliance",
    "bounce", "spam", "unsubscribe",
}

BLOCKED_DOMAINS = {
    "example.com", "example.org", "domain.com", "email.com", "test.com",
    "sentry.io", "w3.org", "schema.org", "wixpress.com", "cloudflare.com",
    "gravatar.com", "wordpress.org", "localhost",
    "infopark.in", "ulcyberpark.com", "technopark.in",
    "jobicy.com", "remoteok.com", "remoteok.io", "remotive.com", "remotive.io",
    "indeed.com", "linkedin.com", "glassdoor.com", "monster.com",
    "ziprecruiter.com", "wellfound.com", "angel.co", "simplyhired.com",
}

IGNORE_ASSET_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".woff", ".ico")
_MX_CACHE = {}


def extract_domain(email_or_url: str) -> str:
    val = (email_or_url or "").strip().lower()
    if not val:
        return ""
    if "@" in val:
        return val.split("@")[-1].strip().rstrip(".")
    parsed = urllib.parse.urlparse(val if "://" in val else f"https://{val}")
    return parsed.netloc.lower().removeprefix("www.").strip()


def load_bounced_emails() -> set:
    if BOUNCED_FILE.exists():
        try:
            data = json.loads(BOUNCED_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return {str(e).strip().lower() for e in data if e}
        except Exception:
            pass
    return set()


def save_bounced_emails(bounced_set: set):
    try:
        BOUNCED_FILE.write_text(json.dumps(sorted(bounced_set), indent=2), encoding="utf-8")
    except Exception:
        pass


def quarantine_email(email_addr: str):
    clean = (email_addr or "").strip().lower().rstrip(".")
    if not clean or "@" not in clean:
        return
    bounced = load_bounced_emails()
    if clean not in bounced:
        bounced.add(clean)
        save_bounced_emails(bounced)


def get_mx_records(domain: str, timeout: float = 4.0) -> list:
    clean = (domain or "").strip().lower().rstrip(".")
    if not clean:
        return []
    if clean in _MX_CACHE:
        return _MX_CACHE[clean]

    mx_hosts = []
    try:
        kwargs = {"capture_output": True, "text": True, "timeout": timeout}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(["nslookup", "-type=mx", clean], **kwargs)
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        mx_hosts = re.findall(r"mail exchanger\s*=\s*([^\s,;]+)", out, re.I)
        mx_hosts = [h.rstrip(".") for h in mx_hosts if h.rstrip(".")]
    except Exception:
        pass

    if not mx_hosts:
        try:
            infos = socket.getaddrinfo(clean, None)
            a_recs = sorted({info[4][0] for info in infos if info and info[4]})
            mx_hosts = a_recs
        except Exception:
            mx_hosts = []

    _MX_CACHE[clean] = mx_hosts
    return mx_hosts


def verify_email_deliverability(email_addr: str, excluded_domains=None, check_mx: bool = True):
    clean = (email_addr or "").strip().lower().rstrip(".")
    if not clean or not EMAIL_STRICT_RE.match(clean):
        return False, f"Invalid email syntax: {clean or '(empty)'}"
    if any(clean.endswith(ext) for ext in IGNORE_ASSET_EXTS):
        return False, "Asset filename matched instead of email"

    user, domain = clean.split("@", 1)
    if clean in load_bounced_emails():
        return False, f"Email '{clean}' is quarantined (previous bounce)"
    if user in BLOCKED_PREFIXES or user.startswith(("no-reply", "noreply", "donotreply")):
        return False, f"Blocked unmonitored prefix: {user}@"
    if domain in BLOCKED_DOMAINS:
        return False, f"Blocked or aggregator domain: {domain}"
    for exc in (excluded_domains or []):
        ex = (exc or "").strip().lower()
        if ex and (ex == domain or domain.endswith("." + ex)):
            return False, f"Excluded domain in settings: {domain}"

    if check_mx:
        mx = get_mx_records(domain)
        if not mx:
            return False, f"Domain '{domain}' has no active MX/A mail records"
        return True, f"Deliverable (MX/A: {mx[0]})"
    return True, "Syntax & blocklist checks passed"


# --------------------------------------------------------- email extraction
def _score_email(email_addr: str) -> int:
    e = email_addr.lower()
    if any(k in e for k in ("careers", "career", "jobs", "job", "hiring", "recruit", "talent", "hr")):
        return 100
    if any(k in e for k in ("apply", "resume", "cv", "join")):
        return 90
    if any(k in e for k in ("team", "people")):
        return 70
    if any(k in e for k in ("info", "contact", "hello")):
        return 45
    return 25


def extract_emails_from_html(raw_html: str) -> list:
    found = set()
    for m in re.findall(r"mailto:([^\"'\s>?]+)", raw_html or "", re.I):
        ok, _ = verify_email_deliverability(m, check_mx=False)
        if ok:
            found.add(m.strip().lower())
    for m in EMAIL_SCAN_RE.findall(raw_html or ""):
        ok, _ = verify_email_deliverability(m, check_mx=False)
        if ok:
            found.add(m.strip().lower())
    return sorted(found, key=_score_email, reverse=True)


def find_emails_for_website(base_url: str, timeout: int = 5) -> list:
    if not base_url:
        return []
    url = base_url if base_url.startswith(("http://", "https://")) else f"https://{base_url}"
    parsed = urllib.parse.urlparse(url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    found = set()
    for path in ("", "/careers", "/jobs", "/contact", "/contact-us", "/join-us"):
        try:
            req = urllib.request.Request(urllib.parse.urljoin(root, path), headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if "text/html" not in (r.headers.get("Content-Type") or "").lower():
                    continue
                emails = extract_emails_from_html(r.read().decode("utf-8", "replace"))
                for e in emails:
                    found.add(e)
                if any(_score_email(e) >= 90 for e in found):
                    break
        except Exception:
            continue
    return sorted(found, key=_score_email, reverse=True)


# --------------------------------------------------------- timezone scheduler
_TZ_INFO_MAP = {
    "india": ("Asia/Kolkata", 5.5, "India (Kerala / IST)"),
    "uae": ("Asia/Dubai", 4.0, "UAE (Dubai)"),
    "saudi": ("Asia/Riyadh", 3.0, "Saudi (Riyadh)"),
    "switzerland": ("Europe/Zurich", 1.0, "Europe (CET)"),
    "germany": ("Europe/Berlin", 1.0, "Germany (CET)"),
    "uk": ("Europe/London", 0.0, "UK (London)"),
    "us": ("America/New_York", -5.0, "US (EST)"),
    "singapore": ("Asia/Singapore", 8.0, "Singapore (SGT)"),
    "australia": ("Australia/Sydney", 10.0, "Australia (AEST)"),
    "remote": ("UTC", 0.0, "Remote (UTC)"),
}


def _resolve_tz(location_str: str):
    low = (location_str or "").lower()
    key = "india"
    if any(k in low for k in ("india", "kochi", "infopark", "trivandrum", "technopark", "kozhikode", "calicut", "cyberpark", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi")):
        key = "india"
    elif any(k in low for k in ("uae", "dubai", "emirates", "abu dhabi", "qatar", "oman", "bahrain", "kuwait")):
        key = "uae"
    elif any(k in low for k in ("saudi", "ksa", "riyadh", "jeddah")):
        key = "saudi"
    elif any(k in low for k in ("switzerland", "zurich", "geneva", "germany", "berlin", "munich", "austria", "belgium", "netherlands", "france", "europe")):
        key = "switzerland"
    elif any(k in low for k in ("united kingdom", "uk", "london", "manchester", "ireland")):
        key = "uk"
    elif any(k in low for k in ("united states", "usa", "canada", "austin", "new york", "san francisco")):
        key = "us"
    elif "singapore" in low:
        key = "singapore"
    elif any(k in low for k in ("australia", "sydney", "melbourne")):
        key = "australia"
    elif any(k in low for k in ("remote", "worldwide", "anywhere", "homeoffice", "global")):
        key = "remote"

    iana_name, offset_hrs, label = _TZ_INFO_MAP[key]
    if ZoneInfo is not None:
        try:
            return key, ZoneInfo(iana_name), label
        except Exception:
            pass
    return key, timezone(timedelta(hours=offset_hrs), name=iana_name), label


def get_region_schedule_info(location_str: str) -> dict:
    key, tz, label = _resolve_tz(location_str)
    local_dt = datetime.now(tz)
    wd = local_dt.weekday()
    hr = local_dt.hour + local_dt.minute / 60.0
    is_weekend = (wd in (4, 5)) if key == "saudi" else (wd in (5, 6))
    is_morning = (not is_weekend) and (8.5 <= hr <= 13.0)
    is_business = (not is_weekend) and (8.0 <= hr <= 18.0)

    if is_morning:
        window = "morning"
        badge = "Morning Prime"
        weight = 100
    elif is_business:
        window = "business"
        badge = "Business Hours"
        weight = 50
    elif is_weekend:
        window = "weekend"
        badge = "Weekend"
        weight = 10
    else:
        window = "night"
        badge = "After Hours"
        weight = 20

    return {
        "hub": key,
        "label": label,
        "local_time": local_dt.strftime("%I:%M %p"),
        "window": window,
        "badge": badge,
        "is_morning": is_morning,
        "is_business": is_business,
        "weight": weight,
    }


def get_radar_hubs() -> list:
    hubs = [
        ("India / Kerala", "Kochi, India"),
        ("UAE / Dubai", "Dubai, UAE"),
        ("Saudi Arabia", "Riyadh, Saudi Arabia"),
        ("Europe (CET)", "Zurich, Switzerland"),
        ("UK (London)", "London, United Kingdom"),
        ("Singapore", "Singapore"),
        ("US (EST)", "New York, United States"),
    ]
    out = []
    for title, loc in hubs:
        info = get_region_schedule_info(loc)
        info["title"] = title
        out.append(info)
    return out


def prioritize_by_timezone(jobs: list) -> list:
    return sorted(
        jobs,
        key=lambda j: (get_region_schedule_info(j.get("location") or "").get("weight", 0), float(j.get("score") or 0)),
        reverse=True,
    )


# --------------------------------------------------------- 24/7 autopilot worker
class AutopilotWorker:
    def __init__(self):
        self._lock = threading.RLock()
        self._thread = None
        self._stop_event = threading.Event()
        self._cycle_running = False
        self._logs = []
        self._config = {
            "running": False,
            "interval_min": 30,
            "max_per_cycle": 3,
            "regions": [],
            "role": "",
            "last_run": "",
            "next_run": "",
            "last_stats": {},
        }
        self._load_state()

    def _load_state(self):
        if AUTOPILOT_STATE_FILE.exists():
            try:
                data = json.loads(AUTOPILOT_STATE_FILE.read_text(encoding="utf-8"))
                self._config.update({k: data[k] for k in ("interval_min", "max_per_cycle", "regions", "role", "last_run", "last_stats") if k in data})
                self._logs = data.get("logs", [])[-80:]
            except Exception:
                pass
        self._config["running"] = False

    def _save_state(self):
        try:
            payload = {**self._config, "logs": self._logs[-80:]}
            AUTOPILOT_STATE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def log(self, tag: str, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] [{tag}] {msg}"
        with self._lock:
            self._logs.append(line)
            if len(self._logs) > 80:
                self._logs = self._logs[-80:]
            self._save_state()

    def status(self) -> dict:
        with self._lock:
            is_alive = self._thread is not None and self._thread.is_alive()
            return {
                **self._config,
                "running": is_alive,
                "cycle_running": self._cycle_running,
                "logs": list(self._logs[-50:]),
            }

    def start(self, interval_min=None, max_per_cycle=None, regions=None, role=None):
        with self._lock:
            if interval_min is not None:
                self._config["interval_min"] = max(5, int(interval_min))
            if max_per_cycle is not None:
                self._config["max_per_cycle"] = max(1, min(20, int(max_per_cycle)))
            if regions is not None:
                self._config["regions"] = list(regions)
            if role is not None:
                self._config["role"] = str(role or "").strip()

            if self._thread is not None and self._thread.is_alive():
                self._save_state()
                return self.status()

            self._stop_event.clear()
            self._config["running"] = True
            self._thread = threading.Thread(target=self._loop, daemon=True, name="jobbot-autopilot")
            self._thread.start()
            self.log("AUTOPILOT", f"Started 24/7 loop (every {self._config['interval_min']}m, max {self._config['max_per_cycle']}/cycle, regions={self._config['regions'] or ['all']}, role='{self._config['role'] or 'all'}').")
        return self.status()

    def stop(self):
        with self._lock:
            self._stop_event.set()
            self._config["running"] = False
            self._config["next_run"] = ""
            self.log("AUTOPILOT", "Paused by user.")
        return self.status()

    def run_once_async(self, regions=None, role=None, max_per_cycle=None):
        with self._lock:
            if regions is not None:
                self._config["regions"] = list(regions)
            if role is not None:
                self._config["role"] = str(role or "").strip()
            if max_per_cycle is not None:
                self._config["max_per_cycle"] = max(1, min(20, int(max_per_cycle)))
            if self._cycle_running:
                return {"started": False, "message": "Cycle already running."}
        t = threading.Thread(target=self.run_cycle, daemon=True, name="jobbot-autopilot-once")
        t.start()
        return {"started": True, "message": "Instant autopilot cycle started."}

    def _loop(self):
        time.sleep(1.5)
        while not self._stop_event.is_set():
            try:
                self.run_cycle()
            except Exception as e:
                self.log("ERROR", f"Cycle error: {e}")
            mins = self._config["interval_min"]
            nxt = datetime.now() + timedelta(minutes=mins)
            with self._lock:
                self._config["next_run"] = nxt.strftime("%I:%M %p")
                self._save_state()
            self.log("SLEEP", f"Sleeping {mins}m until {self._config['next_run']}...")
            for _ in range(mins * 60):
                if self._stop_event.is_set():
                    break
                time.sleep(1)

    def run_cycle(self):
        import jobbot

        with self._lock:
            if self._cycle_running:
                return {"skipped": "already_running"}
            self._cycle_running = True
            regions = list(self._config.get("regions") or [])
            role = self._config.get("role") or ""
            max_cycle = int(self._config.get("max_per_cycle") or 3)
            self._config["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._save_state()

        stats = {"sent": 0, "bounces": 0, "fetched": 0, "skipped": 0}
        try:
            cfg = jobbot.load_config()
            safety = cfg.get("safety", {})
            sm = cfg.get("apply", {}).get("smtp", {})
            pwd = (os.environ.get(sm.get("password_env", "JOBBOT_SMTP_PASSWORD")) or "").replace(" ", "").strip()

            # Step 1: Bounce & Reply Sync
            if pwd:
                try:
                    rep = jobbot.check_replies(cfg)
                    b_cnt = rep.get("bounces", 0)
                    stats["bounces"] = b_cnt
                    self.log("BOUNCE-GUARD", f"Checked {rep['checked']} inbox msgs -> {rep['new_replies']} new replies, {b_cnt} bounce(s) quarantined.")
                except Exception as e:
                    self.log("BOUNCE-GUARD", f"IMAP check skipped: {e}")
            else:
                self.log("AUTH", "Gmail App Password not set — scouting only (connect Gmail to enable sending).")

            # Step 2: Scout new jobs
            try:
                f_res = jobbot.run_fetch(cfg, demo=False, sync_gh=False, verbose=False, regions=regions, role=role)
                stats["fetched"] = f_res.get("added", 0)
                self.log("SCOUT", f"Scanned sources -> {stats['fetched']} new matching job(s) added.")
            except Exception as e:
                self.log("SCOUT", f"Fetch note: {e}")

            if not pwd:
                with self._lock:
                    self._config["last_stats"] = stats
                    self._save_state()
                return stats

            # Step 3: Select candidates by Region/Role & prioritize by HR Timezone
            con = jobbot.db()
            max_day = int(cfg.get("apply", {}).get("max_per_day", 25))
            rem = max(0, max_day - jobbot.applied_today(con))
            if rem <= 0:
                self.log("QUOTA", f"Daily quota reached ({max_day}/{max_day}). Holding sends until tomorrow.")
                with self._lock:
                    self._config["last_stats"] = stats
                    self._save_state()
                return stats

            candidates = [dict(r) for r in con.execute("SELECT * FROM jobs WHERE status='new' AND email IS NOT NULL AND email != '' ORDER BY score DESC").fetchall()]
            if regions:
                reg_kws = [kw for reg in regions for kw in jobbot.REGION_DEFS.get(reg, {}).get("keywords", [])]
                reg_srcs = [src for reg in regions for src in jobbot.REGION_DEFS.get(reg, {}).get("sources", [])]
                candidates = [
                    j for j in candidates
                    if j["source"] in reg_srcs or any(kw in (j.get("location") or "").lower() for kw in reg_kws)
                ]
            if role:
                role_kws = jobbot.ROLE_PRESETS.get(role.lower(), [role.lower()])
                candidates = [
                    j for j in candidates
                    if any(rk in (j.get("title") or "").lower() for rk in role_kws)
                ]

            ordered = prioritize_by_timezone(candidates)
            batch_limit = min(max_cycle, rem)
            min_d = int(safety.get("autopilot_min_delay_sec", 20))
            max_d = int(safety.get("autopilot_max_delay_sec", 55))
            if max_d < min_d:
                max_d = min_d

            picked_ids = []
            for j in ordered:
                if len(picked_ids) >= batch_limit or self._stop_event.is_set():
                    break
                tz_info = get_region_schedule_info(j.get("location") or "")
                self.log("TARGET", f"[{j['id']}] {j['title']} @ {j['company']} ({tz_info['label']} · {tz_info['badge']})")
                picked_ids.append(j["id"])

            if picked_ids:
                res = jobbot.apply_jobs_batch(
                    cfg,
                    picked_ids,
                    ignore_limit=False,
                    delay_range=(min_d, max_d),
                    dedupe_domain=bool(safety.get("dedupe_domain", True)),
                    verify_mx=bool(safety.get("verify_mx", True)),
                )
                stats["sent"] = len(res["sent"])
                stats["skipped"] = len(res["skipped"])
                for item in res["sent"]:
                    self.log("DISPATCH", f"Sent -> {item['company']} ({item['email']}) for {item['title']}")
                for sk in res["skipped"]:
                    self.log("MX-GUARD", f"Skipped [{sk['id']}]: {sk['reason']}")
                for er in res["errors"]:
                    self.log("ERROR", f"Stopped [{er['id']}]: {er['error']}")
            else:
                self.log("QUEUE", "No eligible uncontacted email jobs matching current region/role filters.")

            with self._lock:
                self._config["last_stats"] = stats
                self._save_state()
            return stats
        finally:
            with self._lock:
                self._cycle_running = False


_AUTOPILOT_SINGLETON = AutopilotWorker()


def get_autopilot() -> AutopilotWorker:
    return _AUTOPILOT_SINGLETON
