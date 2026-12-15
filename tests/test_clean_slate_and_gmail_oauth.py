"""Targeted verification for clean-slate onboarding, resume extraction, career-site isolation, and Gmail OAuth REST API."""
import base64
from contextlib import ExitStack
import http.cookiejar
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class ApiClient:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.cj),
        )

    def req(self, method: str, path: str, body=None, headers: dict | None = None):
        req_headers = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        r = urllib.request.Request(self.base_url + path, data=data, method=method, headers=req_headers)
        try:
            with self.opener.open(r, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"detail": raw}

    def upload(self, path: str, field: str, filename: str, content: bytes):
        boundary = "----PingHRTestBoundary7e91"
        payload = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            "Content-Type: text/plain\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
        r = urllib.request.Request(
            self.base_url + path,
            data=payload,
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        try:
            with self.opener.open(r, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, {"detail": e.read().decode("utf-8", "replace")}


def _test_unit_isolation_and_gmail_oauth(tmp_dir: Path):
    os.environ["JOBPILOT_DATA_DIR"] = str(tmp_dir / "unit_data")
    os.environ["GOOGLE_CLIENT_ID"] = "test-google-client-id"
    os.environ["GOOGLE_CLIENT_SECRET"] = "test-google-client-secret"

    from backend.database import SessionLocal, init_db
    from backend.models import JobListing, SentRecipient, User, UserJob, UserProfile, UserSecrets
    from backend.security import encrypt_secret
    from backend.services.outreach import (
        _resolve_email_transport,
        check_user_replies,
        has_email_delivery_configured,
        has_inbox_monitoring_configured,
        send_user_email,
        sync_user_sent_mail,
        test_user_smtp,
    )
    from backend.services.scraper import DEFAULT_CAREER_SITES, VERIFIED_PARTNER_DIRECTORY, _upsert_listings_batch, fetch_and_score_for_user

    assert DEFAULT_CAREER_SITES == [], f"Expected empty DEFAULT_CAREER_SITES, got {DEFAULT_CAREER_SITES}"
    assert VERIFIED_PARTNER_DIRECTORY, "VERIFIED_PARTNER_DIRECTORY should not be empty"
    assert all("odoo" not in p["title"].lower() for p in VERIFIED_PARTNER_DIRECTORY), "Partner directory still Odoo-biased"

    init_db()
    db = SessionLocal()
    try:
        u1 = User(email="u1@example.com", password_hash="x", full_name="User One")
        u2 = User(email="u2@example.com", password_hash="y", full_name="User Two")
        db.add_all([u1, u2])
        db.commit()
        db.refresh(u1)
        db.refresh(u2)

        p1 = UserProfile(user_id=u1.id, full_name="User One", contact_email="u1@example.com", custom_skills_json='["python","fastapi"]')
        p2 = UserProfile(
            user_id=u2.id,
            full_name="User Two",
            contact_email="u2@example.com",
            custom_skills_json='["python","fastapi"]',
            enabled_sources_json='["remotive","company_careers"]',
        )
        s1 = UserSecrets(user_id=u1.id)
        s2 = UserSecrets(
            user_id=u2.id,
            gmail_oauth_json_enc=encrypt_secret(json.dumps({
                "access_token": "tok-initial",
                "refresh_token": "ref-123",
                "expires_at": time.time() + 3600,
                "email": "u2.gmail@gmail.com",
            })),
        )
        db.add_all([p1, p2, s1, s2])
        db.commit()

        # Simulate legacy owner_user_id=None company_careers row + User 1 owned row
        legacy_row = JobListing(
            owner_user_id=None,
            source="company_careers",
            ext_id="legacy-citrus-1",
            title="Python Developer",
            company="Legacy Citrus",
            location="Kochi",
            url="https://legacy.example/jobs/1",
            description="Python FastAPI SQL",
        )
        db.add(legacy_row)
        seen = set()
        _upsert_listings_batch(
            db,
            [{
                "source": "company_careers",
                "ext_id": f"u{u1.id}-career-abc",
                "title": "Python FastAPI Engineer",
                "company": "Private Co A",
                "location": "Remote",
                "url": "https://private-a.example/jobs/1",
                "description": "Python FastAPI Docker PostgreSQL",
            }],
            "company_careers",
            seen,
            owner_user_id=u1.id,
        )
        db.commit()

        # User 2 runs fetch from cache -> MUST NOT see User 1's or legacy NULL company_careers rows
        res_u2 = fetch_and_score_for_user(db, u2.id, p2, {}, use_cache_only=True)
        u2_companies = [
            db.query(JobListing).filter(JobListing.id == uj.job_id).first().company
            for uj in db.query(UserJob).filter(UserJob.user_id == u2.id).all()
        ]
        assert "Private Co A" not in u2_companies and "Legacy Citrus" not in u2_companies, f"Leak into U2: {u2_companies} ({res_u2})"

        # User 2 upserts their own company_careers row with same career URL digest but owner_user_id=u2.id -> MUST be visible ONLY to U2
        _upsert_listings_batch(
            db,
            [{
                "source": "company_careers",
                "ext_id": f"u{u2.id}-career-abc",
                "title": "Python FastAPI Engineer",
                "company": "Private Co B",
                "location": "Remote",
                "url": "https://private-a.example/jobs/1",
                "description": "Python FastAPI Docker PostgreSQL",
            }],
            "company_careers",
            set(),
            owner_user_id=u2.id,
        )
        db.commit()
        fetch_and_score_for_user(db, u2.id, p2, {}, use_cache_only=True)
        u2_companies = [
            db.query(JobListing).filter(JobListing.id == uj.job_id).first().company
            for uj in db.query(UserJob).filter(UserJob.user_id == u2.id).all()
        ]
        assert "Private Co B" in u2_companies and "Private Co A" not in u2_companies, u2_companies

        # Gmail OAuth transport, send, reply detection, and sent-mail sync mocks
        sd2 = {
            "gmail_oauth_json": json.dumps({
                "access_token": "tok-initial",
                "refresh_token": "ref-123",
                "expires_at": time.time() + 3600,
                "email": "u2.gmail@gmail.com",
            })
        }
        assert has_email_delivery_configured(p2, sd2) is True
        assert has_inbox_monitoring_configured(p2, sd2) is True
        assert _resolve_email_transport(p2, sd2) == "gmail_oauth"

        # Seed resume bytes so send_user_email has an attachment
        p2.resume_filename = "maya_resume.txt"
        p2.resume_text = "Maya Lin Python FastAPI"
        db.commit()

        # Track a job applied via Gmail OAuth
        listing_u2 = db.query(JobListing).filter(JobListing.owner_user_id == u2.id).first()
        uj_u2 = db.query(UserJob).filter(UserJob.user_id == u2.id, UserJob.job_id == listing_u2.id).first()
        uj_u2.email_override = "hiring@private-b.example"
        db.commit()

        class _FakeJsonResp:
            def __init__(self, obj):
                self._raw = json.dumps(obj).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._raw

        sent_payloads = []
        reply_b64 = base64.urlsafe_b64encode(b"Hi User Two, let us schedule an interview call tomorrow.").decode("ascii")

        def _fake_urlopen(req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url.endswith("/profile"):
                return _FakeJsonResp({"emailAddress": "u2.gmail@gmail.com"})
            if url.endswith("/messages/send"):
                sent_payloads.append(json.loads(req.data.decode("utf-8")))
                return _FakeJsonResp({"id": "gmail-msg-1", "threadId": "thr-1"})
            if "messages?q=in%3Ainbox" in url:
                return _FakeJsonResp({"messages": [{"id": "in-1"}]})
            if "/messages/in-1?format=metadata" in url:
                return _FakeJsonResp({
                    "id": "in-1",
                    "snippet": "Let us schedule an interview call",
                    "payload": {"headers": [
                        {"name": "From", "value": "HR Team <hiring@private-b.example>"},
                        {"name": "Subject", "value": "Re: Application for Python FastAPI Engineer"},
                        {"name": "Date", "value": "Mon, 14 Dec 2026 10:00:00 +0000"},
                        {"name": "In-Reply-To", "value": uj_u2.message_id},
                    ]},
                })
            if "/messages/in-1?format=full" in url:
                return _FakeJsonResp({
                    "id": "in-1",
                    "payload": {"mimeType": "text/plain", "body": {"data": reply_b64}},
                })
            if "messages?q=in%3Asent" in url:
                return _FakeJsonResp({"messages": [{"id": "s-1"}]})
            if "/messages/s-1?format=metadata" in url:
                return _FakeJsonResp({
                    "id": "s-1",
                    "snippet": "Please find attached my resume for Backend Role",
                    "payload": {"headers": [
                        {"name": "To", "value": "talent@sentcheck.example"},
                        {"name": "Subject", "value": "Application for Backend Engineer at SentCheck"},
                        {"name": "Date", "value": "Mon, 14 Dec 2026 09:00:00 +0000"},
                        {"name": "Message-Id", "value": "<sent1@mail.gmail.com>"},
                    ]},
                })
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("backend.services.outreach.urllib.request.urlopen", side_effect=_fake_urlopen):
            t_res = test_user_smtp(p2, sd2, db=db, user_id=u2.id)
            assert t_res["provider"] == "gmail_oauth" and t_res["user"] == "u2.gmail@gmail.com", t_res

            msg_id = send_user_email(
                db, u2.id, p2, sd2,
                recipient="hiring@private-b.example",
                job_title=listing_u2.title,
                letter="Hello team, interested in Python role.",
                attach_resume=False,
            )
            assert len(sent_payloads) == 1 and sent_payloads[0].get("raw")
            uj_u2.status = "applied"
            uj_u2.message_id = msg_id
            db.commit()

            rep_res = check_user_replies(db, u2.id, p2, sd2)
            assert rep_res["new_replies"] == 1 and rep_res["matched"] == 1, rep_res
            db.refresh(uj_u2)
            assert uj_u2.status == "interview", f"Expected interview stage, got {uj_u2.status}"

            sync_res = sync_user_sent_mail(db, u2.id, p2, sd2, days=30)
            assert sync_res["mailbox"] == "Gmail OAuth (Sent)" and sync_res["new_sent_recipients"] == 1, sync_res
            sr = db.query(SentRecipient).filter(SentRecipient.user_id == u2.id, SentRecipient.email == "talent@sentcheck.example").first()
            assert sr is not None

        # Verify refresh_token expiry triggers OAuth refresh & persists updated encrypted token
        sd_expired = {
            "gmail_oauth_json": json.dumps({
                "access_token": "stale-token",
                "refresh_token": "ref-123",
                "expires_at": time.time() - 100,
                "email": "u2.gmail@gmail.com",
            })
        }

        def _fake_refresh_urlopen(req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url == "https://oauth2.googleapis.com/token":
                return _FakeJsonResp({"access_token": "fresh-tok-999", "expires_in": 3600})
            if url.endswith("/profile"):
                assert req.get_header("Authorization") == "Bearer fresh-tok-999"
                return _FakeJsonResp({"emailAddress": "u2.gmail@gmail.com"})
            raise AssertionError(f"Unexpected refresh URL: {url}")

        with patch("backend.services.outreach.urllib.request.urlopen", side_effect=_fake_refresh_urlopen):
            t_ref = test_user_smtp(p2, sd_expired, db=db, user_id=u2.id)
            assert t_ref["user"] == "u2.gmail@gmail.com"
            assert json.loads(sd_expired["gmail_oauth_json"])["access_token"] == "fresh-tok-999"

        # Router-level end-to-end OAuth auth-url -> callback -> profile keys -> smtp_ready -> disconnect
        from backend.routers.jobs import list_jobs
        from backend.routers.profile import get_profile, gmail_oauth_auth_url, gmail_oauth_callback, gmail_oauth_disconnect

        u_oauth = User(email="oauth@example.com", password_hash="z", full_name="OAuth Tester")
        db.add(u_oauth)
        db.commit()
        db.refresh(u_oauth)

        fake_req = SimpleNamespace(url=SimpleNamespace(scheme="http", netloc="localhost:5173", hostname="localhost"))
        r_auth = gmail_oauth_auth_url(request=fake_req, origin="http://localhost:5173", current_user=u_oauth)
        assert r_auth["ok"] is True
        auth_url = r_auth["url"]
        parsed_auth = urllib.parse.urlparse(auth_url)
        qs_auth = urllib.parse.parse_qs(parsed_auth.query)
        assert qs_auth["client_id"][0] == "test-google-client-id"
        assert "https://www.googleapis.com/auth/gmail.send" in qs_auth["scope"][0]
        assert "https://www.googleapis.com/auth/gmail.readonly" in qs_auth["scope"][0]
        state_tok = qs_auth["state"][0]

        def _fake_cb_urlopen(req, timeout=20):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if url == "https://oauth2.googleapis.com/token":
                return _FakeJsonResp({"access_token": "cb-access", "refresh_token": "cb-refresh", "expires_in": 3600})
            if url == "https://openidconnect.googleapis.com/v1/userinfo":
                return _FakeJsonResp({"email": "oauth.user@gmail.com"})
            raise AssertionError(f"Unexpected callback URL: {url}")

        with patch("backend.routers.profile.urllib.request.urlopen", side_effect=_fake_cb_urlopen):
            r_cb = gmail_oauth_callback(request=fake_req, code="auth-code-123", state=state_tok, error="", db=db)
        assert r_cb.status_code == 200 and "oauth.user@gmail.com" in r_cb.body.decode("utf-8")

        prof_res = get_profile(current_user=u_oauth, db=db)
        p_keys = prof_res["keys"]
        assert p_keys["google_oauth_available"] is True
        assert p_keys["gmail_oauth_set"] is True
        assert p_keys["gmail_oauth_email"] == "oauth.user@gmail.com"

        jobs_res = list_jobs(current_user=u_oauth, db=db)
        assert jobs_res["stats"]["smtp_ready"] is True

        disc_res = gmail_oauth_disconnect(current_user=u_oauth, db=db)
        assert disc_res["ok"] is True and disc_res["keys"]["gmail_oauth_set"] is False

        # Health DB check & OperationalError -> clean 503 handler
        import asyncio
        from sqlalchemy.exc import OperationalError
        from backend.main import handle_db_operational_error, health as health_fn

        h_ok = health_fn(db=1)
        assert h_ok["ok"] is True and h_ok["db"] is True
        err_resp = asyncio.run(handle_db_operational_error(fake_req, OperationalError("SELECT 1", {}, Exception("lost"))))
        assert err_resp.status_code == 503

        # Vercel-only entrypoint, schedule config, Render removal, DB-backed manual-stage, & cron security
        for removed_file in ("render.yaml", "Dockerfile", ".dockerignore", "frontend/vercel.json"):
            assert not (ROOT / removed_file).exists(), f"Legacy deployment file still exists: {removed_file}"

        vercel_cfg = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
        assert vercel_cfg.get("outputDirectory") == "frontend/dist", vercel_cfg
        assert any(
            r.get("source") == "/api/(.*)" and r.get("destination") == "/api/index.py"
            for r in vercel_cfg.get("rewrites", [])
        ), vercel_cfg
        assert vercel_cfg.get("schedules", {}).get("autopilot-tick", {}).get("path") == "/api/outreach/autopilot/cron", vercel_cfg

        from api.index import app as vercel_app
        from backend.main import app as backend_app
        assert vercel_app is backend_app

        from fastapi import HTTPException
        from backend.routers.jobs import get_active_apply_kit, stage_manual_apply
        from backend.routers.outreach import trigger_scheduled_autopilot

        prev_cron_secret = os.environ.pop("CRON_SECRET", None)
        try:
            try:
                trigger_scheduled_autopilot(authorization="Bearer anything")
                raise AssertionError("Expected 503 when CRON_SECRET is unset")
            except HTTPException as exc:
                assert exc.status_code == 503

            os.environ["CRON_SECRET"] = "cron-unit-secret"
            try:
                trigger_scheduled_autopilot(authorization="Bearer wrong")
                raise AssertionError("Expected 401 on wrong CRON_SECRET")
            except HTTPException as exc:
                assert exc.status_code == 401

            cron_res = trigger_scheduled_autopilot(authorization="Bearer cron-unit-secret")
            assert cron_res["ok"] is True and "ran" in cron_res and "skipped" in cron_res, cron_res
        finally:
            if prev_cron_secret is None:
                os.environ.pop("CRON_SECRET", None)
            else:
                os.environ["CRON_SECRET"] = prev_cron_secret

        listing_u2.apply_url = "https://private-b.example/apply"
        db.commit()
        staged_res = stage_manual_apply(uj_u2.id, current_user=u2, db=db)
        assert staged_res["ok"] is True and staged_res["user_job_id"] == uj_u2.id, staged_res
        for local_stage in (tmp_dir / "unit_data").glob("*staged*.json"):
            local_stage.unlink()
        kit_res = get_active_apply_kit(current_user=u2, db=db)
        assert kit_res["ok"] is True and kit_res["user_job_id"] == uj_u2.id, kit_res
    finally:
        db.close()
        from backend.database import engine as _eng
        _eng.dispose()


def _test_e2e_api_onboarding_and_oauth(tmp_dir: Path):
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    e2e_data = tmp_dir / "e2e_data"
    e2e_data.mkdir(parents=True, exist_ok=True)
    log_path = tmp_dir / "server.log"

    # Server A: Without GOOGLE_CLIENT_ID/SECRET (tests disabled OAuth state & clean-slate defaults)
    env_no_oauth = os.environ.copy()
    env_no_oauth["JOBPILOT_DATA_DIR"] = str(e2e_data)
    env_no_oauth["APP_SECRET_KEY"] = "test_clean_slate_secret"
    env_no_oauth["PYTHONUNBUFFERED"] = "1"
    env_no_oauth.pop("DATABASE_URL", None)
    env_no_oauth["GOOGLE_CLIENT_ID"] = ""
    env_no_oauth["GOOGLE_CLIENT_SECRET"] = ""

    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env_no_oauth,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    carol = ApiClient(base)
    last_err = ""
    try:
        for _ in range(80):
            if proc.poll() is not None:
                log_file.flush()
                raise RuntimeError(f"Server exited early ({proc.returncode}): {log_path.read_text(encoding='utf-8')}")
            try:
                st_h, body_h = carol.req("GET", "/api/health")
                if st_h == 200:
                    break
                last_err = f"HTTP {st_h}: {body_h}"
            except Exception as exc:
                last_err = repr(exc)
            time.sleep(0.25)
        else:
            log_file.flush()
            raise RuntimeError(f"Server startup timeout ({last_err}):\n{log_path.read_text(encoding='utf-8')}")
        st, reg = carol.req("POST", "/api/auth/register", {
            "full_name": "Maya Lin",
            "email": "maya@example.com",
            "password": "password123",
        })
        assert st == 200 and reg["user"]["full_name"] == "Maya Lin", (st, reg)

        st, prof = carol.req("GET", "/api/profile")
        assert st == 200
        assert prof["headline"] == ""
        assert prof["location"] == ""
        assert prof["phone"] == ""
        assert prof["github_user"] == ""
        assert prof["links"] == []
        assert prof["search"]["titles"] == []
        assert prof["search"]["locations"] == []
        assert prof["ats_defaults"]["work_authorized_countries"] == []
        assert prof["ats_defaults"]["experience_years"] == ""
        assert prof["ats_defaults"]["notice_period"] == ""
        assert prof["ats_defaults"]["requires_sponsorship"] is False
        assert prof["keys"]["google_oauth_available"] is False
        assert prof["keys"]["gmail_oauth_set"] is False
        enabled = set(prof["sources"]["enabled"])
        assert "infopark" not in enabled and "technopark" not in enabled and "cyberpark" not in enabled
        assert "company_careers" not in enabled

        st, sites = carol.req("GET", "/api/jobs/career-sites")
        assert st == 200 and sites["sites"] == [], sites

        # Unconfigured OAuth auth-url returns 400 clearly
        st, o_err = carol.req("GET", f"/api/profile/gmail/auth-url?origin={urllib.parse.quote(base)}")
        assert st == 400 and "GOOGLE_CLIENT_ID" in o_err.get("detail", ""), (st, o_err)

        # Resume upload auto-extracts profile metadata & suggested target roles
        sample_resume = (
            "Maya Lin\n"
            "Austin, TX | +1 512-555-0148 | maya@example.com | https://github.com/mayalin-dev | https://linkedin.com/in/mayalin\n"
            "Senior Backend Engineer\n\n"
            "SUMMARY\n"
            "Backend engineer with 4 years of experience building scalable Python services.\n\n"
            "EXPERIENCE\n"
            "Backend Engineer | CloudCo | Austin, TX | Jan 2022 - Present\n"
            "- Built APIs with Python, FastAPI, PostgreSQL, Docker, Kubernetes, and Redis.\n\n"
            "SKILLS\n"
            "Python, FastAPI, PostgreSQL, Docker, Kubernetes, Git\n"
        ).encode("utf-8")
        st, up = carol.upload("/api/profile/resume", "file", "maya_resume.txt", sample_resume)
        assert st == 200 and up["ok"] is True, (st, up)
        ext = up["extracted"]
        assert ext["location"] == "Austin, TX", ext
        assert ext["phone"] == "+1 512-555-0148", ext
        assert ext["github_user"] == "mayalin-dev", ext
        assert "Backend Engineer" in ext["headline"], ext
        assert any("backend" in t.lower() for t in ext["suggested_titles"]), ext
        assert int(ext["experience_years"]) >= 3, ext

        prof2 = up["profile"]
        assert prof2["location"] == "Austin, TX"
        assert prof2["github_user"] == "mayalin-dev"
        assert prof2["ats_defaults"]["experience_years"] == ext["experience_years"]
        assert len(prof2["search"]["titles"]) >= 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


def _test_vercel_serverless_env(tmp_dir: Path):
    cfg_data = tmp_dir / "vercel_cfg_data"
    cfg_data.mkdir(parents=True, exist_ok=True)
    cfg_env = os.environ.copy()
    cfg_env["VERCEL"] = "1"
    cfg_env["JOBPILOT_DATA_DIR"] = str(cfg_data)
    cfg_env["APP_SECRET_KEY"] = "test_vercel_secret"
    cfg_env.pop("COOKIE_SECURE", None)
    cfg_out = subprocess.check_output(
        [
            sys.executable,
            "-c",
            (
                "import json; from pathlib import Path; from backend import config; "
                "print(json.dumps({'is_vercel': config.IS_VERCEL, 'cookie_secure': config.COOKIE_SECURE, "
                "'default_dir_ok': config.DEFAULT_DATA_DIR == Path('/tmp/pinghr_data')}))"
            ),
        ],
        cwd=str(ROOT),
        env=cfg_env,
        text=True,
    )
    cfg_info = json.loads(cfg_out.strip().splitlines()[-1])
    assert cfg_info == {"is_vercel": True, "cookie_secure": True, "default_dir_ok": True}, cfg_info

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    vercel_data = tmp_dir / "vercel_e2e_data"
    vercel_data.mkdir(parents=True, exist_ok=True)
    log_path = tmp_dir / "vercel_server.log"

    env_vercel = os.environ.copy()
    env_vercel["VERCEL"] = "1"
    env_vercel["JOBPILOT_DATA_DIR"] = str(vercel_data)
    env_vercel["APP_SECRET_KEY"] = "test_vercel_secret"
    env_vercel["CRON_SECRET"] = "vercel-e2e-cron-secret"
    env_vercel["PYTHONUNBUFFERED"] = "1"
    env_vercel.pop("DATABASE_URL", None)

    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "api.index:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env_vercel,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    client = ApiClient(base)
    try:
        for _ in range(80):
            if proc.poll() is not None:
                log_file.flush()
                raise RuntimeError(f"Vercel ASGI exited early ({proc.returncode}): {log_path.read_text(encoding='utf-8')}")
            try:
                st_h, body_h = client.req("GET", "/api/health?db=1")
                if st_h == 200 and body_h.get("db") is True:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        else:
            log_file.flush()
            raise RuntimeError(f"Vercel ASGI startup timeout:\n{log_path.read_text(encoding='utf-8')}")

        st_bad, _ = client.req("POST", "/api/outreach/autopilot/cron", headers={"Authorization": "Bearer wrong"})
        assert st_bad == 401, st_bad
        st_ok, cron_body = client.req("POST", "/api/outreach/autopilot/cron", headers={"Authorization": "Bearer vercel-e2e-cron-secret"})
        assert st_ok == 200 and cron_body.get("ok") is True, (st_ok, cron_body)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log_file.close()


def main():
    tmp_dir = Path(tempfile.mkdtemp(prefix="pinghr_clean_test_"))
    try:
        _test_unit_isolation_and_gmail_oauth(tmp_dir)
        _test_e2e_api_onboarding_and_oauth(tmp_dir)
        _test_vercel_serverless_env(tmp_dir)
        print("ALL CLEAN-SLATE, RESUME-EXTRACTION, ISOLATION & GMAIL OAUTH TESTS PASSED!")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
