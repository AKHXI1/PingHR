import base64
import email as email_pkg
import hashlib
import imaplib
import json
import os
import random
import re
import smtplib
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr, parsedate_to_datetime
from pathlib import Path

from sqlalchemy.orm import Session

from backend.database import safe_commit
from backend.models import BouncedEmail, JobListing, SentHash, UserJob, UserProfile, utcnow
from backend.services.matcher import generate_cover_letter, strip_html

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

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
    "infopark.in", "ulcyberpark.com", "technopark.in", "cyberparkkerala.org",
    "ycombinator.com", "workingnomads.com", "weworkremotely.com", "himalayas.app", "arbeitnow.com",
    "jobicy.com", "remoteok.com", "remoteok.io", "remotive.com", "remotive.io",
    "indeed.com", "linkedin.com", "glassdoor.com", "monster.com",
    "ziprecruiter.com", "wellfound.com", "angel.co", "simplyhired.com",
}

_FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com",
    "hotmail.com", "live.com", "icloud.com", "proton.me", "protonmail.com", "zoho.com",
}

IGNORE_ASSET_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".woff", ".ico")
_MX_CACHE: dict[str, list[str]] = {}


def extract_domain(email_or_url: str) -> str:
    val = (email_or_url or "").strip().lower()
    if not val:
        return ""
    if "@" in val:
        return val.split("@")[-1].strip().rstrip(".")
    parsed = urllib.parse.urlparse(val if "://" in val else f"https://{val}")
    return parsed.netloc.lower().removeprefix("www.").strip()


def quarantine_email(db: Session, user_id: int, email_addr: str, reason: str = ""):
    clean = (email_addr or "").strip().lower().rstrip(".")
    if not clean or "@" not in clean:
        return
    exists = db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id, BouncedEmail.email == clean).first()
    if not exists:
        db.add(BouncedEmail(user_id=user_id, email=clean, reason=reason[:250]))
        safe_commit(db)


def get_mx_records(domain: str, timeout: float = 4.0) -> list[str]:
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
        mx_hosts = [h.rstrip(".") for h in re.findall(r"mail exchanger\s*=\s*([^\s,;]+)", out, re.I) if h.rstrip(".")]
    except Exception:
        pass
    if not mx_hosts:
        try:
            infos = socket.getaddrinfo(clean, None)
            mx_hosts = sorted({info[4][0] for info in infos if info and info[4]})
        except Exception:
            mx_hosts = []
    _MX_CACHE[clean] = mx_hosts
    return mx_hosts


def verify_email_deliverability(
    db: Session | None,
    user_id: int | None,
    email_addr: str,
    excluded_domains: list[str] | None = None,
    check_mx: bool = True,
) -> tuple[bool, str]:
    clean = (email_addr or "").strip().lower().rstrip(".")
    if not clean or not EMAIL_STRICT_RE.match(clean):
        return False, f"Invalid email syntax: {clean or '(empty)'}"
    if any(clean.endswith(ext) for ext in IGNORE_ASSET_EXTS):
        return False, "Asset filename matched instead of email"

    user_part, domain = clean.split("@", 1)
    if db is not None and user_id is not None:
        bounced = db.query(BouncedEmail).filter(BouncedEmail.user_id == user_id, BouncedEmail.email == clean).first()
        if bounced:
            return False, f"Email '{clean}' is quarantined (previous bounce)"
    if user_part in BLOCKED_PREFIXES or user_part.startswith(("no-reply", "noreply", "donotreply")):
        return False, f"Blocked unmonitored prefix: {user_part}@"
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


def extract_emails_from_html(raw_html: str) -> list[str]:
    found = set()
    for m in re.findall(r"mailto:([^\"'\s>?]+)", raw_html or "", re.I):
        ok, _ = verify_email_deliverability(None, None, m, check_mx=False)
        if ok:
            found.add(m.strip().lower())
    for m in EMAIL_SCAN_RE.findall(raw_html or ""):
        ok, _ = verify_email_deliverability(None, None, m, check_mx=False)
        if ok:
            found.add(m.strip().lower())
    return sorted(found, key=_score_email, reverse=True)

def find_emails_for_website(base_url: str, timeout: int = 5) -> list[str]:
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
                for e in extract_emails_from_html(r.read().decode("utf-8", "replace")):
                    found.add(e)
                if any(_score_email(e) >= 90 for e in found):
                    break
        except Exception:
            continue
    return sorted(found, key=_score_email, reverse=True)


_TYPO_DOMAIN_FIXES = (
    ("gobal.com", "global.com"),
    ("gamil.com", "gmail.com"),
    ("gmial.com", "gmail.com"),
    ("yaho.com", "yahoo.com"),
    ("outlok.com", "outlook.com"),
    ("hotmal.com", "hotmail.com"),
    ("technologes.", "technologies."),
    (".co.im", ".co.in"),
)


def normalize_company_key(company: str) -> str:
    s = re.sub(r"\b(pvt|private|ltd|limited|llp|inc|llc|corp|technologies|solutions|india)\b", "", (company or "").lower())
    return re.sub(r"[^a-z0-9]+", "", s).strip()


def normalize_role_key(title: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", (title or "").lower())
    s = re.sub(r"\b(remote|urgent|immediate|hiring|fresher|intern|junior|senior|sr|jr|lead|i|ii|iii)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def recent_applied_keys(db: Session, user_id: int, days: int = 15) -> dict:
    cutoff = utcnow() - timedelta(days=days)
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status.in_(["applied", "interview", "offer", "rejected"]))
        .all()
    )
    role_company_keys = set()
    recent_emails = set()
    for uj, listing in rows:
        if uj.applied_at and uj.applied_at < cutoff:
            continue
        em = (uj.email_override or listing.email or "").strip().lower()
        if em:
            recent_emails.add(em)
        rk = (normalize_company_key(listing.company), normalize_role_key(listing.title))
        if rk[0] and rk[1]:
            role_company_keys.add(rk)
    return {"role_company_keys": role_company_keys, "recent_emails": recent_emails}


def _try_fix_typo_email(email_addr: str) -> str:
    if "@" not in email_addr:
        return ""
    local, dom = email_addr.strip().lower().split("@", 1)
    for bad, good in _TYPO_DOMAIN_FIXES:
        if bad in dom:
            return f"{local}@{dom.replace(bad, good)}"
    return ""


def analyze_and_recover_bounced_jobs(
    db: Session,
    user_id: int,
    profile: UserProfile | None,
    limit: int = 25,
    force: bool = False,
) -> dict:
    """Analyze bounced jobs, fix typos or discover alternate HR emails, or convert to Web-Apply."""
    excluded = json.loads(profile.excluded_domains_json or "[]") if profile else []
    check_mx = bool(profile.verify_mx) if profile else True
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status == "bounced")
        .order_by(UserJob.id.asc())
        .all()
    )
    bounced_set = {
        b[0].strip().lower()
        for b in db.query(BouncedEmail.email).filter(BouncedEmail.user_id == user_id).all()
        if b[0]
    }
    stats = {
        "checked": 0,
        "fixed_typo": 0,
        "found_alt_email": 0,
        "converted_web_apply": 0,
        "unrecoverable": 0,
        "details": [],
    }
    for uj, listing in rows:
        if stats["checked"] >= limit:
            break
        if not force and "[Bounce-Analyzed]" in (uj.notes or ""):
            continue
        stats["checked"] += 1
        bad_email = (uj.email_override or listing.email or "").strip().lower()
        bad_dom = extract_domain(bad_email)
        recovered = False

        # 1. Try domain typo auto-fix (e.g. prompttechgobal.com -> prompttechglobal.com)
        fixed_email = _try_fix_typo_email(bad_email)
        if fixed_email and fixed_email != bad_email and fixed_email not in bounced_set:
            ok, _ = verify_email_deliverability(db, user_id, fixed_email, excluded_domains=excluded, check_mx=check_mx)
            if ok:
                uj.email_override = fixed_email
                uj.status = "new"
                uj.reply_subject = ""
                uj.notes = f"[Bounce-Fixed: typo {bad_email} -> {fixed_email}]"
                stats["fixed_typo"] += 1
                stats["details"].append({"id": uj.id, "company": listing.company, "action": "fixed_typo", "email": fixed_email})
                recovered = True

        # 2. Try crawling company website (or email's domain if listing URL is an aggregator)
        if not recovered and bad_dom not in BLOCKED_DOMAINS:
            probe_urls = []
            if listing.url and not any(h in listing.url.lower() for h in _SKIP_CRAWL_HOSTS):
                probe_urls.append(listing.url)
            if bad_dom:
                probe_urls.extend([f"https://{bad_dom}", f"https://www.{bad_dom}"])
            for purl in probe_urls:
                for cand in find_emails_for_website(purl, timeout=4):
                    clow = cand.strip().lower()
                    if not clow or clow == bad_email or clow in bounced_set:
                        continue
                    ok, _ = verify_email_deliverability(db, user_id, clow, excluded_domains=excluded, check_mx=check_mx)
                    if ok:
                        uj.email_override = clow
                        uj.status = "new"
                        uj.reply_subject = ""
                        uj.notes = f"[Bounce-Fixed: replaced {bad_email} -> {clow}]"
                        stats["found_alt_email"] += 1
                        stats["details"].append({"id": uj.id, "company": listing.company, "action": "found_alt_email", "email": clow})
                        recovered = True
                        break
                if recovered:
                    break

        # 3. Fallback: convert to Web-Apply if a valid external URL exists
        if not recovered and (listing.url or "").strip():
            uj.email_override = ""
            if (listing.email or "").strip().lower() == bad_email:
                listing.email = ""
            uj.status = "new"
            uj.reply_subject = ""
            uj.notes = f"[Bounce-Analyzed] [Web-Apply-Fallback: cleared {bad_email or 'bad email'}]"
            stats["converted_web_apply"] += 1
            stats["details"].append({"id": uj.id, "company": listing.company, "action": "converted_web_apply", "url": listing.url})
            recovered = True

        if not recovered:
            if "[Bounce-Analyzed]" not in (uj.notes or ""):
                uj.notes = ((uj.notes or "") + " [Bounce-Analyzed]").strip()
            stats["unrecoverable"] += 1
            stats["details"].append({"id": uj.id, "company": listing.company, "action": "unrecoverable"})

    safe_commit(db)
    return stats


_SKIP_CRAWL_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
    "myworkdayjobs.com", "linkedin.com", "indeed.com", "naukri.com",
    "remotive.com", "remoteok.com", "arbeitnow.com", "jobicy.com",
    "weworkremotely.com", "himalayas.app", "workingnomads.com",
    "ycombinator.com", "technopark.in", "infopark.in", "ulcyberpark.com",
    "cyberparkkerala.org", "adzuna.", "jooble.", "glassdoor.com", "wellfound.com",
)


def discover_and_assign_hr_email(
    db: Session,
    user_id: int,
    uj: UserJob,
    listing: JobListing,
    excluded_domains: list[str] | None = None,
    check_mx: bool = True,
    mark_attempted: bool = False,
) -> str:
    """Crawl a job listing's website for a deliverable HR email and assign it."""
    url = (listing.url or "").strip()
    if not url:
        return ""
    host = (urllib.parse.urlparse(url).netloc or "").lower()
    if any(skip in host for skip in _SKIP_CRAWL_HOSTS):
        if mark_attempted and "[Email-Probe:" not in (uj.notes or ""):
            uj.notes = ((uj.notes or "") + " [Email-Probe: ats-portal]").strip()
            safe_commit(db)
        return ""
    found = find_emails_for_website(url)
    picked = ""
    for cand in found:
        ok, _ = verify_email_deliverability(
            db, user_id, cand, excluded_domains=excluded_domains or [], check_mx=check_mx
        )
        if ok:
            picked = cand
            break
    if picked:
        uj.email_override = picked
        if not listing.email:
            listing.email = picked
        safe_commit(db)
        return picked
    if mark_attempted and "[Email-Probe:" not in (uj.notes or ""):
        uj.notes = ((uj.notes or "") + " [Email-Probe: none]").strip()
        safe_commit(db)
    return ""


# ----------------------------------------------------------------- timezone radar
_TZ_INFO_MAP = {
    "india": ("Asia/Kolkata", 5.5, "India (IST)", (5, 6), "Sat–Sun Wknd"),
    "uae": ("Asia/Dubai", 4.0, "UAE (Dubai)", (5, 6), "Sat–Sun Wknd"),
    "saudi": ("Asia/Riyadh", 3.0, "GCC (Saudi/Qatar/Kuwait)", (4, 5), "Sun–Thu · Fri–Sat Wknd"),
    "oman": ("Asia/Muscat", 4.0, "Oman (Muscat)", (4, 5), "Sun–Thu · Fri–Sat Wknd"),
    "switzerland": ("Europe/Zurich", 1.0, "Europe (CET)", (5, 6), "Sat–Sun Wknd"),
    "uk": ("Europe/London", 0.0, "UK (London)", (5, 6), "Sat–Sun Wknd"),
    "us": ("America/New_York", -5.0, "US (EST)", (5, 6), "Sat–Sun Wknd"),
    "singapore": ("Asia/Singapore", 8.0, "Singapore (SGT)", (5, 6), "Sat–Sun Wknd"),
    "australia": ("Australia/Sydney", 10.0, "Australia (AEST)", (5, 6), "Sat–Sun Wknd"),
    "remote": ("UTC", 0.0, "Remote (UTC)", (5, 6), "Sat–Sun Wknd"),
}

_ENTERPRISE_FIVE_DAY_SOURCES = {"workday", "greenhouse", "lever", "ashby", "smartrecruiters"}
_SATURDAY_FRIENDLY_SOURCES = {"infopark", "technopark", "cyberpark"}


def classify_company_workweek(
    source: str = "",
    company: str = "",
    location: str = "",
    description: str = "",
    override: str = "auto",
) -> str:
    """Classify a company/job as strict 'five_day' or 'weekend_ok' (6-day / Saturday-working)."""
    ov = (override or "auto").strip().lower()
    if ov in ("five_day", "weekend_ok"):
        return ov
    low_desc = f"{company or ''} {description or ''}".lower()
    if any(k in low_desc for k in (
        "5 days working", "5-day work", "five days a week", "monday to friday", "monday - friday", "mon-fri", "mon to fri",
        "saturdays & sundays off", "weekends off",
    )):
        return "five_day"
    if any(k in low_desc for k in (
        "6 days working", "6-day work", "six days a week", "monday to saturday", "monday - saturday", "mon-sat",
        "saturday working", "saturdays working", "alternate saturday", "working on saturday", "weekend shift", "rotational off",
    )):
        return "weekend_ok"
    src = (source or "").strip().lower()
    if src in _ENTERPRISE_FIVE_DAY_SOURCES:
        return "five_day"
    if src in _SATURDAY_FRIENDLY_SOURCES:
        return "weekend_ok"
    return "five_day"


def _resolve_tz(location_str: str):
    low = (location_str or "").lower()
    key = "remote"
    if any(k in low for k in ("india", "kochi", "infopark", "trivandrum", "technopark", "kozhikode", "calicut", "cyberpark", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi")):
        key = "india"
    elif any(k in low for k in ("uae", "dubai", "emirates", "abu dhabi", "sharjah", "ajman")):
        key = "uae"
    elif any(k in low for k in ("oman", "muscat")):
        key = "oman"
    elif any(k in low for k in ("saudi", "ksa", "riyadh", "jeddah", "dammam", "qatar", "doha", "bahrain", "manama", "kuwait")):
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

    iana_name, offset_hrs, label, weekend_days, workweek_rule = _TZ_INFO_MAP[key]
    if ZoneInfo is not None:
        try:
            return key, ZoneInfo(iana_name), label, weekend_days, workweek_rule
        except Exception:
            pass
    return key, timezone(timedelta(hours=offset_hrs), name=iana_name), label, weekend_days, workweek_rule


def get_region_schedule_info(
    location_str: str,
    *,
    source: str = "",
    company: str = "",
    description: str = "",
    workweek_override: str = "auto",
    weekend_policy: str = "smart",
    now_utc: datetime | None = None,
) -> dict:
    key, tz, label, weekend_days, workweek_rule = _resolve_tz(location_str)
    local_dt = now_utc.astimezone(tz) if now_utc is not None else datetime.now(tz)
    wd = local_dt.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    hr = local_dt.hour + local_dt.minute / 60.0
    policy = (weekend_policy or "smart").strip().lower()
    if policy not in ("smart", "pause_all", "allow_all"):
        policy = "smart"

    workweek_type = classify_company_workweek(
        source=source, company=company, location=location_str, description=description, override=workweek_override
    )
    in_hr_hours = 8.0 <= hr <= 18.0
    in_morning_hours = 8.5 <= hr <= 13.0
    is_workweek_weekend = wd in weekend_days
    is_saturday_open = (wd == 5) and in_hr_hours  # 6-day / Saturday-working office hours

    is_morning = (not is_workweek_weekend) and in_morning_hours
    is_business = (not is_workweek_weekend) and in_hr_hours

    if is_morning:
        window, badge, weight, eligible = "morning", "Morning Prime", 100, True
    elif is_business:
        window, badge, weight, eligible = "business", "Business Hours", 50, True
    elif is_workweek_weekend:
        if policy == "smart" and workweek_type == "weekend_ok" and is_saturday_open:
            window, badge, weight, eligible = "saturday_open", "Sat · 6-Day Open", 40, True
        elif policy == "allow_all":
            window = "saturday_open" if is_saturday_open else "weekend"
            badge = "Sat · Override" if is_saturday_open else ("Weekend · Fri–Sat" if weekend_days == (4, 5) else "Weekend · Override")
            weight = 35 if is_saturday_open else 10
            eligible = True
        else:
            window = "weekend"
            if weekend_days == (4, 5):
                badge = "Weekend · Fri–Sat"
            elif is_saturday_open:
                badge = "Sat · 5-Day Paused"
            else:
                badge = "Weekend · Sat–Sun"
            weight, eligible = 0, False
    else:
        window = "night"
        badge = "After Hours"
        if policy == "allow_all":
            weight, eligible = 20, True
        else:
            weight, eligible = 10, False

    return {
        "hub": key,
        "label": label,
        "local_time": local_dt.strftime("%I:%M %p"),
        "window": window,
        "badge": badge,
        "is_morning": is_morning,
        "is_business": is_business,
        "is_weekend": is_workweek_weekend,
        "sat_open": is_saturday_open,
        "workweek_type": workweek_type,
        "workweek_rule": workweek_rule,
        "autopilot_eligible": eligible,
        "weight": weight,
    }


def get_radar_hubs(now_utc: datetime | None = None) -> list[dict]:
    hubs = [
        ("India", "Kochi, India"),
        ("UAE / Dubai", "Dubai, UAE"),
        ("Saudi / Qatar / Kuwait", "Riyadh, Saudi Arabia"),
        ("Oman (Muscat)", "Muscat, Oman"),
        ("Europe (CET)", "Zurich, Switzerland"),
        ("UK (London)", "London, United Kingdom"),
        ("Singapore", "Singapore"),
        ("US (EST)", "New York, United States"),
    ]
    out = []
    for title, loc in hubs:
        # For radar summary, reflect Sat 6-Day HR window when local Saturday is inside 8am-6pm
        info = get_region_schedule_info(loc, source="infopark", weekend_policy="smart", now_utc=now_utc)
        info["title"] = title
        out.append(info)
    return out


# ----------------------------------------------------------------- SMTP & IMAP
def _smtp_connect_and_login(profile: UserProfile, secrets_dict: dict):
    user = (profile.smtp_user or profile.contact_email or "").strip()
    pwd = (secrets_dict.get("smtp_password") or "").replace(" ", "").strip()
    if not (user and pwd):
        raise RuntimeError("SMTP not configured: save your Email & App Password in Settings & Keys.")
    host = (profile.smtp_host or "smtp.gmail.com").strip()
    port = int(profile.smtp_port or 465)
    try:
        if port == 587:
            s = smtplib.SMTP(host, port, timeout=25)
            s.starttls(context=ssl.create_default_context())
        else:
            s = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=25)
        s.login(user, pwd)
        return s, user
    except smtplib.SMTPAuthenticationError as e:
        raise RuntimeError("SMTP authentication rejected (535). Use a Gmail App Password or valid SMTP credentials.") from e
    except Exception as e:
        raise RuntimeError(
            f"SMTP connection failed ({host}:{port}): {e}. "
            "If hosted on Render Free, outbound SMTP ports 465/587 are blocked — add a free Brevo or Resend API key in Settings & Keys to send over HTTPS."
        ) from e


def _resolve_email_transport(profile: UserProfile, secrets_dict: dict) -> str:
    pref = (getattr(profile, "email_provider", "auto") or "auto").strip().lower()
    has_bridge = bool((secrets_dict.get("gmail_bridge_url") or "").strip())
    has_brevo = bool((secrets_dict.get("brevo_api_key") or "").strip())
    has_resend = bool((secrets_dict.get("resend_api_key") or "").strip())
    has_smtp = bool((profile.smtp_user or profile.contact_email) and (secrets_dict.get("smtp_password") or "").strip())
    if pref in ("gmail_bridge", "brevo", "resend", "smtp"):
        return pref
    if has_bridge:
        return "gmail_bridge"
    if has_brevo:
        return "brevo"
    if has_resend:
        return "resend"
    if has_smtp:
        return "smtp"
    return "smtp"


def has_email_delivery_configured(profile: UserProfile, secrets_dict: dict) -> bool:
    if (secrets_dict.get("gmail_bridge_url") or "").strip():
        return True
    sender = (profile.smtp_user or profile.contact_email or "").strip()
    if not sender:
        return False
    return bool(
        (secrets_dict.get("brevo_api_key") or "").strip()
        or (secrets_dict.get("resend_api_key") or "").strip()
        or (secrets_dict.get("smtp_password") or "").strip()
    )


def _https_email_request(url: str, headers: dict, payload: dict | None = None, method: str = "POST") -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=body,
        method=method,
        headers={
            "User-Agent": "PingHR/2.0",
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if payload is not None else {}),
            **headers,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as he:
        err_txt = he.read().decode("utf-8", "replace")
        raise RuntimeError(f"Email API HTTP {he.code}: {err_txt[:240]}") from he


def test_user_smtp(profile: UserProfile, secrets_dict: dict) -> dict:
    transport = _resolve_email_transport(profile, secrets_dict)
    sender = (profile.smtp_user or profile.contact_email or "").strip()
    if transport == "gmail_bridge":
        bridge_url = (secrets_dict.get("gmail_bridge_url") or "").strip()
        if not bridge_url.startswith("https://"):
            raise RuntimeError("Enter a valid Google Apps Script Web App URL (https://script.google.com/...) in Settings & Keys.")
        res = _https_email_request(bridge_url, {}, payload={"action": "ping"})
        if not res.get("ok"):
            raise RuntimeError(f"Gmail Apps Script returned error: {res}")
        return {"user": res.get("email") or sender or "Gmail Apps Script", "host": "Google Apps Script HTTPS (Free)"}
    if transport == "brevo":
        key = (secrets_dict.get("brevo_api_key") or "").strip()
        if not (sender and key):
            raise RuntimeError("Enter your Sender Email and Brevo API Key in Settings & Keys first.")
        acct = _https_email_request("https://api.brevo.com/v3/account", {"api-key": key}, method="GET")
        return {"user": sender, "host": f"Brevo HTTPS API ({acct.get('email') or 'verified'})"}
    if transport == "resend":
        key = (secrets_dict.get("resend_api_key") or "").strip()
        if not (sender and key):
            raise RuntimeError("Enter your Sender Email and Resend API Key in Settings & Keys first.")
        _https_email_request("https://api.resend.com/domains", {"Authorization": f"Bearer {key}"}, method="GET")
        return {"user": sender, "host": "Resend HTTPS API"}
    s, user = _smtp_connect_and_login(profile, secrets_dict)
    try:
        s.noop()
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return {"user": user, "host": profile.smtp_host or "smtp.gmail.com"}


def _record_sent_hash(db: Session, user_id: int, subject: str, body: str):
    norm_body = re.sub(r"\s+", " ", (body or "").strip().lower())
    for hv in (
        hashlib.sha256(norm_body.encode("utf-8")).hexdigest()[:20],
        hashlib.sha256((subject or "").strip().lower().encode("utf-8")).hexdigest()[:16],
    ):
        if not db.query(SentHash).filter(SentHash.user_id == user_id, SentHash.hash_val == hv).first():
            db.add(SentHash(user_id=user_id, hash_val=hv))
    safe_commit(db)


def applied_today_count(db: Session, user_id: int) -> int:
    today_start = datetime.combine(date.today(), datetime.min.time())
    return (
        db.query(UserJob)
        .filter(
            UserJob.user_id == user_id,
            UserJob.status.in_(["applied", "interview", "offer", "rejected"]),
            UserJob.applied_at >= today_start,
        )
        .count()
    )


def _get_resume_attachment(profile: UserProfile) -> tuple[bytes, str, str]:
    """Return (bytes, filename, ext) from disk or DB resume_blob fallback."""
    filename = (profile.resume_filename or "").strip()
    rpath = Path(profile.resume_path) if profile.resume_path else None
    if rpath and rpath.exists():
        raw = rpath.read_bytes()
        name = filename or rpath.name
        return raw, name, Path(name).suffix.lstrip(".").lower()
    blob = getattr(profile, "resume_blob", None)
    if blob:
        raw = bytes(blob)
        name = filename or "resume.pdf"
        return raw, name, Path(name).suffix.lstrip(".").lower()
    if (profile.resume_text or "").strip():
        name = filename or "resume.txt"
        return profile.resume_text.encode("utf-8"), name, "txt"
    raise RuntimeError("No resume file uploaded. Upload your resume in Profile & Resume first.")


def send_user_email(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    recipient: str,
    job_title: str,
    letter: str,
    subject: str | None = None,
    smtp_conn: tuple | None = None,
) -> str:
    resume_bytes, attach_name, ext = _get_resume_attachment(profile)
    final_subj = (subject or f"Application for {job_title} — {profile.full_name}").strip()
    sender_email = (profile.smtp_user or profile.contact_email or "").strip()
    sender_name = (profile.full_name or "Applicant").strip()
    transport = _resolve_email_transport(profile, secrets_dict)

    if transport == "gmail_bridge":
        bridge_url = (secrets_dict.get("gmail_bridge_url") or "").strip()
        if not bridge_url.startswith("https://"):
            raise RuntimeError("Gmail Apps Script URL missing or invalid. Save it in Settings & Keys first.")
        mime_type = {
            "pdf": "application/pdf",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "txt": "text/plain",
        }.get(ext, "application/octet-stream")
        res = _https_email_request(
            bridge_url,
            {},
            payload={
                "action": "send",
                "to": recipient.strip(),
                "subject": final_subj,
                "body": letter,
                "sender_name": sender_name,
                "attachment_name": attach_name,
                "attachment_mime": mime_type,
                "attachment_b64": base64.b64encode(resume_bytes).decode("ascii"),
            },
        )
        if not res.get("ok"):
            raise RuntimeError(f"Gmail Apps Script error: {res}")
        _record_sent_hash(db, user_id, final_subj, letter)
        return make_msgid()

    if transport == "brevo":
        key = (secrets_dict.get("brevo_api_key") or "").strip()
        if not (sender_email and key):
            raise RuntimeError("Brevo not configured: save your Sender Email & Brevo API Key in Settings & Keys.")
        res = _https_email_request(
            "https://api.brevo.com/v3/smtp/email",
            {"api-key": key},
            payload={
                "sender": {"name": sender_name, "email": sender_email},
                "to": [{"email": recipient.strip()}],
                "replyTo": {"email": sender_email, "name": sender_name},
                "subject": final_subj,
                "textContent": letter,
                "attachment": [{"name": attach_name, "content": base64.b64encode(resume_bytes).decode("ascii")}],
            },
        )
        _record_sent_hash(db, user_id, final_subj, letter)
        return str(res.get("messageId") or make_msgid())

    if transport == "resend":
        key = (secrets_dict.get("resend_api_key") or "").strip()
        if not (sender_email and key):
            raise RuntimeError("Resend not configured: save your Sender Email & Resend API Key in Settings & Keys.")
        res = _https_email_request(
            "https://api.resend.com/emails",
            {"Authorization": f"Bearer {key}"},
            payload={
                "from": f"{sender_name} <{sender_email}>",
                "to": [recipient.strip()],
                "reply_to": sender_email,
                "subject": final_subj,
                "text": letter,
                "attachments": [{"filename": attach_name, "content": base64.b64encode(resume_bytes).decode("ascii")}],
            },
        )
        _record_sent_hash(db, user_id, final_subj, letter)
        return str(res.get("id") or make_msgid())

    own_conn = smtp_conn is None
    s, smtp_user = _smtp_connect_and_login(profile, secrets_dict) if own_conn else smtp_conn
    try:
        msg = EmailMessage()
        msg_id = make_msgid()
        msg["Message-ID"] = msg_id
        msg["From"] = f"{profile.full_name or 'Applicant'} <{smtp_user}>"
        msg["To"] = recipient.strip()
        msg["Subject"] = final_subj
        msg.set_content(letter)
        subtype = {
            "pdf": "pdf",
            "docx": "vnd.openxmlformats-officedocument.wordprocessingml.document",
        }.get(ext, "octet-stream")
        msg.add_attachment(
            resume_bytes,
            maintype="application",
            subtype=subtype,
            filename=attach_name,
        )
        s.send_message(msg)
        _record_sent_hash(db, user_id, final_subj, letter)
        return msg_id
    finally:
        if own_conn:
            try:
                s.quit()
            except Exception:
                pass


def apply_user_jobs_batch(
    db: Session,
    user_id: int,
    profile: UserProfile,
    secrets_dict: dict,
    user_job_ids: list[int],
    ignore_limit: bool = False,
    delay_range: tuple[int, int] | None = None,
    dedupe_domain: bool = True,
    verify_mx: bool = True,
    refresh_content: bool = True,
    max_per_day_override: int | None = None,
    allow_ai: bool = True,
) -> dict:
    excluded_domains = json.loads(profile.excluded_domains_json or "[]")
    gh = json.loads(profile.github_cache_json or "{}")
    sent_hashes = {r[0] for r in db.query(SentHash.hash_val).filter(SentHash.user_id == user_id).all()}

    # Pre-check email credentials (Brevo/Resend HTTPS or SMTP) and resume existence before looping
    if not has_email_delivery_configured(profile, secrets_dict):
        raise RuntimeError("Email sending not configured: save a Brevo/Resend API Key (for Render Free) or Gmail App Password in Settings & Keys.")
    _get_resume_attachment(profile)

    applied_rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status.in_(["applied", "interview", "offer", "rejected"]))
        .all()
    )
    cutoff = utcnow() - timedelta(days=15)
    recent_role_keys = set()
    recent_emails = set()
    for a_uj, a_listing in applied_rows:
        if a_uj.applied_at and a_uj.applied_at < cutoff:
            continue
        em_a = (a_uj.email_override or a_listing.email or "").strip().lower()
        if em_a:
            recent_emails.add(em_a)
        rk = (normalize_company_key(a_listing.company), normalize_role_key(a_listing.title))
        if rk[0] and rk[1]:
            recent_role_keys.add(rk)

    max_per_day = max_per_day_override if max_per_day_override is not None else (profile.max_per_day or 25)
    sent, skipped, errors = [], [], []
    smtp_conn = None
    transport = _resolve_email_transport(profile, secrets_dict)
    try:
        for idx, ujid in enumerate(user_job_ids):
            row = (
                db.query(UserJob, JobListing)
                .join(JobListing, UserJob.job_id == JobListing.id)
                .filter(UserJob.id == ujid, UserJob.user_id == user_id)
                .first()
            )
            if not row:
                skipped.append({"id": ujid, "reason": "not found"})
                continue
            uj, listing = row
            if uj.status == "applied":
                skipped.append({"id": ujid, "reason": "already applied"})
                continue
            if uj.status == "bounced":
                skipped.append({"id": ujid, "reason": "quarantined bounce"})
                continue
            email_addr = (uj.email_override or listing.email or "").strip()
            if not email_addr:
                skipped.append({"id": ujid, "reason": "no HR email (apply via URL)"})
                continue
            ok_mx, mx_reason = verify_email_deliverability(db, user_id, email_addr, excluded_domains=excluded_domains, check_mx=verify_mx)
            if not ok_mx:
                uj.status = "bounced"
                uj.notes = ((uj.notes or "") + f" [MX-Guard: {mx_reason}]").strip()
                safe_commit(db)
                skipped.append({"id": ujid, "reason": f"MX-Guard: {mx_reason}"})
                continue
            rk = (normalize_company_key(listing.company), normalize_role_key(listing.title))
            em_low = email_addr.lower()
            if dedupe_domain and ((rk[0] and rk[1] and rk in recent_role_keys) or em_low in recent_emails):
                uj.status = "skip"
                uj.notes = ((uj.notes or "") + " [Auto-Skipped: already applied to this role/email within 15 days]").strip()
                safe_commit(db)
                skipped.append({"id": ujid, "reason": "already applied to this role/email within 15 days"})
                continue
            if not ignore_limit and applied_today_count(db, user_id) >= max_per_day:
                errors.append({"id": ujid, "error": f"Daily limit reached ({max_per_day}/day)."})
                break

            matched = json.loads(uj.matched_skills_json or "[]")
            if refresh_content or not uj.cover_letter:
                letter, subj, fit_reason = generate_cover_letter(
                    profile, secrets_dict,
                    {"id": uj.id, "title": listing.title, "company": listing.company, "location": listing.location, "description": listing.description, "exp_label": uj.exp_label},
                    matched, gh, sent_hashes=sent_hashes, fresh=True, use_ai=allow_ai,
                )
                uj.cover_letter = letter
                uj.email_subject = uj.email_subject or subj
                uj.fit_reason = fit_reason or uj.fit_reason
            else:
                letter = uj.cover_letter

            try:
                if transport == "smtp":
                    if smtp_conn is None:
                        smtp_conn = _smtp_connect_and_login(profile, secrets_dict)
                    try:
                        msg_id = send_user_email(db, user_id, profile, secrets_dict, email_addr, listing.title, letter, subject=uj.email_subject, smtp_conn=smtp_conn)
                    except smtplib.SMTPServerDisconnected:
                        smtp_conn = _smtp_connect_and_login(profile, secrets_dict)
                        msg_id = send_user_email(db, user_id, profile, secrets_dict, email_addr, listing.title, letter, subject=uj.email_subject, smtp_conn=smtp_conn)
                else:
                    msg_id = send_user_email(db, user_id, profile, secrets_dict, email_addr, listing.title, letter, subject=uj.email_subject)
                uj.status = "applied"
                uj.applied_at = utcnow()
                uj.message_id = msg_id
                safe_commit(db)
                recent_emails.add(em_low)
                if rk[0] and rk[1]:
                    recent_role_keys.add(rk)
                sent.append({"id": ujid, "title": listing.title, "company": listing.company, "email": email_addr})
                if idx < len(user_job_ids) - 1:
                    if delay_range and delay_range[1] > 0:
                        time.sleep(random.uniform(delay_range[0], delay_range[1]))
                    else:
                        time.sleep(0.4)
            except smtplib.SMTPRecipientsRefused as e:
                quarantine_email(db, user_id, email_addr, reason=str(e))
                uj.status = "bounced"
                uj.notes = f"SMTP rejected: {e}"
                safe_commit(db)
                errors.append({"id": ujid, "error": f"Rejected & quarantined {email_addr}: {e}"})
            except Exception as e:
                errors.append({"id": ujid, "error": str(e)})
                break
    finally:
        if smtp_conn is not None:
            try:
                smtp_conn[0].quit()
            except Exception:
                pass
    return {"sent": sent, "skipped": skipped, "errors": errors}


def audit_user_mx_queue(db: Session, user_id: int, profile: UserProfile) -> dict:
    excluded = json.loads(profile.excluded_domains_json or "[]")
    rows = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status == "new")
        .all()
    )
    checked, valid, quarantined = 0, 0, []
    for uj, listing in rows:
        email_addr = (uj.email_override or listing.email or "").strip()
        if not email_addr:
            continue
        checked += 1
        ok, reason = verify_email_deliverability(db, user_id, email_addr, excluded_domains=excluded, check_mx=True)
        if ok:
            valid += 1
        else:
            uj.status = "bounced"
            uj.notes = f"MX-Guard: {reason}"
            quarantined.append({"id": uj.id, "company": listing.company, "email": email_addr, "reason": reason})
    safe_commit(db)
    return {"checked": checked, "valid": valid, "quarantined": len(quarantined), "items": quarantined}


def _decode_mime(val: str) -> str:
    if not val:
        return ""
    parts = []
    for chunk, enc in decode_header(val):
        parts.append(chunk.decode(enc or "utf-8", "replace") if isinstance(chunk, bytes) else chunk)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _extract_email_body(msg) -> str:
    plain, html_parts = [], []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_maintype() == "multipart":
            continue
        if part.get("Content-Disposition", "").lower().startswith("attachment"):
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", "replace")
        if part.get_content_type() == "text/plain":
            plain.append(text)
        elif part.get_content_type() == "text/html":
            html_parts.append(strip_html(text))
    return re.sub(r"\s+", " ", "\n".join(plain) if plain else "\n".join(html_parts)).strip()


def check_user_replies(db: Session, user_id: int, profile: UserProfile, secrets_dict: dict, days: int = 30) -> dict:
    user = (profile.smtp_user or profile.contact_email or "").strip()
    pwd = (secrets_dict.get("smtp_password") or "").replace(" ", "").strip()
    if not (user and pwd):
        raise RuntimeError("SMTP/IMAP credentials missing: set your Email & App Password in Settings & Keys.")
    smtp_host = profile.smtp_host or "smtp.gmail.com"
    imap_host = profile.imap_host or ("imap.gmail.com" if "gmail" in smtp_host else smtp_host.replace("smtp.", "imap.", 1))
    imap_port = int(profile.imap_port or 993)

    tracked = (
        db.query(UserJob, JobListing)
        .join(JobListing, UserJob.job_id == JobListing.id)
        .filter(UserJob.user_id == user_id, UserJob.status.in_(["applied", "interview", "rejected", "offer", "bounced"]))
        .all()
    )
    if not tracked:
        return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "matches": []}

    dates = [uj.applied_at.date() for uj, _ in tracked if uj.applied_at]
    since_date = (min(dates) - timedelta(days=1)) if dates else (date.today() - timedelta(days=days))
    since_str = since_date.strftime("%d-%b-%Y")

    matches, new_replies, bounces, checked = [], 0, 0, 0
    with imaplib.IMAP4_SSL(imap_host, imap_port) as mail:
        mail.login(user, pwd)
        mail.select("INBOX", readonly=True)
        status, data = mail.search(None, f'(SINCE "{since_str}")')
        if status != "OK" or not data or not data[0]:
            return {"checked": 0, "matched": 0, "new_replies": 0, "bounces": 0, "matches": []}
        for num in data[0].split()[-250:]:
            st, msg_data = mail.fetch(num, "(BODY.PEEK[])")
            if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            checked += 1
            msg = email_pkg.message_from_bytes(msg_data[0][1])
            _, sender_email = parseaddr(msg.get("From", ""))
            if sender_email.lower() == user.lower():
                continue
            _, reply_to_email = parseaddr(msg.get("Reply-To", ""))
            subject = _decode_mime(msg.get("Subject", ""))
            from_display = _decode_mime(msg.get("From", ""))
            date_hdr = msg.get("Date", "")
            try:
                dt_iso = parsedate_to_datetime(date_hdr).isoformat(timespec="seconds") if date_hdr else ""
            except Exception:
                dt_iso = date_hdr
            body = _extract_email_body(msg)
            sender_low = sender_email.lower()
            reply_low = reply_to_email.lower()
            sender_dom = sender_low.split("@")[-1] if "@" in sender_low else ""
            reply_dom = reply_low.split("@")[-1] if "@" in reply_low else ""
            subj_low = subject.lower()
            refs = f"{msg.get('In-Reply-To', '')} {msg.get('References', '')}".lower()
            body_low = body.lower()
            is_bounce = any(k in sender_low for k in ("mailer-daemon", "postmaster")) or "delivery status notification" in subj_low

            best, best_score = None, 0
            for uj, listing in tracked:
                sc = 0
                j_email = (uj.email_override or listing.email or "").strip().lower()
                j_dom = j_email.split("@")[-1] if "@" in j_email else ""
                j_mid = (uj.message_id or "").strip().lower()
                j_title = (listing.title or "").strip().lower()
                j_comp = (listing.company or "").strip().lower()
                if j_mid and j_mid in refs:
                    sc += 100
                if j_email and (sender_low == j_email or reply_low == j_email):
                    sc += 50
                elif j_dom and j_dom not in _FREEMAIL_DOMAINS and j_dom in (sender_dom, reply_dom):
                    sc += 30
                elif is_bounce and j_email and j_email in body_low:
                    sc += 45
                if j_title and len(j_title) >= 6 and (j_title in subj_low or j_title in body_low[:800]):
                    sc += 25
                elif j_comp:
                    cw = next((w for w in re.findall(r"[a-z0-9]{4,}", j_comp) if w not in ("pvt", "ltd", "private", "limited", "solutions", "technologies", "software")), "")
                    if cw and (cw in subj_low or cw in body_low[:1000]):
                        sc += 25 if cw in subj_low else 15
                if sc >= 25 and sc > best_score:
                    best_score = sc
                    best = (uj, listing)
            if not best:
                continue
            uj, listing = best
            subj_saved = f"[Delivery Notice] {subject}" if is_bounce and not subject.startswith("[Delivery") else subject
            snippet = body[:500]
            was_empty = uj.replied_at is None
            if is_bounce:
                quarantine_email(db, user_id, uj.email_override or listing.email, reason=subject)
                if uj.status != "bounced":
                    uj.status = "bounced"
                    bounces += 1
            if uj.reply_date != dt_iso or uj.reply_subject != subj_saved:
                uj.reply_from = from_display or sender_email
                uj.reply_subject = subj_saved
                uj.reply_date = dt_iso
                uj.reply_snippet = snippet
                uj.replied_at = utcnow()
                if was_empty and not is_bounce:
                    new_replies += 1
            matches.append({
                "job_id": uj.id, "title": listing.title, "company": listing.company,
                "from": uj.reply_from, "subject": subj_saved, "date": dt_iso,
                "is_bounce": is_bounce, "snippet": snippet[:180],
            })
    safe_commit(db)
    return {"checked": checked, "matched": len(matches), "new_replies": new_replies, "bounces": bounces, "matches": matches}
