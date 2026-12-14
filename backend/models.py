import json
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from backend.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


DEFAULT_SEARCH_TITLES = [
    "software engineer",
    "software developer",
    "full stack developer",
    "backend developer",
    "frontend developer",
    "python developer",
    "react developer",
    "junior developer",
    "intern",
]

DEFAULT_SEARCH_EXCLUDE = [
    "director",
    "principal",
    "staff engineer",
    "unpaid",
    "sales",
    "marketing",
    "recruiter",
    "counsellor",
    "telecaller",
    "accountant",
    "business development",
    "account executive",
    "people partner",
    "dental",
    "doctor",
    "hr ",
    "seo",
]

DEFAULT_SEARCH_LOCATIONS = []

DEFAULT_ENABLED_SOURCES = [
    "remotive",
    "remoteok",
    "arbeitnow",
    "jobicy",
    "weworkremotely",
    "himalayas",
    "workingnomads",
    "hn_hiring",
    "greenhouse",
    "lever",
    "ashby",
    "smartrecruiters",
    "workday",
    "infopark",
    "technopark",
    "cyberpark",
    "company_careers",
    "adzuna",
    "jsearch",
    "jooble",
    "linkedin",
]

DEFAULT_ATS_BOARDS = {
    "greenhouse": ["gitlab", "stripe", "figma", "postman", "databricks", "cloudflare", "datadog", "airbnb", "discord"],
    "lever": ["spotify", "palantir"],
    "ashby": ["linear", "ramp"],
    "smartrecruiters": ["BoschGroup", "ServiceNow"],
    "workday": [
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite",
        "https://adobe.wd5.myworkdayjobs.com/external_experienced",
        "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site",
        "https://cisco.wd5.myworkdayjobs.com/Cisco_Careers",
        "https://intel.wd1.myworkdayjobs.com/External",
        "https://mastercard.wd1.myworkdayjobs.com/CorporateCareers",
    ],
}

DEFAULT_ATS_DEFAULTS = {
    "work_authorized_countries": ["India"],
    "requires_sponsorship": True,
    "experience_years": "1",
    "notice_period": "Immediate",
    "willing_to_relocate": True,
    "remote_ready": True,
    "expected_salary": "",
    "decline_eeo": True,
    "privacy_consent": True,
}


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    full_name = Column(String(150), nullable=False)
    plan = Column(String(20), default="free", nullable=False)
    premium_expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    admin_note = Column(Text, default="", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    profile = relationship("UserProfile", back_populates="user", uselist=False, cascade="all, delete-orphan")
    secrets = relationship("UserSecrets", back_populates="user", uselist=False, cascade="all, delete-orphan")
    autopilot = relationship("UserAutopilotState", back_populates="user", uselist=False, cascade="all, delete-orphan")
    sessions = relationship("UserSession", back_populates="user", cascade="all, delete-orphan")
    user_jobs = relationship("UserJob", back_populates="user", cascade="all, delete-orphan")
    dismissed_jobs = relationship("UserDismissedJob", back_populates="user", cascade="all, delete-orphan")
    feedbacks = relationship("Feedback", back_populates="user", cascade="all, delete-orphan")


class UserSession(Base):
    __tablename__ = "user_sessions"

    id = Column(Integer, primary_key=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    user = relationship("User", back_populates="sessions")


class UserProfile(Base):
    __tablename__ = "user_profiles"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    full_name = Column(String(150), default="", nullable=False)
    contact_email = Column(String(255), default="", nullable=False)
    phone = Column(String(60), default="", nullable=False)
    location = Column(String(150), default="", nullable=False)
    headline = Column(String(200), default="", nullable=False)
    summary = Column(Text, default="", nullable=False)
    availability_note = Column(String(300), default="", nullable=False)

    github_user = Column(String(120), default="", nullable=False)
    github_cache_json = Column(Text, default='{"username":"","skills":[],"projects":[]}', nullable=False)
    links_json = Column(Text, default="[]", nullable=False)
    custom_skills_json = Column(Text, default="[]", nullable=False)

    resume_filename = Column(String(255), default="", nullable=False)
    resume_path = Column(String(500), default="", nullable=False)
    resume_blob = Column(LargeBinary, nullable=True)
    resume_text = Column(Text, default="", nullable=False)
    resume_skills_json = Column(Text, default="[]", nullable=False)
    resume_draft_json = Column(Text, default="", nullable=False)

    search_titles_json = Column(Text, default=lambda: json.dumps(DEFAULT_SEARCH_TITLES), nullable=False)
    search_exclude_json = Column(Text, default=lambda: json.dumps(DEFAULT_SEARCH_EXCLUDE), nullable=False)
    search_locations_json = Column(Text, default=lambda: json.dumps(DEFAULT_SEARCH_LOCATIONS), nullable=False)
    min_score = Column(Integer, default=20, nullable=False)
    max_experience_years = Column(Integer, default=3, nullable=False)

    enabled_sources_json = Column(Text, default=lambda: json.dumps(DEFAULT_ENABLED_SOURCES), nullable=False)
    ats_boards_json = Column(Text, default=lambda: json.dumps(DEFAULT_ATS_BOARDS), nullable=False)
    adzuna_country = Column(String(16), default="in", nullable=False)
    adzuna_where = Column(String(120), default="", nullable=False)

    max_per_day = Column(Integer, default=25, nullable=False)
    email_provider = Column(String(30), default="auto", nullable=False)
    attach_cover_letter_pdf = Column(Boolean, default=True, nullable=False)
    tailor_resume_per_job = Column(Boolean, default=True, nullable=False)
    smtp_host = Column(String(150), default="smtp.gmail.com", nullable=False)
    smtp_port = Column(Integer, default=465, nullable=False)
    smtp_user = Column(String(255), default="", nullable=False)
    imap_host = Column(String(150), default="", nullable=False)
    imap_port = Column(Integer, default=993, nullable=False)

    ai_provider = Column(String(30), default="auto", nullable=False)
    gemini_model = Column(String(80), default="gemini-flash-lite-latest", nullable=False)
    claude_model = Column(String(80), default="claude-sonnet-5-5", nullable=False)

    verify_mx = Column(Boolean, default=True, nullable=False)
    dedupe_domain = Column(Boolean, default=True, nullable=False)
    excluded_domains_json = Column(Text, default="[]", nullable=False)
    ats_defaults_json = Column(Text, default=lambda: json.dumps(DEFAULT_ATS_DEFAULTS), nullable=False)
    autopilot_interval_min = Column(Integer, default=30, nullable=False)
    autopilot_max_per_cycle = Column(Integer, default=3, nullable=False)

    onboarding_completed = Column(Boolean, default=False, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    user = relationship("User", back_populates="profile")


class UserSecrets(Base):
    __tablename__ = "user_secrets"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    smtp_password_enc = Column(Text, default="", nullable=False)
    gmail_bridge_url_enc = Column(Text, default="", nullable=False)
    brevo_api_key_enc = Column(Text, default="", nullable=False)
    resend_api_key_enc = Column(Text, default="", nullable=False)
    gemini_api_key_enc = Column(Text, default="", nullable=False)
    anthropic_api_key_enc = Column(Text, default="", nullable=False)
    adzuna_app_id_enc = Column(Text, default="", nullable=False)
    adzuna_app_key_enc = Column(Text, default="", nullable=False)
    jsearch_api_key_enc = Column(Text, default="", nullable=False)
    jooble_api_key_enc = Column(Text, default="", nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    user = relationship("User", back_populates="secrets")


class JobListing(Base):
    __tablename__ = "job_listings"
    __table_args__ = (UniqueConstraint("source", "ext_id", name="uq_source_ext_id"),)

    id = Column(Integer, primary_key=True, index=True)
    source = Column(String(50), nullable=False, index=True)
    ext_id = Column(String(255), nullable=False)
    title = Column(String(300), nullable=False)
    company = Column(String(200), default="", nullable=False)
    location = Column(String(250), default="", nullable=False)
    url = Column(Text, default="", nullable=False)
    apply_url = Column(Text, default="", nullable=False)
    description = Column(Text, default="", nullable=False)
    posted = Column(String(100), default="", nullable=False)
    email = Column(String(255), default="", nullable=False)
    exp_label = Column(String(80), default="", nullable=False)
    fetched_at = Column(DateTime, default=utcnow, nullable=False)

    user_jobs = relationship("UserJob", back_populates="listing", cascade="all, delete-orphan")
    dismissed_by = relationship("UserDismissedJob", back_populates="listing", cascade="all, delete-orphan")


class UserJob(Base):
    __tablename__ = "user_jobs"
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_user_job"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id = Column(Integer, ForeignKey("job_listings.id", ondelete="CASCADE"), nullable=False, index=True)
    score = Column(Float, default=0.0, nullable=False)
    matched_skills_json = Column(Text, default="[]", nullable=False)
    exp_label = Column(String(80), default="", nullable=False)
    fit_reason = Column(Text, default="", nullable=False)
    status = Column(String(30), default="new", nullable=False, index=True)
    email_override = Column(String(255), default="", nullable=False)
    email_subject = Column(String(300), default="", nullable=False)
    cover_letter = Column(Text, default="", nullable=False)
    notes = Column(Text, default="", nullable=False)
    workweek_override = Column(String(20), default="auto", nullable=False)
    applied_at = Column(DateTime, nullable=True)
    follow_up_at = Column(DateTime, nullable=True)
    message_id = Column(String(255), default="", nullable=False)
    reply_from = Column(String(255), default="", nullable=False)
    reply_subject = Column(String(300), default="", nullable=False)
    reply_date = Column(String(100), default="", nullable=False)
    reply_snippet = Column(Text, default="", nullable=False)
    reply_kind = Column(String(20), default="", nullable=False)
    replied_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    user = relationship("User", back_populates="user_jobs")
    listing = relationship("JobListing", back_populates="user_jobs")


class UserAutopilotState(Base):
    __tablename__ = "user_autopilot_states"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    interval_min = Column(Integer, default=5, nullable=False)
    max_per_cycle = Column(Integer, default=0, nullable=False)
    regions_json = Column(Text, default="[]", nullable=False)
    role = Column(String(100), default="", nullable=False)
    weekend_policy = Column(String(20), default="smart", nullable=False)
    enabled = Column(Boolean, default=False, nullable=False)
    last_run = Column(String(40), default="", nullable=False)
    next_run = Column(String(40), default="", nullable=False)
    last_recheck_at = Column(String(40), default="", nullable=False)
    imap_uid_validity = Column(String(32), default="", nullable=False)
    last_reply_uid = Column(Integer, default=0, nullable=False)
    last_reply_checked_at = Column(String(40), default="", nullable=False)
    sent_uid_validity = Column(String(32), default="", nullable=False)
    last_sent_uid = Column(Integer, default=0, nullable=False)
    last_sent_synced_at = Column(String(40), default="", nullable=False)
    last_stats_json = Column(Text, default="{}", nullable=False)
    logs_json = Column(Text, default="[]", nullable=False)

    user = relationship("User", back_populates="autopilot")


class BouncedEmail(Base):
    __tablename__ = "bounced_emails"
    __table_args__ = (UniqueConstraint("user_id", "email", name="uq_user_bounced_email"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    email = Column(String(255), nullable=False)
    reason = Column(String(255), default="", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class UserDismissedJob(Base):
    """Stores jobs discarded after recheck so unchanged junk doesn't return while apply-able updates re-enter."""
    __tablename__ = "user_dismissed_jobs"
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_user_dismissed_job"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    job_id = Column(Integer, ForeignKey("job_listings.id", ondelete="CASCADE"), nullable=False, index=True)
    reason = Column(String(200), default="", nullable=False)
    email_snap = Column(String(255), default="", nullable=False)
    apply_url_snap = Column(Text, default="", nullable=False)
    profile_sig = Column(String(64), default="", nullable=False)
    dismissed_at = Column(DateTime, default=utcnow, nullable=False)

    user = relationship("User", back_populates="dismissed_jobs")
    listing = relationship("JobListing", back_populates="dismissed_by")


class SentHash(Base):
    __tablename__ = "sent_hashes"
    __table_args__ = (UniqueConstraint("user_id", "hash_val", name="uq_user_sent_hash"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    hash_val = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class SentRecipient(Base):
    """Compact lifetime record of emails/roles already contacted (local sync, Sent Mail, or PingHR dispatch)."""
    __tablename__ = "sent_recipients"
    __table_args__ = (UniqueConstraint("user_id", "dedupe_key", name="uq_user_sent_recipient"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    dedupe_key = Column(String(255), nullable=False)
    email = Column(String(255), default="", nullable=False)
    job_key = Column(String(255), default="", nullable=False)
    company_key = Column(String(120), default="", nullable=False)
    role_key = Column(String(120), default="", nullable=False)
    company = Column(String(160), default="", nullable=False)
    title = Column(String(200), default="", nullable=False)
    source_tag = Column(String(40), default="direct_send", nullable=False)
    sent_at = Column(DateTime, default=utcnow, nullable=False)


class Feedback(Base):
    __tablename__ = "feedbacks"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    category = Column(String(40), default="general", nullable=False)
    rating = Column(Integer, default=5, nullable=False)
    subject = Column(String(200), default="", nullable=False)
    message = Column(Text, nullable=False)
    status = Column(String(30), default="new", nullable=False, index=True)
    admin_reply = Column(Text, default="", nullable=False)
    replied_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    user = relationship("User", back_populates="feedbacks")
