import http.cookiejar
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, base_url: str):
        self.base_url = base_url
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.cj),
        )

    def req(self, method: str, path: str, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        r = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(r, timeout=15) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw) if raw.startswith("{") else raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, raw


def main():
    tmp_dir = Path(tempfile.mkdtemp(prefix="jobpilot_test_"))
    port = _free_port()
    env = {
        **os.environ,
        "JOBPILOT_DATA_DIR": str(tmp_dir),
        "APP_SECRET_KEY": "render_generated_non_fernet_secret_example",
        "ADMIN_USERNAME": "superadmin",
        "ADMIN_PASSWORD": "TestAdminPassword123!",
        "PYTHONUNBUFFERED": "1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        alice = Client(base)
        last_err = None
        for _ in range(40):
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise RuntimeError(f"Server exited early ({proc.returncode}):\nSTDOUT:{out}\nSTDERR:{err}")
            try:
                st, body = alice.req("GET", "/api/health")
                if st == 200:
                    break
                last_err = f"HTTP {st}: {body}"
            except Exception as exc:
                last_err = repr(exc)
            time.sleep(0.25)
        else:
            proc.terminate()
            out, err = proc.communicate(timeout=5)
            raise RuntimeError(f"Server failed to start in time ({last_err}).\nSTDOUT:{out}\nSTDERR:{err}")

        # 1. Root serves built React SPA
        st, html = alice.req("GET", "/")
        assert st == 200 and "<div id=\"root\">" in html, f"Expected SPA HTML, got {st}"

        # 2. Unauthenticated blocked
        st, _ = alice.req("GET", "/api/jobs")
        assert st == 401, f"Expected 401 for unauth /api/jobs, got {st}"

        # 3. Register Alice
        st, res = alice.req("POST", "/api/auth/register", {
            "full_name": "Alice Python",
            "email": "alice@example.com",
            "password": "password123",
        })
        assert st == 200 and res["ok"] is True

        # 4. Update Alice profile + encrypted secrets
        st, res = alice.req("PUT", "/api/profile", {
            "headline": "Python & FastAPI Engineer",
            "location": "Remote",
            "resume_text_override": "Experienced Python, FastAPI, Django, PostgreSQL, Docker developer building REST APIs.",
            "search": {"titles": ["python developer", "backend developer"], "locations": ["remote", "india", "kochi"], "min_score": 10},
            "onboarding_completed": True,
        })
        assert st == 200 and "python" in res["profile"]["all_skills"]

        st, sec = alice.req("PUT", "/api/profile/secrets", {"smtp_password": "secret-app-password", "gemini_key": "AIza-test"})
        assert st == 200 and sec["keys"]["smtp_password_set"] is True and sec["keys"]["gemini_key_set"] is True

        st, prof = alice.req("GET", "/api/profile")
        assert st == 200 and "secret-app-password" not in json.dumps(prof), "Secret leaked in profile!"

        # 5. Fetch demo jobs as Alice
        st, f_res = alice.req("POST", "/api/jobs/fetch", {"demo": True})
        assert st == 200 and f_res["added"] > 0, f"Expected demo jobs added for Alice, got {f_res}"

        st, jobs_a = alice.req("GET", "/api/jobs")
        assert st == 200 and len(jobs_a["jobs"]) == f_res["added"]
        for key in ("reply_rate", "source_breakdown", "daily_trend", "autopilot_summary", "recent_replies"):
            assert key in jobs_a["stats"], f"Missing dashboard stat {key}"
        assert len(jobs_a["stats"]["daily_trend"]) == 7
        alice_job_id = jobs_a["jobs"][0]["id"]

        st, detail_a = alice.req("GET", f"/api/jobs/{alice_job_id}")
        assert st == 200 and "Alice Python" in detail_a["cover_letter"]

        # 5b. ATS resume check (multipart form) for Alice
        boundary = "----JobPilotBoundary77"
        ats_body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="job_description"\r\n\r\n'
            f"Looking for Python, FastAPI, PostgreSQL, Docker, Kubernetes developer.\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        ats_req = urllib.request.Request(
            base + "/api/ats/analyze",
            data=ats_body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with alice.opener.open(ats_req, timeout=15) as r:
            ats_res = json.loads(r.read().decode("utf-8"))
        assert ats_res["ok"] is True and 0 <= ats_res["report"]["overall_score"] <= 100
        assert "python" in ats_res["report"]["jd_match"]["matched_keywords"]
        assert "kubernetes" in ats_res["report"]["jd_match"]["missing_keywords"]

        # 6. Register Bob (isolated second user)
        bob = Client(base)
        st, _ = bob.req("POST", "/api/auth/register", {
            "full_name": "Bob Frontend",
            "email": "bob@example.com",
            "password": "password456",
        })
        assert st == 200

        # Bob starts isolated: 0 jobs, cannot read Alice's job, secrets false
        st, jobs_b = bob.req("GET", "/api/jobs")
        assert st == 200 and len(jobs_b["jobs"]) == 0
        assert jobs_b["stats"]["smtp_ready"] is False
        st, forbidden_job = bob.req("GET", f"/api/jobs/{alice_job_id}")
        assert forbidden_job and st == 404, f"Bob accessed Alice's job: {st}"

        # 7. Bob sets React/JS resume and scores cached catalog dynamically
        st, _ = bob.req("PUT", "/api/profile", {
            "headline": "React Frontend Engineer",
            "resume_text_override": "Frontend developer skilled in React, JavaScript, TypeScript, HTML, CSS, Node.js.",
            "search": {"titles": ["frontend developer", "react developer", "full stack"], "locations": ["remote", "india", "kochi"], "min_score": 10},
            "onboarding_completed": True,
        })
        st, f_bob = bob.req("POST", "/api/jobs/fetch", {"use_cache_only": True, "demo": True})
        assert st == 200 and f_bob["added"] > 0

        # 7b. Concurrent PUT /api/profile + POST /api/jobs/fetch must not hit SQLite database locked
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            f1 = pool.submit(alice.req, "PUT", "/api/profile", {"apply": {"max_per_day": 50}, "rescore": True})
            f2 = pool.submit(alice.req, "POST", "/api/jobs/fetch", {"demo": True})
            f3 = pool.submit(bob.req, "PUT", "/api/profile", {"apply": {"max_per_day": 40}, "rescore": True})
            for fut in (f1, f2, f3):
                c_st, _ = fut.result()
                assert c_st == 200, f"Concurrent SQLite write failed with status {c_st}"

        # 7c. Free plan feature gating + Feedback + Separate Admin Panel
        st, _ = alice.req("POST", "/api/outreach/autopilot", {"action": "start"})
        assert st == 403, f"Expected 403 for free autopilot, got {st}"
        st, _ = alice.req("POST", "/api/outreach/apply-batch", {"ids": [1, 2]})
        assert st == 403, f"Expected 403 for free bulk send, got {st}"
        st, alice_jobs_free = alice.req("GET", "/api/jobs")
        assert alice_jobs_free["stats"]["max_per_day"] <= 5
        assert alice_jobs_free["stats"]["is_premium"] is False

        # Alice submits customer feedback requesting Premium
        st, fb_res = alice.req("POST", "/api/feedback", {
            "category": "premium_request",
            "rating": 5,
            "subject": "Please upgrade me",
            "message": "Love PingHR, would like Premium autopilot!",
        })
        assert st == 200 and fb_res["item"]["status"] == "new"
        fb_id = fb_res["item"]["id"]

        # Separate Admin Panel checks
        admin = Client(base)
        st, _ = admin.req("GET", "/api/admin/overview")
        assert st == 401
        st, _ = admin.req("POST", "/api/admin/login", {"username": "superadmin", "password": "wrong"})
        assert st == 401
        st, adm_login = admin.req("POST", "/api/admin/login", {"username": "superadmin", "password": "TestAdminPassword123!"})
        assert st == 200 and adm_login["ok"] is True

        st, ov = admin.req("GET", "/api/admin/overview")
        assert st == 200 and ov["total_users"] == 2 and ov["open_feedback"] == 1

        st, users_res = admin.req("GET", "/api/admin/users")
        alice_u = next(u for u in users_res["users"] if u["email"] == "alice@example.com")
        bob_u = next(u for u in users_res["users"] if u["email"] == "bob@example.com")

        # Admin upgrades Alice to Premium and replies to feedback
        st, upd = admin.req("PUT", f"/api/admin/users/{alice_u['id']}", {"plan": "premium", "admin_note": "VIP"})
        assert st == 200 and upd["user"]["is_premium"] is True
        st, _ = admin.req("PUT", f"/api/admin/feedback/{fb_id}", {"status": "resolved", "admin_reply": "Upgraded!"})
        assert st == 200

        # Alice now has Premium & sees admin reply
        st, me_a = alice.req("GET", "/api/auth/me")
        assert st == 200 and me_a["user"]["is_premium"] is True
        st, my_fb = alice.req("GET", "/api/feedback")
        assert my_fb["items"][0]["admin_reply"] == "Upgraded!"
        st, prof_prem = alice.req("PUT", "/api/profile", {"apply": {"max_per_day": 50}, "sources": {"enabled": ["remotive", "workday", "greenhouse"]}})
        assert st == 200 and prof_prem["profile"]["apply"]["max_per_day"] == 50
        assert "workday" in prof_prem["profile"]["sources"]["enabled"]

        # 7d. Per-job workweek override + GCC/Saturday schedule verification
        st, ww_res = alice.req("POST", f"/api/jobs/{alice_job_id}/workweek", {"workweek_override": "weekend_ok"})
        assert st == 200 and ww_res["workweek_override"] == "weekend_ok"
        st, jd_ww = alice.req("GET", f"/api/jobs/{alice_job_id}")
        assert st == 200 and jd_ww["workweek_override"] == "weekend_ok" and jd_ww["workweek_type"] == "weekend_ok"

        from datetime import datetime, timezone as dt_tz
        sys.path.insert(0, str(ROOT))
        from backend.services.outreach import get_region_schedule_info

        sat_utc = datetime(2026, 11, 28, 5, 0, tzinfo=dt_tz.utc)  # Sat 10:30 IST / 09:00 Dubai
        sun_utc = datetime(2026, 11, 29, 7, 0, tzinfo=dt_tz.utc)  # Sun 10:00 Riyadh & Doha / 11:00 Muscat & Dubai
        ind_sat_open = get_region_schedule_info("Kochi, India", source="infopark", weekend_policy="smart", now_utc=sat_utc)
        assert ind_sat_open["window"] == "saturday_open" and ind_sat_open["autopilot_eligible"] is True
        ind_sat_mnc = get_region_schedule_info("Bengaluru, India", source="workday", weekend_policy="smart", now_utc=sat_utc)
        assert ind_sat_mnc["window"] == "weekend" and ind_sat_mnc["autopilot_eligible"] is False
        ind_sat_paused = get_region_schedule_info("Kochi, India", source="infopark", weekend_policy="pause_all", now_utc=sat_utc)
        assert ind_sat_paused["autopilot_eligible"] is False
        qatar_sun = get_region_schedule_info("Doha, Qatar", source="workday", weekend_policy="smart", now_utc=sun_utc)
        oman_sun = get_region_schedule_info("Muscat, Oman", source="workday", weekend_policy="smart", now_utc=sun_utc)
        uae_sun = get_region_schedule_info("Dubai, UAE", source="workday", weekend_policy="smart", now_utc=sun_utc)
        assert qatar_sun["is_morning"] is True and qatar_sun["autopilot_eligible"] is True
        assert oman_sun["is_morning"] is True and oman_sun["autopilot_eligible"] is True
        assert uae_sun["is_weekend"] is True and uae_sun["autopilot_eligible"] is False

        # 7e. DB-backed resume_blob fallback check (survives ephemeral container restarts)
        from types import SimpleNamespace
        from backend.services.outreach import _get_resume_attachment
        fake_prof = SimpleNamespace(
            resume_filename="alice_cv.pdf",
            resume_path=str(tmp_dir / "deleted_resume.pdf"),
            resume_blob=b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n",
            resume_text="fallback text",
        )
        raw_b, fname, ext = _get_resume_attachment(fake_prof)
        assert raw_b.startswith(b"%PDF-1.4") and fname == "alice_cv.pdf" and ext == "pdf"

        # 7f. GitHub HTML fallback parser (immune to 60/hr unauthenticated API rate limit)
        from backend.services.matcher import _parse_github_repos_html
        sample_gh_html = """
        <div id="user-repositories-list"><ul><li>
          <a itemprop="name codeRepository" href="/alice/fastapi-odoo-bridge">fastapi-odoo-bridge</a>
          <p itemprop="description">Python FastAPI and PostgreSQL integration for Odoo ERP</p>
          <span itemprop="programmingLanguage">Python</span>
          <a class="topic-tag">docker</a>
          <a href="/alice/fastapi-odoo-bridge/stargazers">12</a>
        </li></ul></div>
        """
        gh_res = _parse_github_repos_html("alice", sample_gh_html)
        assert gh_res["username"] == "alice" and len(gh_res["projects"]) == 1
        assert {"python", "fastapi", "postgresql", "odoo", "docker"}.issubset(set(gh_res["skills"]))
        assert gh_res["projects"][0]["stars"] == 12

        # 7g. Gmail Apps Script / Brevo / Resend HTTPS email transport configuration & resolution
        st, sec_res = alice.req("PUT", "/api/profile/secrets", {
            "brevo_key": "xkeysib-test-123",
            "gmail_bridge_url": "https://script.google.com/macros/s/demo/exec",
        })
        assert st == 200 and sec_res["keys"]["brevo_key_set"] is True and sec_res["keys"]["gmail_bridge_set"] is True
        st, prof_ep = alice.req("PUT", "/api/profile", {"apply": {"email_provider": "gmail_bridge", "smtp_user": "alice@example.com"}})
        assert st == 200 and prof_ep["profile"]["apply"]["email_provider"] == "gmail_bridge"
        from backend.services.outreach import _resolve_email_transport, has_email_delivery_configured
        fake_p = SimpleNamespace(email_provider="auto", smtp_user="alice@example.com", contact_email="alice@example.com")
        assert _resolve_email_transport(fake_p, {"gmail_bridge_url": "https://script.google.com/macros/s/x/exec"}) == "gmail_bridge"
        assert _resolve_email_transport(fake_p, {"brevo_api_key": "xkeysib-test"}) == "brevo"
        assert _resolve_email_transport(fake_p, {"resend_api_key": "re_test"}) == "resend"
        assert has_email_delivery_configured(fake_p, {"gmail_bridge_url": "https://script.google.com/macros/s/x/exec"}) is True

        # Admin creates a new Premium member directly and suspends Bob
        st, vip = admin.req("POST", "/api/admin/users", {
            "full_name": "VIP User",
            "email": "vip@example.com",
            "password": "vippassword123",
            "plan": "premium",
        })
        assert st == 200 and vip["user"]["is_premium"] is True
        st, _ = admin.req("PUT", f"/api/admin/users/{bob_u['id']}", {"is_active": False})
        assert st == 200
        st, _ = bob.req("GET", "/api/auth/me")
        assert st == 403

        # 8. Logout Alice & Admin -> /api/auth/me and /api/admin/me return 401
        st, _ = alice.req("POST", "/api/auth/logout")
        assert st == 200
        st, _ = alice.req("GET", "/api/auth/me")
        assert st == 401
        st, _ = admin.req("POST", "/api/admin/logout")
        assert st == 200
        st, _ = admin.req("GET", "/api/admin/me")
        assert st == 401

        print("ALL MULTI-USER VERIFICATION CHECKS PASSED!")
        print(f"Alice matched {len(jobs_a['jobs'])} job(s); Bob matched {f_bob['added']} job(s) from shared catalog.")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
