import threading
import time
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import declarative_base, sessionmaker

from backend.config import DATABASE_URL

is_sqlite = DATABASE_URL.startswith("sqlite")
connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {"connect_timeout": 12}
db_write_lock = threading.RLock()

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
    **({} if is_sqlite else {"pool_recycle": 240}),
)

if is_sqlite:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()


def safe_commit(db, retries: int = 4):
    with db_write_lock:
        for attempt in range(retries):
            try:
                db.commit()
                return
            except OperationalError as e:
                if "locked" in str(e).lower() and attempt < retries - 1:
                    time.sleep(0.25 * (attempt + 1))
                    continue
                raise

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    import json
    import backend.models  # noqa: F401
    from sqlalchemy import inspect, text

    for attempt in range(4):
        try:
            _run_init_db_once(json, backend.models, inspect, text)
            return
        except OperationalError:
            engine.dispose()
            if attempt >= 3:
                raise
            time.sleep(1.5 * (attempt + 1))


def _run_init_db_once(json, models_mod, inspect, text):
    Base.metadata.create_all(bind=engine)
    inspector = inspect(engine)
    dt_col = "DATETIME" if is_sqlite else "TIMESTAMP"
    bool_true = "1" if is_sqlite else "TRUE"
    blob_col = "BLOB" if is_sqlite else "BYTEA"
    if "user_profiles" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("user_profiles")}
        if "ats_boards_json" not in cols:
            default_json = json.dumps(models_mod.DEFAULT_ATS_BOARDS)
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE user_profiles ADD COLUMN ats_boards_json TEXT NOT NULL DEFAULT '{}'"))
                conn.execute(
                    text("UPDATE user_profiles SET ats_boards_json = :val WHERE ats_boards_json = '{}'"),
                    {"val": default_json},
                )
        if "resume_blob" not in cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE user_profiles ADD COLUMN resume_blob {blob_col} NULL"))
        if "email_provider" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE user_profiles ADD COLUMN email_provider VARCHAR(30) NOT NULL DEFAULT 'auto'"))
        if "attach_cover_letter_pdf" not in cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE user_profiles ADD COLUMN attach_cover_letter_pdf BOOLEAN NOT NULL DEFAULT {bool_true}"))
        if "tailor_resume_per_job" not in cols:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE user_profiles ADD COLUMN tailor_resume_per_job BOOLEAN NOT NULL DEFAULT {bool_true}"))
        if "resume_draft_json" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE user_profiles ADD COLUMN resume_draft_json TEXT NOT NULL DEFAULT ''"))
        if "ats_defaults_json" not in cols:
            default_ats_json = json.dumps(models_mod.DEFAULT_ATS_DEFAULTS)
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE user_profiles ADD COLUMN ats_defaults_json TEXT NOT NULL DEFAULT '{}'"))
                conn.execute(
                    text("UPDATE user_profiles SET ats_defaults_json = :val WHERE ats_defaults_json = '{}'"),
                    {"val": default_ats_json},
                )
    if "job_listings" in inspector.get_table_names():
        lcols = {c["name"] for c in inspector.get_columns("job_listings")}
        missing_lcols = [c for c in ("apply_url", "owner_user_id") if c not in lcols]
        if missing_lcols:
            with engine.begin() as conn:
                if "apply_url" in missing_lcols:
                    conn.execute(text("ALTER TABLE job_listings ADD COLUMN apply_url TEXT NOT NULL DEFAULT ''"))
                if "owner_user_id" in missing_lcols:
                    conn.execute(text("ALTER TABLE job_listings ADD COLUMN owner_user_id INTEGER NULL"))
    if "user_secrets" in inspector.get_table_names():
        scols = {c["name"] for c in inspector.get_columns("user_secrets")}
        missing_scols = [
            col for col in (
                "jsearch_api_key_enc", "jooble_api_key_enc", "brevo_api_key_enc",
                "resend_api_key_enc", "gmail_bridge_url_enc", "gmail_oauth_json_enc",
            )
            if col not in scols
        ]
        if missing_scols:
            with engine.begin() as conn:
                for col in missing_scols:
                    conn.execute(text(f"ALTER TABLE user_secrets ADD COLUMN {col} TEXT NOT NULL DEFAULT ''"))
    if "users" in inspector.get_table_names():
        ucols = {c["name"] for c in inspector.get_columns("users")}
        with engine.begin() as conn:
            if "plan" not in ucols:
                conn.execute(text("ALTER TABLE users ADD COLUMN plan VARCHAR(20) NOT NULL DEFAULT 'free'"))
            if "premium_expires_at" not in ucols:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN premium_expires_at {dt_col} NULL"))
            if "is_active" not in ucols:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT {bool_true}"))
            if "admin_note" not in ucols:
                conn.execute(text("ALTER TABLE users ADD COLUMN admin_note TEXT NOT NULL DEFAULT ''"))
    if "user_jobs" in inspector.get_table_names():
        jcols = {c["name"] for c in inspector.get_columns("user_jobs")}
        with engine.begin() as conn:
            if "workweek_override" not in jcols:
                conn.execute(text("ALTER TABLE user_jobs ADD COLUMN workweek_override VARCHAR(20) NOT NULL DEFAULT 'auto'"))
            if "follow_up_at" not in jcols:
                conn.execute(text(f"ALTER TABLE user_jobs ADD COLUMN follow_up_at {dt_col} NULL"))
            if "reply_kind" not in jcols:
                conn.execute(text("ALTER TABLE user_jobs ADD COLUMN reply_kind VARCHAR(20) NOT NULL DEFAULT ''"))
    if "user_autopilot_states" in inspector.get_table_names():
        acols = {c["name"] for c in inspector.get_columns("user_autopilot_states")}
        bool_false = "0" if is_sqlite else "FALSE"
        missing_acols = [c for c in ("last_sent_synced_at", "staged_manual_job_id") if c not in acols]
        if "weekend_policy" not in acols or "enabled" not in acols or "last_recheck_at" not in acols or "imap_uid_validity" not in acols or "last_reply_uid" not in acols or "last_reply_checked_at" not in acols or "sent_uid_validity" not in acols or "last_sent_uid" not in acols or missing_acols:
            with engine.begin() as conn:
                if "weekend_policy" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN weekend_policy VARCHAR(20) NOT NULL DEFAULT 'smart'"))
                if "enabled" not in acols:
                    conn.execute(text(f"ALTER TABLE user_autopilot_states ADD COLUMN enabled BOOLEAN NOT NULL DEFAULT {bool_false}"))
                if "last_recheck_at" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN last_recheck_at VARCHAR(40) NOT NULL DEFAULT ''"))
                if "imap_uid_validity" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN imap_uid_validity VARCHAR(32) NOT NULL DEFAULT ''"))
                if "last_reply_uid" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN last_reply_uid INTEGER NOT NULL DEFAULT 0"))
                if "last_reply_checked_at" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN last_reply_checked_at VARCHAR(40) NOT NULL DEFAULT ''"))
                if "sent_uid_validity" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN sent_uid_validity VARCHAR(32) NOT NULL DEFAULT ''"))
                if "last_sent_uid" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN last_sent_uid INTEGER NOT NULL DEFAULT 0"))
                if "last_sent_synced_at" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN last_sent_synced_at VARCHAR(40) NOT NULL DEFAULT ''"))
                if "staged_manual_job_id" not in acols:
                    conn.execute(text("ALTER TABLE user_autopilot_states ADD COLUMN staged_manual_job_id INTEGER NULL"))
    if "sent_recipients" in inspector.get_table_names():
        srcols = {c["name"] for c in inspector.get_columns("sent_recipients")}
        if "job_key" not in srcols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE sent_recipients ADD COLUMN job_key VARCHAR(255) NOT NULL DEFAULT ''"))
