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
    os.environ["JOBPILOT_DATA_DIR"] = str(tmp_dir)
    os.environ.pop("DATABASE_URL", None)
    port = _free_port()
    env = {
        **os.environ,
        "JOBPILOT_DATA_DIR": str(tmp_dir),
        "APP_SECRET_KEY": "render_generated_non_fernet_secret_example",
        "ADMIN_USERNAME": "superadmin",
        "ADMIN_PASSWORD": "TestAdminPassword123!",
        "PYTHONUNBUFFERED": "1",
    }
    log_file = (tmp_dir / "uvicorn.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        alice = Client(base)
        last_err = None
        for _ in range(40):
            if proc.poll() is not None:
                log_file.flush()
                log_txt = (tmp_dir / "uvicorn.log").read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Server exited early ({proc.returncode}):\n{log_txt}")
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
            proc.wait(timeout=5)
            log_file.flush()
            log_txt = (tmp_dir / "uvicorn.log").read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"Server failed to start in time ({last_err}).\n{log_txt}")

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

        # 7h. Resume Editor: auto-import, save draft, live ATS preview, PDF/DOCX export, Smart Tailor, and Publish
        st, r_draft = alice.req("GET", "/api/resume/draft")
        assert st == 200 and r_draft["ok"] is True and r_draft["draft"]["personal"]["full_name"] == "Alice Python"

        edited_draft = {
            "template": "modern",
            "accent_color": "#1e3a8a",
            "personal": {
                "full_name": "Alice Python",
                "headline": "Backend Python & FastAPI Engineer",
                "email": "alice@example.com",
                "phone": "+1 555 234 5678",
                "location": "Remote",
                "links": ["https://github.com/alicepython", "https://linkedin.com/in/alicepython"],
            },
            "summary": "Backend Software Engineer building scalable Python, FastAPI, PostgreSQL, and Docker services.",
            "skills": [
                {"category": "Backend & Cloud", "items": ["Python", "FastAPI", "Django", "PostgreSQL", "Docker", "Redis", "Git", "Linux"]},
            ],
            "experience": [
                {
                    "role": "Software Engineer",
                    "company": "Acme Cloud",
                    "location": "Remote",
                    "start": "Jan 2023",
                    "end": "Present",
                    "bullets": [
                        "Built FastAPI microservices serving 50,000+ daily requests and reduced latency by 35%.",
                        "Worked on automated CI/CD pipelines with Docker and GitHub Actions cutting deploy time by 50%.",
                        "Optimized PostgreSQL queries improving dashboard throughput by 3x across 12 modules.",
                        "Led migration of legacy monolith endpoints to async Python workers with 99.9% uptime.",
                    ],
                }
            ],
            "projects": [
                {
                    "name": "PingHR Engine",
                    "tech": "Python, FastAPI, React",
                    "link": "https://github.com/alicepython/pinghr",
                    "bullets": ["Architected multi-user job matching engine scoring 2,000+ listings per minute."],
                }
            ],
            "education": [
                {"degree": "B.S. in Computer Science", "school": "State University", "location": "Remote", "dates": "2019 - 2023", "details": "GPA 3.9/4.0"}
            ],
            "certifications": [
                {"name": "AWS Certified Developer", "issuer": "Amazon Web Services", "date": "2024"}
            ],
        }
        st, r_save = alice.req("PUT", "/api/resume/draft", {"draft": edited_draft})
        assert st == 200 and r_save["ok"] is True and r_save["ats"]["overall_score"] >= 75

        st, r_ats = alice.req("POST", "/api/resume/ats-preview", {
            "draft": edited_draft,
            "job_description": "Looking for a Python, FastAPI, PostgreSQL, Docker, Kubernetes engineer.",
        })
        assert st == 200 and r_ats["ats"]["jd_match"]["score"] >= 60

        st, r_tailor = alice.req("POST", "/api/resume/ai-tailor", {
            "draft": edited_draft,
            "job_description": "Looking for a Python, FastAPI, PostgreSQL, Docker engineer.",
            "mode": "tailor",
        })
        assert st == 200 and r_tailor["ok"] is True and isinstance(r_tailor["suggestions"]["notes"], list)

        # Verify PDF & DOCX binary exports parse cleanly via pypdf / python-docx
        from backend.services.matcher import extract_resume_text
        from backend.services.resume_builder import draft_to_docx_bytes, draft_to_pdf_bytes
        pdf_bytes = draft_to_pdf_bytes(edited_draft)
        assert pdf_bytes.startswith(b"%PDF-1.4")
        pdf_extracted = extract_resume_text(pdf_bytes, "resume.pdf")
        assert "Alice Python" in pdf_extracted and "FastAPI" in pdf_extracted and "Acme Cloud" in pdf_extracted
        docx_bytes = draft_to_docx_bytes(edited_draft)
        docx_extracted = extract_resume_text(docx_bytes, "resume.docx")
        assert "Alice Python" in docx_extracted and "FastAPI" in docx_extracted

        st, r_pub = alice.req("POST", "/api/resume/publish", {"draft": edited_draft, "format": "pdf", "sync_profile": True, "rescore": True})
        assert st == 200 and r_pub["ok"] is True and r_pub["resume_filename"].endswith(".pdf")
        assert r_pub["ats"]["categories"]["parseability"]["score"] >= 20
        st, prof_after = alice.req("GET", "/api/profile")
        assert st == 200 and prof_after["resume_filename"] == r_pub["resume_filename"] and "Acme Cloud" in prof_after["resume_text"]

        # 7i. ADA/non-HR email blocking, reply stage classification, & non-tech/US-only job filtering
        from backend.services.outreach import (
            _email_matches_site_or_company,
            _extract_email_body,
            _extract_links_from_job_html,
            build_follow_up_message,
            classify_reply_kind,
            classify_reply_stage,
            decode_cfemail,
            extract_emails_from_html,
            is_non_hr_email,
            verify_email_deliverability,
        )
        from backend.services.matcher import matches_target_regions, score_job
        from backend.services.form_filler import build_applicant_kit, _is_authorized_for_job
        assert is_non_hr_email("accommodations-ext@figma.com") is True
        assert is_non_hr_email("reasonableaccommodations@airbnb.com") is True
        assert is_non_hr_email("security@linear.app") is True
        assert is_non_hr_email("pr@canonical.com") is True
        assert is_non_hr_email("media@abnormal.ai") is True
        assert is_non_hr_email("careers@acme.com") is False
        ok_ada, _ = verify_email_deliverability(None, None, "accommodations@audioeye.com", check_mx=False)
        assert ok_ada is False
        assert classify_reply_stage("Next Step in Your Application", "Please fill in the Application Form") == "interview"
        assert classify_reply_stage("Update", "Unfortunately, we are not moving forward at this time.") == "rejected"
        assert classify_reply_stage("Automatic reply", "Thank you for applying, we received your application.") is None
        sc_nontech, _, _ = score_job(
            {"title": "Account Executive, Enterprise", "description": "Use Figma and Git.", "location": "Berlin"},
            ["figma", "git", "python"], ["software engineer"], [], [], max_exp=3,
        )
        assert sc_nontech is None
        sc_usonly, _, _ = score_job(
            {"title": "Software Engineer", "description": "Python FastAPI US work authorization required.", "location": "Remote"},
            ["python", "fastapi"], ["software engineer"], [], ["india", "remote"], max_exp=3,
        )
        assert sc_usonly is None
        sc_latam, _, _ = score_job(
            {"title": "Junior Software Engineer (Brazil)", "description": "Python React", "location": "Remote (Anywhere in the World)"},
            ["python", "react"], ["software engineer"], [], ["india", "remote"], max_exp=3,
        )
        assert sc_latam is None
        from backend.services.outreach import _extract_company_urls_from_desc
        desc_links = _extract_company_urls_from_desc("Apply via https://www.arbeitnow.com/x or https://jobs.picnic.app/en/relocation and https://github.com/org")
        assert desc_links == ["https://jobs.picnic.app/en/relocation"]
        st, fb_batch = alice.req("POST", "/api/jobs/find-emails-batch", {"ids": [alice_job_id], "limit": 2})
        assert st == 200 and fb_batch["ok"] is True

        # 7j. Region filtering, IMAP binary-charset safety, freemail crawl block, ATS links & ATS defaults
        india_uae_remote = ["kochi", "bengaluru", "uae_gulf", "remote"]
        assert matches_target_regions("Kochi, Kerala, India", regions=india_uae_remote, source="infopark") is True
        assert matches_target_regions("Dubai, United Arab Emirates", regions=india_uae_remote, source="workday") is True
        assert matches_target_regions("Remote (Anywhere in the World)", regions=india_uae_remote, source="weworkremotely") is True
        assert matches_target_regions("Remote (Asia Only)", regions=india_uae_remote, source="weworkremotely") is True
        assert matches_target_regions("EMEA", regions=india_uae_remote, source="jobicy") is True
        assert matches_target_regions("Remote (USA Only)", regions=india_uae_remote, source="weworkremotely") is False
        assert matches_target_regions("Remote - Croatia", regions=india_uae_remote, source="himalayas") is False
        assert matches_target_regions("Utrecht, Utrecht, Netherlands", regions=india_uae_remote, source="arbeitnow") is False
        assert matches_target_regions("New York, NY (HQ)", regions=india_uae_remote, source="ashby") is False

        from email.message import EmailMessage
        bin_msg = EmailMessage()
        bin_msg.set_content(b"Hello candidate", maintype="text", subtype="plain")
        bin_msg.replace_header("Content-Type", 'text/plain; charset="binary"')
        assert "Hello candidate" in _extract_email_body(bin_msg)

        crawled_emails = extract_emails_from_html(
            '<a href="mailto:asxvmprobertest@gmail.com">bad</a> <a href="mailto:careers@acme.io">good</a>',
            allow_freemail=False,
        )
        assert crawled_emails == ["careers@acme.io"]
        assert _email_matches_site_or_company("careers@acme.io", "acme.io", "Acme Corp") is True
        assert _email_matches_site_or_company("info@unrelated-agency.com", "acme.io", "Acme Corp") is False

        sample_agg_html = """
        <html><head><script type="application/ld+json">
        {"@type":"JobPosting","hiringOrganization":{"name":"Acme","sameAs":"https://acme.io"}}
        </script></head><body>
          <footer><a href="https://sponsor-spam.com/offer">Sponsor</a></footer>
          <a class="apply-btn" href="https://job-boards.greenhouse.io/acme/jobs/123">Apply Now</a>
        </body></html>
        """
        parsed_apply, parsed_comp = _extract_links_from_job_html(sample_agg_html, "https://jobicy.com/jobs/123-dev")
        assert parsed_apply == "https://job-boards.greenhouse.io/acme/jobs/123"
        assert parsed_comp == ["https://acme.io"]

        st, ad_res = alice.req("PUT", "/api/profile", {
            "ats_defaults": {
                "work_authorized_countries": ["India"],
                "requires_sponsorship": True,
                "experience_years": "1",
                "notice_period": "Immediate",
                "decline_eeo": True,
            }
        })
        assert st == 200 and ad_res["profile"]["ats_defaults"]["notice_period"] == "Immediate"
        kit_india = build_applicant_kit(
            SimpleNamespace(full_name="Alice Python", email="alice@example.com"),
            SimpleNamespace(full_name="Alice Python", contact_email="alice@example.com", smtp_user="", phone="", location="Kochi", headline="", github_user="", links_json="[]", resume_path="", resume_blob=None, resume_filename="", ats_defaults_json=json.dumps(ad_res["profile"]["ats_defaults"])),
            SimpleNamespace(cover_letter="Hi"),
            SimpleNamespace(url="https://jobicy.com/jobs/1", apply_url="https://job-boards.greenhouse.io/acme/jobs/1", location="Bengaluru, India"),
        )
        assert kit_india["apply_url"] == "https://job-boards.greenhouse.io/acme/jobs/1"
        assert _is_authorized_for_job(kit_india) == (True, False)
        kit_india["job_location"] = "New York, USA"
        assert _is_authorized_for_job(kit_india) == (False, True)

        # 7k. Reply kind classification, follow-up builder, action_counts, and archive-unreachable API
        assert classify_reply_kind("Automatic reply: Application", "Thank you for applying", "careers@x.com") == "auto_ack"
        assert classify_reply_kind("Your Adobe HR Case HRC0995750 has been received.", "", "ERC@adobe.com") == "auto_ack"
        assert classify_reply_kind("Delivery Status Notification", "", "mailer-daemon@googlemail.com", is_bounce=True) == "bounce"
        assert classify_reply_kind("Next Step in Your Application", "Please book a slot on Calendly", "hr@planetmedia.in") == "human"

        fu_subj, fu_body = build_follow_up_message(
            SimpleNamespace(full_name="Alice Python", availability_note="Available immediately", phone="9999999999", contact_email="alice@example.com"),
            SimpleNamespace(company="Acme Corp", title="Python Developer"),
            SimpleNamespace(email_subject="Application for Python Developer — Alice Python"),
        )
        assert fu_subj.startswith("Re: ") and "Acme Corp" in fu_body and len(fu_body.split()) <= 85

        st, jobs_after = alice.req("GET", "/api/jobs")
        assert st == 200 and "action_counts" in jobs_after["stats"] and "auto_acks" in jobs_after["stats"]
        assert "action_bucket" in jobs_after["jobs"][0] and "blocker_reason" in jobs_after["jobs"][0]
        st, arch_res = alice.req("POST", "/api/jobs/archive-unreachable")
        assert st == 200 and arch_res["ok"] is True

        # 7l. Cloudflare cfemail decoding, obfuscated [at]/[dot]/&#64; extraction, company freemail match, and Instant mode (max_per_cycle=0)
        cf_hex = "2a" + "".join(f"{ord(ch) ^ 0x2a:02x}" for ch in "hr@acme.io")
        assert decode_cfemail(cf_hex) == "hr@acme.io"
        obf_html = (
            f'<span data-cfemail="{cf_hex}">[email protected]</span> '
            '<span>jobs [at] studyturtle.com</span> '
            '<span>jason [at] withclad [dot] com</span> '
            '<span>talent&#64;techco.dev</span>'
        )
        obf_emails = set(extract_emails_from_html(obf_html, allow_freemail=True))
        assert {"hr@acme.io", "jobs@studyturtle.com", "jason@withclad.com", "talent@techco.dev"}.issubset(obf_emails)
        assert _email_matches_site_or_company("acme.hr@gmail.com", "acme.io", "Acme Corp", allow_company_freemail=True) is True
        assert _email_matches_site_or_company("asxvmprobertest@gmail.com", "acme.io", "Acme Corp", allow_company_freemail=True) is False
        st, ap_inst = alice.req("POST", "/api/outreach/autopilot", {"action": "start", "interval_min": 5, "max_per_cycle": 0, "weekend_policy": "allow_all"})
        assert st == 200 and ap_inst["autopilot"]["max_per_cycle"] == 0 and ap_inst["autopilot"]["interval_min"] == 5
        st, _ = alice.req("POST", "/api/outreach/autopilot", {"action": "stop"})
        assert st == 200

        # 7m. Auto Apply vs Manual Apply action_bucket & action_counts separation
        from backend.services.outreach import classify_job_action
        tz_ok = {"autopilot_eligible": True, "label": "IST", "badge": "Open"}
        wd_manual_b, _ = classify_job_action(
            SimpleNamespace(email_override="", notes="", status="new"),
            SimpleNamespace(source="workday", email="", url="https://acme.wd5.myworkdayjobs.com/jobs/1", apply_url=""),
            tz_ok,
        )
        assert wd_manual_b == "auto_fill_ready"
        wd_auto_b, _ = classify_job_action(
            SimpleNamespace(email_override="", notes="", status="new"),
            SimpleNamespace(source="workday", email="hr@acme.io", url="https://acme.wd5.myworkdayjobs.com/jobs/1", apply_url=""),
            tz_ok,
        )
        assert wd_auto_b == "email_ready"
        st, jobs_menu = alice.req("GET", "/api/jobs")
        assert st == 200 and "auto_apply_queue" in jobs_menu["stats"]["action_counts"] and "manual_apply_queue" in jobs_menu["stats"]["action_counts"]

        # 7n. Failure/redirect replies, form-builder blocking, u003e strip, region locks, & not_applied_reasons API
        from backend.services.matcher import matches_target_regions
        from backend.services.outreach import (
            _extract_apply_url_from_reply,
            is_closed_job_posting,
            verify_email_deliverability,
        )
        assert classify_reply_kind(
            "Automatic reply: Python Developer",
            "Please note that Tracey is no longer with the business. Contact accounts@acme24.com.",
            "tracey@acme24.com",
        ) == "bounce"
        redirect_body = "We do not accept applications via email. Please apply via our careers portal at https://careers.acme.io/jobs/42."
        assert classify_reply_kind("Re: Software Engineer", redirect_body, "no-reply@acme.io") == "bounce"
        assert _extract_apply_url_from_reply(redirect_body) == "https://careers.acme.io/jobs/42"
        assert verify_email_deliverability(None, None, "hello@tally.so", check_mx=False)[0] is False
        assert extract_emails_from_html(r"\u003ehiring@acme.dev and u003ecareers@acme.dev", allow_freemail=True) == ["hiring@acme.dev", "careers@acme.dev"] or set(extract_emails_from_html(r"\u003ehiring@acme.dev and u003ecareers@acme.dev", allow_freemail=True)) == {"hiring@acme.dev", "careers@acme.dev"}
        assert is_closed_job_posting("UPDATE: We're no longer taking applications for these roles.", "") is True
        target_regs = ["kochi", "uae_gulf", "remote"]
        assert matches_target_regions("Remote - Brazil", regions=target_regs, source="himalayas") is False
        assert matches_target_regions("Remote (Latin America Only)", regions=target_regs, source="weworkremotely") is False
        assert matches_target_regions("Ho Chi Minh, Vietnam", regions=target_regs, source="smartrecruiters") is False
        assert matches_target_regions("Remote (Worldwide)", title="Desenvolvedor Pleno", description="Contratação: CLT 100% remoto", regions=target_regs, source="himalayas") is False
        assert matches_target_regions("Remote (Worldwide)", title="Backend Python Developer", description="Global engineering team", regions=target_regs, source="weworkremotely") is True
        assert "not_applied_reasons" in jobs_menu["stats"] and "applied_auto" in jobs_menu["stats"] and "applied_manual" in jobs_menu["stats"]
        assert "apply_channel" in jobs_menu["jobs"][0] and "moved_from_failure" in jobs_menu["jobs"][0]

        # 7o. Connected Chrome Extension endpoints (stage-manual-apply, active-apply-kit, resume-file, extension.zip)
        first_jid = jobs_menu["jobs"][0]["id"]
        st, stg = alice.req("POST", f"/api/jobs/{first_jid}/stage-manual-apply")
        assert st == 200 and stg["ok"] is True and stg["kit"]["user_job_id"] == first_jid
        st, act = alice.req("GET", "/api/jobs/active-apply-kit")
        assert st == 200 and act["ok"] is True and act["user_job_id"] == first_jid
        with alice.opener.open(f"{alice.base_url}/api/profile/resume-file", timeout=5) as r_file:
            assert r_file.status == 200 and r_file.read().startswith(b"%PDF")
        with alice.opener.open(f"{alice.base_url}/api/jobs/extension.zip", timeout=5) as z_file:
            assert z_file.status == 200 and z_file.read().startswith(b"PK")

        # 7p. Mail response analyzer, _decode_mime binary charset safety, & Next-Action notes on every job
        from backend.services.outreach import (
            _decode_mime,
            analyze_reply_next_step,
            upsert_next_action_note,
        )
        assert _decode_mime("=?binary?b?dGVzdA==?=") == "test"
        q_step = analyze_reply_next_step(
            SimpleNamespace(status="applied", reply_kind="human", reply_subject="Re: Backend", reply_snippet="Could you answer a few questions before we set up a call?", reply_from="hr@acme.io", applied_at=None, replied_at=None, follow_up_at=None, email_override="hr@acme.io"),
            SimpleNamespace(company="Acme", apply_url="", url="https://acme.io", email="hr@acme.io"),
        )
        assert "screening questions" in q_step.lower() or "reply to" in q_step.lower()
        cal_step = analyze_reply_next_step(
            SimpleNamespace(status="interview", reply_kind="human", reply_subject="Interview", reply_snippet="Book here https://calendly.com/acme/30min", reply_from="hr@acme.io", applied_at=None, replied_at=None, follow_up_at=None, email_override="hr@acme.io"),
            SimpleNamespace(company="Acme", apply_url="", url="https://acme.io", email="hr@acme.io"),
        )
        assert "calendly.com/acme/30min" in cal_step
        pitch_step = analyze_reply_next_step(
            SimpleNamespace(status="applied", reply_kind="human", reply_subject="Training", reply_snippet="We are making IT experts through our certification course.", reply_from="info@inst.in", applied_at=None, replied_at=None, follow_up_at=None, email_override="info@inst.in"),
            SimpleNamespace(company="Inst", apply_url="", url="https://inst.in", email="info@inst.in"),
        )
        assert "training/course promo" in pitch_step.lower()
        merged_note = upsert_next_action_note("Manual note [Next Action: old step]", "Reply to recruiter today")
        assert merged_note == "Manual note [Next Action: Reply to recruiter today]"
        st, an_res = alice.req("POST", "/api/outreach/analyze-jobs")
        assert st == 200 and an_res["ok"] is True and "updated_notes" in an_res
        st, jobs_analyzed = alice.req("GET", "/api/jobs")
        assert st == 200 and jobs_analyzed["jobs"][0].get("next_action")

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

        # 7q. Company career site parser + experience range + POST /api/jobs/import-url (Citrus Informatics screenshot case)
        from backend.services.matcher import extract_experience
        from backend.services.scraper import _parse_career_page_single

        yrs_mid, lbl_mid = extract_experience({
            "title": "Software Engineer/Senior Software Engineer [Angular/React.JS]",
            "description": "Experience: 2-8 years of relevant experience in medium to large-scale software development organizations are needed.",
        })
        assert yrs_mid == 2 and "Early/Mid" in lbl_mid, (yrs_mid, lbl_mid)

        citrus_url = "https://citrusinformatics.com/jobs/software-engineer-senior-software-engineer-angular-react-js/"
        citrus_html = """<!doctype html><html><head>
        <title>Software Engineer/Senior Software Engineer [Angular/React.JS] - Citrus Informatics</title>
        <meta property="og:site_name" content="Citrus Informatics" />
        </head><body>
        <header><nav><a href="mailto:info@citrusinformatics.com">info@citrusinformatics.com</a></nav>
        <h1>Software Engineer/Senior Software Engineer [Angular/React.JS]</h1></header>
        <main><article>
          <div>Job Code: HR/SE-005 | Job Type: Full Time | Job Location: Kochi</div>
          <p>Experience: 2-8 years of relevant experience in medium to large-scale software development organizations are needed.</p>
          <p>Desired Skills: AJAX, JavaScript DOM, RESTful, GraphQL, Angular/React.JS, NodeJS.</p>
          <p>Interested candidates please send your resume to <a href="mailto:hr2026@citrusinformatics.com">hr2026@citrusinformatics.com</a>.</p>
        </article></main>
        <aside class="sidebar"><h3>Current Jobs</h3><ul>
          <li><a href="/jobs/software-engineer-senior-software-engineer-python-django-mysql/">Software Engineer/Senior Software Engineer [Python/Django/MySQL]</a></li>
          <li><a href="/jobs/software-engineer-senior-software-engineer-java-jee/">Software Engineer/Senior Software Engineer [Java/JEE]</a></li>
        </ul></aside></body></html>"""

        parsed_citrus, citrus_links = _parse_career_page_single(citrus_url, citrus_html)
        assert parsed_citrus is not None, "Expected primary career job parsed"
        assert parsed_citrus["email"] == "hr2026@citrusinformatics.com", parsed_citrus
        assert parsed_citrus["company"] == "Citrus Informatics", parsed_citrus
        assert parsed_citrus["location"] == "Kochi", parsed_citrus
        assert "Python/Django" not in parsed_citrus["description"], parsed_citrus["description"]
        assert any("python-django-mysql" in u for u, _ in citrus_links), citrus_links

        st, imp = alice.req("POST", "/api/jobs/import-url", {
            "url": citrus_url,
            "html": citrus_html,
            "scan_directory": False,
            "auto_apply_now": False,
            "save_career_site": True,
        })
        assert st == 200 and imp.get("ok"), (st, imp)
        assert imp.get("added", 0) >= 1 and imp.get("matched", 0) >= 1, imp
        assert imp.get("site_saved") is True, imp
        assert imp["items"][0]["email"] == "hr2026@citrusinformatics.com", imp["items"]

        st, cs_res = alice.req("GET", "/api/jobs/career-sites")
        assert st == 200 and any("citrusinformatics.com" in s.get("url", "") for s in cs_res.get("sites", [])), cs_res

        # Regression check: Elementor/WordPress widget classes & nested sidebar end tags do not collapse main content
        wp_url = "https://wpcompany.example/en/jobs/python-developer/"
        wp_html = """<html><body><main><div class="elementor-widget-wrap"><div class="elementor-widget-container">
        <h1>Python Developer</h1><div>Job Location: Kochi</div>
        <div class="sidebar"><div>Noise Python Java Angular</div></div>
        <p>Experience: 1-3 years building Flask and FastAPI APIs. Send CV to jobs@wpcompany.example.</p>
        </div></div></main></body></html>"""
        parsed_wp, _ = _parse_career_page_single(wp_url, wp_html)
        assert parsed_wp is not None and parsed_wp["email"] == "jobs@wpcompany.example", parsed_wp
        assert "Flask" in parsed_wp["description"] and "Noise" not in parsed_wp["description"], parsed_wp

        # Regression check: SSRF loopback / metadata URLs rejected on import & watch endpoints
        st_ssrf, _ = alice.req("POST", "/api/jobs/import-url", {"url": "http://127.0.0.1:8765/api/health", "auto_apply_now": False})
        assert st_ssrf == 400, st_ssrf
        st_meta, _ = alice.req("POST", "/api/jobs/career-sites", {"url": "http://169.254.169.254/latest/meta-data/"})
        assert st_meta == 400, st_meta

        # Regression check: "Software Developer" matches "software engineer" title & cover letter formatting helpers
        from types import SimpleNamespace
        from backend.services.matcher import _availability_note, _trim_bullet, score_job
        sc_dev, _, _ = score_job(
            {"title": ".NET & Angular Software Developer", "description": "ERP and SQL software development", "location": "Kochi"},
            ["erp", "sql", "python"],
            ["software engineer"],
            [],
            [],
            max_exp=3,
        )
        assert sc_dev is not None and sc_dev >= 40, sc_dev
        _, avail_fmt, _ = _availability_note(SimpleNamespace(availability_note="available immediately", location="Kochi"), {})
        assert avail_fmt == "I am available immediately.", avail_fmt
        trimmed = _trim_bullet("Develop enterprise Odoo ERP modules tailored to client workflows including comprehensive jewellery management systems", 80)
        assert len(trimmed) <= 81 and trimmed.endswith(".") and not trimmed.endswith("w."), trimmed

        # 7r. Daily (24h) skip/fail recheck + discard + scan re-entry lifecycle
        from datetime import timedelta
        from backend.database import SessionLocal as _Sess
        from backend.models import BouncedEmail, JobListing as _JL, UserAutopilotState as _UAP, UserDismissedJob as _UDJ, UserJob as _UJ, UserProfile as _UP, utcnow as _utcnow
        from backend.services.outreach import recheck_skipped_and_failed_jobs
        from backend.services.scraper import fetch_and_score_for_user

        st_me, me_a = alice.req("GET", "/api/auth/me")
        assert st_me == 200, st_me
        alice_uid = me_a["user"]["id"]
        with _Sess() as sdb:
            prof_a = sdb.query(_UP).filter(_UP.user_id == alice_uid).first()
            jl_rec = _JL(source="remotive", ext_id="recheck-rec-1", title="Python Developer", company="ValidHire", location="Remote", url="https://remotive.com/r/1", description="Python FastAPI SQL role", email="hr@validhire.example")
            jl_dead = _JL(source="infopark", ext_id="recheck-dead-1", title="Python Engineer", company="DeadPark", location="Infopark Kochi", url="https://infopark.in/company-jobs/details/999", description="Python role", email="dead@deadpark.example")
            jl_dead_skip = _JL(source="infopark", ext_id="recheck-dead-skip-1", title="Python Engineer", company="NoMailPark", location="Infopark Kochi", url="https://infopark.in/company-jobs/details/998", description="Python role", email="")
            jl_closed = _JL(source="remotive", ext_id="recheck-closed-1", title="Python Developer", company="ClosedCo", location="Remote", url="https://remotive.com/r/3", description="Applications are now closed for this role.", email="hr@closedco.example")
            sdb.add_all([jl_rec, jl_dead, jl_dead_skip, jl_closed])
            sdb.flush()
            sdb.add(BouncedEmail(user_id=alice_uid, email="dead@deadpark.example", reason="550 unknown"))
            uj_rec = _UJ(user_id=alice_uid, job_id=jl_rec.id, score=70.0, status="skip", notes="[Auto-Skipped: old threshold]")
            uj_dead = _UJ(user_id=alice_uid, job_id=jl_dead.id, score=72.0, status="bounced", cover_letter="Verbose old draft " * 20, notes="bounced")
            uj_dead_skip = _UJ(user_id=alice_uid, job_id=jl_dead_skip.id, score=71.0, status="skip", notes="[Auto-Archived: unreachable]")
            uj_closed = _UJ(user_id=alice_uid, job_id=jl_closed.id, score=75.0, status="skip", notes="old skip")
            sdb.add_all([uj_rec, uj_dead, uj_dead_skip, uj_closed])
            sdb.commit()
            id_rec, id_dead, id_dead_skip, id_closed = uj_rec.id, uj_dead.id, uj_dead_skip.id, uj_closed.id
            jl_dead_skip_id, jl_closed_id = jl_dead_skip.id, jl_closed.id

            # First non-forced check runs because last_recheck_at is empty
            r1 = recheck_skipped_and_failed_jobs(sdb, alice_uid, prof_a, force=False, allow_probe=False, check_mx=False)
            assert r1["due"] is True and r1["recovered"] >= 1 and r1["discarded"] >= 2 and r1["bounced_kept"] >= 1, r1
            assert id_rec in r1["recovered_ids"], r1
            assert sdb.query(_UJ).filter(_UJ.id == id_rec).first().status == "new"
            # Bounced job stays preserved in compacted form (never silently deleted)
            kept_bounced = sdb.query(_UJ).filter(_UJ.id == id_dead).first()
            assert kept_bounced is not None and kept_bounced.status == "bounced" and kept_bounced.cover_letter == ""
            # Unapply-able skipped jobs move to compact UserDismissedJob
            assert sdb.query(_UJ).filter(_UJ.id == id_dead_skip).first() is None
            assert sdb.query(_UJ).filter(_UJ.id == id_closed).first() is None
            assert sdb.query(_UDJ).filter(_UDJ.user_id == alice_uid, _UDJ.job_id == jl_dead_skip_id).first() is not None

            # Within 24h, force=False is skipped cleanly
            r2 = recheck_skipped_and_failed_jobs(sdb, alice_uid, prof_a, force=False, allow_probe=False, check_mx=False)
            assert r2["due"] is False and r2["checked"] == 0, r2

            # Future scan with unchanged dismissed dead job does NOT re-add it
            es_a = json.loads(prof_a.enabled_sources_json or "[]")
            if "infopark" not in es_a:
                es_a.append("infopark")
                prof_a.enabled_sources_json = json.dumps(es_a)
            prof_a.verify_mx = False
            sdb.commit()
            f_unch = fetch_and_score_for_user(sdb, alice_uid, prof_a, {}, use_cache_only=True)
            assert f_unch["diagnostics"]["dismissed_unchanged"] >= 2, f_unch
            assert sdb.query(_UJ).filter(_UJ.user_id == alice_uid, _UJ.job_id == jl_dead_skip_id).first() is None

            # Now simulate jl_dead_skip getting a valid apply-able HR email -> next scan brings it back cleanly!
            dead_l = sdb.query(_JL).filter(_JL.id == jl_dead_skip_id).first()
            dead_l.email = "careers@deadpark.example"
            sdb.commit()
            f_back = fetch_and_score_for_user(sdb, alice_uid, prof_a, {}, use_cache_only=True)
            assert f_back["diagnostics"]["rechecked_returned"] >= 1, f_back
            restored = sdb.query(_UJ).filter(_UJ.user_id == alice_uid, _UJ.job_id == jl_dead_skip_id).first()
            assert restored is not None and restored.status == "new", restored

            # Simulate jl_closed changing email while STILL closed -> evaluated, fails applyability, and stays discarded!
            cl_l = sdb.query(_JL).filter(_JL.id == jl_closed_id).first()
            cl_l.email = "jobs@closedco.example"
            sdb.commit()
            f_cl = fetch_and_score_for_user(sdb, alice_uid, prof_a, {}, use_cache_only=True)
            assert f_cl["diagnostics"]["rechecked_discarded"] >= 1, f_cl
            assert sdb.query(_UJ).filter(_UJ.user_id == alice_uid, _UJ.job_id == jl_closed_id).first() is None

            # Also verify API endpoint POST /api/outreach/recheck-skipped works
            ap_row = sdb.query(_UAP).filter(_UAP.user_id == alice_uid).first()
            ap_row.last_recheck_at = (_utcnow() - timedelta(hours=25)).isoformat(timespec="seconds")
            sdb.commit()
            r3 = recheck_skipped_and_failed_jobs(sdb, alice_uid, prof_a, force=False, allow_probe=False, check_mx=False)
            assert r3["due"] is True, r3

        st_rc, rc_api = alice.req("POST", "/api/outreach/recheck-skipped")
        assert st_rc == 200 and rc_api.get("ok") and rc_api.get("due") is True, (st_rc, rc_api)

        # Regression checks: bounced job recovered to web clears stale bounced listing email; manual skip with invalid email stays discarded; follow-ups exclude US-only & non-HR belonging@
        from backend.services.outreach import follow_ups_today_count, get_due_followup_jobs, is_non_hr_email
        assert is_non_hr_email("belonging@example.io") is True
        with _Sess() as sdb:
            prof_a = sdb.query(_UP).filter(_UP.user_id == alice_uid).first()
            jl_web_b = _JL(source="company_careers", ext_id="web-b-1", title="Python Developer", company="PortalCo", location="Remote", url="https://portalco.example/jobs/1", apply_url="https://portalco.example/apply/1", description="Python role", email="badb@portalco.example")
            jl_man_skip = _JL(source="company_careers", ext_id="man-sk-1", title="Python Developer", company="SkipCo", location="Remote", url="https://skipco.example/jobs/1", apply_url="https://skipco.example/apply/1", description="Python role", email="bounced@skipco.example")
            jl_us_fu = _JL(source="remotive", ext_id="us-fu-1", title="Software Engineer - US Only", company="USOnlyCo", location="Remote", url="https://us.example/1", description="US work auth required", email="hr@usonly.example")
            sdb.add_all([jl_web_b, jl_man_skip, jl_us_fu])
            sdb.flush()
            sdb.add_all([
                BouncedEmail(user_id=alice_uid, email="badb@portalco.example", reason="bounce"),
                BouncedEmail(user_id=alice_uid, email="bounced@skipco.example", reason="bounce"),
            ])
            uj_wb = _UJ(user_id=alice_uid, job_id=jl_web_b.id, score=70.0, status="bounced", notes="[Bounce-Analyzed]")
            uj_ms = _UJ(user_id=alice_uid, job_id=jl_man_skip.id, score=70.0, status="skip", notes="manual skip")
            uj_fu = _UJ(user_id=alice_uid, job_id=jl_us_fu.id, score=70.0, status="applied", applied_at=_utcnow() - timedelta(days=7), follow_up_at=None)
            sdb.add_all([uj_wb, uj_ms, uj_fu])
            sdb.commit()
            wb_id, ms_id, fu_id = uj_wb.id, uj_ms.id, uj_fu.id
            r_reg = recheck_skipped_and_failed_jobs(sdb, alice_uid, prof_a, force=True, allow_probe=False, check_mx=False)
            assert wb_id in r_reg["recovered_ids"], r_reg
            assert sdb.query(_JL).filter(_JL.id == jl_web_b.id).first().email == ""
            assert sdb.query(_UJ).filter(_UJ.id == ms_id).first() is None
            due_ids = [u.id for u, _ in get_due_followup_jobs(sdb, alice_uid, profile=prof_a)]
            assert fu_id not in due_ids, due_ids
            assert follow_ups_today_count(sdb, alice_uid) == 0

        # 7l. Minimal storage compression, permanent compacted bounced records per user, and incremental UID reply filtering
        from unittest.mock import patch
        from backend.services.storage import pack_resume_blob, unpack_resume_blob
        from backend.services.outreach import check_user_replies

        sample_blob = ("Python FastAPI React Developer experience metrics " * 80).encode("utf-8")
        packed_blob = pack_resume_blob(sample_blob)
        assert len(packed_blob) < len(sample_blob) * 0.25, f"Expected strong compression, got {len(packed_blob)}/{len(sample_blob)}"
        assert unpack_resume_blob(packed_blob) == sample_blob

        st_st, storage_res = alice.req("GET", "/api/profile/storage")
        assert st_st == 200 and storage_res.get("ok") is True and "bounced_jobs_kept" in storage_res, (st_st, storage_res)
        st_cmp, cmp_res = alice.req("POST", "/api/profile/compact-storage", {})
        assert st_cmp == 200 and cmp_res.get("ok") is True, (st_cmp, cmp_res)
        # Verify a brand-new user can register, upload their own resume, and stay cleanly isolated without IMAP set
        carol = Client(base)
        st_cr, cr_res = carol.req("POST", "/api/auth/register", {"full_name": "Carol Mobile", "email": "carol@example.com", "password": "Password123!"})
        assert st_cr == 200 and cr_res.get("ok") is True, (st_cr, cr_res)
        st_cst, cst_res = carol.req("GET", "/api/profile/storage")
        assert st_cst == 200 and cst_res["bounced_jobs_kept"] == 0 and cst_res["user_jobs_count"] == 0, cst_res
        st_wr_c, wr_c = carol.req("POST", "/api/outreach/watch-replies", {})
        assert st_wr_c == 200 and wr_c.get("ok") is True and wr_c.get("skipped") is True, (st_wr_c, wr_c)

        st_wr, wr_res = alice.req("POST", "/api/outreach/watch-replies", {})
        assert st_wr == 200 and isinstance(wr_res, dict), (st_wr, wr_res)

        with _Sess() as sdb:
            prof_a = sdb.query(_UP).filter(_UP.user_id == alice_uid).first()
            # Unrecoverable bounced job MUST stay preserved in UserJob with compacted draft blobs
            jl_perm_b = _JL(source="infopark", ext_id="perm-b-1", title="Python Developer", company="DeadBounceCo", location="Remote", url="https://infopark.in/jobs/dead", description="Python dev", email="bad-perm@deadbounce.example")
            jl_sent_rep = _JL(source="company_careers", ext_id="rep-uid-1", title="FastAPI Backend Engineer", company="SwiftReplyTech", location="Remote", url="https://swiftreply.example/jobs/1", description="Python FastAPI", email="hr@swiftreply.example")
            sdb.add_all([jl_perm_b, jl_sent_rep])
            sdb.flush()
            sdb.add(BouncedEmail(user_id=alice_uid, email="bad-perm@deadbounce.example", reason="user unknown"))
            uj_pb = _UJ(
                user_id=alice_uid,
                job_id=jl_perm_b.id,
                score=72.0,
                status="bounced",
                cover_letter="Long draft letter " * 30,
                email_subject="Application",
                fit_reason="Skills fit",
                notes="[Bounce-Analyzed]",
            )
            uj_rep = _UJ(
                user_id=alice_uid,
                job_id=jl_sent_rep.id,
                score=88.0,
                status="applied",
                applied_at=_utcnow(),
                message_id="<msg-swift-1@pinghr>",
            )
            sdb.add_all([uj_pb, uj_rep])
            sdb.commit()
            pb_id, rep_id = uj_pb.id, uj_rep.id

            r_keep = recheck_skipped_and_failed_jobs(sdb, alice_uid, prof_a, force=True, allow_probe=False, check_mx=False)
            assert r_keep.get("bounced_kept", 0) >= 1, r_keep
            kept_row = sdb.query(_UJ).filter(_UJ.id == pb_id).first()
            assert kept_row is not None and kept_row.status == "bounced", kept_row
            assert kept_row.cover_letter == "" and kept_row.email_subject == "" and kept_row.fit_reason == "", "Expected compacted bounced row"

            # Verify Carol still has clean empty bounced list isolated from Alice
            assert sdb.query(BouncedEmail).filter(BouncedEmail.user_id == cr_res["user"]["id"]).count() == 0

            # Test incremental IMAP UID reply check + header pre-filter (personal mail body never downloaded!)
            prof_a.smtp_user = "alice.sender@example.com"
            ap_a = sdb.query(_UAP).filter(_UAP.user_id == alice_uid).first()
            ap_a.last_reply_uid = 0
            sdb.commit()

            fetched_bodies = []

            class _MockIMAP:
                def __init__(self, *args, **kwargs):
                    self.round = 0
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def login(self, u, p):
                    return ("OK", [b"logged in"])
                def select(self, mbox, readonly=True):
                    return ("OK", [b"2"])
                def response(self, code):
                    return (code, [b"999111"])
                def uid(self, cmd, *args):
                    if cmd == "search":
                        q = str(args[-1])
                        if "UID 12:" in q:
                            return ("OK", [b"12"])
                        return ("OK", [b"10 11"])
                    if cmd == "fetch":
                        uid_val = args[0].decode() if isinstance(args[0], bytes) else str(args[0])
                        spec = args[1]
                        if "HEADER.FIELDS" in spec:
                            if uid_val == "10":
                                hdr = b"From: Amazon Promo <deals@shop.example>\r\nSubject: Weekend Sale!\r\nDate: Sat, 12 Dec 2026 10:00:00 +0000\r\n\r\n"
                            elif uid_val == "11":
                                hdr = b"From: Recruiter <hr@swiftreply.example>\r\nSubject: Interview Invitation - FastAPI Backend Engineer\r\nIn-Reply-To: <msg-swift-1@pinghr>\r\nDate: Sat, 12 Dec 2026 10:05:00 +0000\r\n\r\n"
                            else:
                                hdr = b"From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r\nSubject: Delivery Status Notification (Failure)\r\nDate: Sat, 12 Dec 2026 10:06:00 +0000\r\n\r\n"
                            return ("OK", [(b"hdr", hdr)])
                        fetched_bodies.append(uid_val)
                        if uid_val == "11":
                            raw_msg = (
                                b"From: Recruiter <hr@swiftreply.example>\r\n"
                                b"Subject: Interview Invitation - FastAPI Backend Engineer\r\n"
                                b"In-Reply-To: <msg-swift-1@pinghr>\r\n\r\n"
                                b"Hi Alice, could we schedule a technical interview on https://calendly.com/swiftreply/tech ?"
                            )
                        else:
                            raw_msg = (
                                b"From: mailer-daemon@googlemail.com\r\n"
                                b"Subject: Delivery Status Notification (Failure)\r\n\r\n"
                                b"Address not found: bad-perm@deadbounce.example"
                            )
                        return ("OK", [(b"body", raw_msg)])

            with patch("backend.services.outreach.imaplib.IMAP4_SSL", _MockIMAP):
                res_1 = check_user_replies(sdb, alice_uid, prof_a, {"smtp_password": "app-pw"}, incremental=False, refresh_only_replied=True)
                assert fetched_bodies == ["11"], f"Should skip unrelated email 10 body! Fetched: {fetched_bodies}"
                assert res_1["new_replies"] == 1 and res_1["matched"] == 1, res_1
                rep_row = sdb.query(_UJ).filter(_UJ.id == rep_id).first()
                assert rep_row.status == "interview" and "INTERVIEW" in rep_row.notes, (rep_row.status, rep_row.notes)
                ap_ref = sdb.query(_UAP).filter(_UAP.user_id == alice_uid).first()
                assert ap_ref.last_reply_uid == 11 and ap_ref.imap_uid_validity == "999111"

                # Subsequent incremental delta poll should query UID 12:* and immediately catch uid 12
                res_2 = check_user_replies(sdb, alice_uid, prof_a, {"smtp_password": "app-pw"}, incremental=True, refresh_only_replied=True)
                assert fetched_bodies == ["11", "12"], f"Expected only new delta uid 12, got {fetched_bodies}"
                assert res_2["incremental"] is True and res_2["matched"] == 1, res_2
                assert sdb.query(_UAP).filter(_UAP.user_id == alice_uid).first().last_reply_uid == 12

            # 7m. Sent Mail IMAP header+body sync & Job ID / date-aware dedupe (never blocks new Job IDs or different roles!)
            from datetime import datetime as _dt
            from backend.services.outreach import (
                sync_user_sent_mail,
                apply_user_jobs_batch,
                reconcile_queue_with_sent_history,
                classify_reply_stage,
                classify_reply_kind,
            )
            from backend.services.storage import export_user_sync_bundle, import_user_sync_bundle

            jl_dup_sent = _JL(source="infopark", ext_id="dup-sent-1", title="Backend Python Engineer", company="AlreadyEmailedCo", location="Kochi", url="https://infopark.in/jobs/881", description="Python FastAPI role", email="hr@alreadyemailed.example", posted="09-12-2026")
            jl_dup_sync = _JL(source="company_careers", ext_id="dup-sync-1", title="Full Stack Developer", company="SyncedLocalCo", location="Remote", url="https://syncedlocal.example/jobs/2", description="Python React", email="talent@syncedlocal.example", posted="2026-12-10")
            sdb.add_all([jl_dup_sent, jl_dup_sync])
            sdb.flush()
            uj_dup_sent = _UJ(user_id=alice_uid, job_id=jl_dup_sent.id, score=85.0, status="new")
            uj_dup_sync = _UJ(user_id=alice_uid, job_id=jl_dup_sync.id, score=84.0, status="new")
            sdb.add_all([uj_dup_sent, uj_dup_sync])
            sdb.commit()
            id_dup_sent, id_dup_sync = uj_dup_sent.id, uj_dup_sync.id

            import imaplib
            from backend.services.outreach import _decode_imap_body_snippet, _imap_batch_fetch, _quote_imap_mailbox

            assert _quote_imap_mailbox("[Gmail]/Sent Mail") == '"[Gmail]/Sent Mail"'
            assert _quote_imap_mailbox('"[Gmail]/Sent Mail"') == '"[Gmail]/Sent Mail"'

            qp_text = _decode_imap_body_snippet(b"Hi Acme=20Hiring Team,\r\nApplying=20for=20=\r\nPython")
            assert "Hi Acme Hiring Team" in qp_text and "Applying for Python" in qp_text, (
                f"Unexpected quoted-printable decode: {qp_text!r}"
            )

            class _BatchMockIMAP:
                def __init__(self):
                    self.calls = []

                def uid(self, cmd, *args):
                    self.calls.append((cmd, *args))
                    return (
                        "OK",
                        [
                            (b"1 (UID 301 BODY.PEEK[TEXT]<0> {24}", b"Hi Acme=20Team"),
                            b")",
                            (b"2 (BODY.PEEK[TEXT]<0> {24}", b"Hello Beta=20Team"),
                            b" UID 302)",
                        ],
                    )

            batch_mail = _BatchMockIMAP()
            batched = _imap_batch_fetch(batch_mail, [b"301", b"302"], "(UID BODY.PEEK[TEXT]<0.2500>)", chunk_size=80)
            assert len(batch_mail.calls) == 1, f"Expected 1 batched IMAP call, got {batch_mail.calls}"
            assert _decode_imap_body_snippet(batched.get(301, b"")) == "Hi Acme Team", f"Unexpected 301: {batched}"
            assert _decode_imap_body_snippet(batched.get(302, b"")) == "Hello Beta Team", f"Unexpected 302: {batched}"

            class _MockSentIMAP:
                def __init__(self, *args, **kwargs):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def login(self, u, p):
                    return ("OK", [b"ok"])
                def list(self):
                    return ("OK", [b'(\\Sent) "/" "[Gmail]/Sent Mail"'])
                def select(self, mbox, readonly=True):
                    if not (isinstance(mbox, str) and mbox.startswith('"') and mbox.endswith('"')):
                        raise imaplib.IMAP4.error("EXAMINE command error: BAD [b'Could not parse command']")
                    return ("OK", [b"2"])
                def uid(self, cmd, *args):
                    if cmd == "search":
                        return ("OK", [b"201 202"])
                    uid_val = args[0].decode() if isinstance(args[0], bytes) else str(args[0])
                    if len(args) >= 2 and "TEXT" in str(args[1]):
                        return ("OK", [(b"body", b"Hi AlreadyEmailedCo Hiring Team,\r\n\r\nApplying for Backend Python Engineer at AlreadyEmailedCo.")])
                    if uid_val == "201":
                        hdr = b"To: hr@alreadyemailed.example\r\nSubject: Application for Backend Python Engineer at AlreadyEmailedCo\r\nDate: Fri, 11 Dec 2026 09:00:00 +0000\r\n\r\n"
                    else:
                        hdr = b"To: mom@gmail.com\r\nSubject: Weekend dinner plans\r\nDate: Fri, 11 Dec 2026 09:05:00 +0000\r\n\r\n"
                    return ("OK", [(b"hdr", hdr)])

            with patch("backend.services.outreach.imaplib.IMAP4_SSL", _MockSentIMAP):
                s_res = sync_user_sent_mail(sdb, alice_uid, prof_a, {"smtp_password": "app-pw"}, days=180)
                assert s_res["mailbox"] == "[Gmail]/Sent Mail" and s_res["queue_marked_applied"] >= 1, s_res
                assert sdb.query(_UJ).filter(_UJ.id == id_dup_sent).first().status == "applied"

            # Export from Alice and import into Carol (simulating local DB -> deployed Vercel/Render website!)
            carol_uid = cr_res["user"]["id"]
            uj_c1 = _UJ(user_id=carol_uid, job_id=jl_dup_sent.id, score=85.0, status="new")
            uj_c2 = _UJ(user_id=carol_uid, job_id=jl_dup_sync.id, score=84.0, status="new")
            sdb.add_all([uj_c1, uj_c2])
            sdb.query(_UJ).filter(_UJ.id == id_dup_sync).first().status = "applied"
            sdb.commit()

            alice_bundle = export_user_sync_bundle(sdb, alice_uid)
            assert any(j["company"] == "SyncedLocalCo" and j["status"] == "applied" for j in alice_bundle["jobs"])
            imp_res = import_user_sync_bundle(sdb, carol_uid, alice_bundle)
            assert imp_res["jobs_updated"] >= 1 or imp_res["queue_marked_applied"] >= 1, imp_res
            assert sdb.query(_UJ).filter(_UJ.id == uj_c1.id).first().status == "applied"
            assert sdb.query(_UJ).filter(_UJ.id == uj_c2.id).first().status == "applied"

            # Prepare Carol's email sending setup (mock actual HTTP send) to test Job ID + date rules
            prof_c = sdb.query(_UP).filter(_UP.user_id == carol_uid).first()
            prof_c.smtp_user = "carol@example.com"
            prof_c.resume_text = "Carol Python FastAPI Developer"
            prof_c.verify_mx = False
            sdb.commit()

            # Case A: Same company + same role + OLDER posted date (or missing date e.g. Cyberpark) -> MUST be skipped!
            jl_old_repost = _JL(source="infopark", ext_id="old-dup-2", title="Backend Python Engineer", company="AlreadyEmailedCo", location="Kochi", url="https://infopark.in/jobs/882", description="Python role", email="hr@alreadyemailed.example", posted="10-12-2026")
            jl_missing_dt = _JL(source="cyberpark", ext_id="cyber-dup-1", title="Backend Python Engineer", company="AlreadyEmailedCo", location="Kozhikode", url="https://ulcyberpark.com/job_vacancy?job_id=901", description="Python role", email="hr@alreadyemailed.example", posted="")
            # Case B: Same company + same role + SAME HR email + NEW Job ID posted AFTER Dec 11 -> MUST be allowed!
            jl_new_id_today = _JL(source="infopark", ext_id="new-opening-999", title="Backend Python Engineer", company="AlreadyEmailedCo", location="Kochi", url="https://infopark.in/jobs/999", description="Python FastAPI", email="hr@alreadyemailed.example", posted="13-12-2026")
            # Case C: Same HR email + DIFFERENT role -> MUST be allowed!
            jl_diff_role = _JL(source="infopark", ext_id="diff-role-777", title="React Frontend Developer", company="AlreadyEmailedCo", location="Kochi", url="https://infopark.in/jobs/777", description="React JS", email="hr@alreadyemailed.example", posted="11-12-2026")
            sdb.add_all([jl_old_repost, jl_missing_dt, jl_new_id_today, jl_diff_role])
            sdb.flush()

            uj_old_repost = _UJ(user_id=carol_uid, job_id=jl_old_repost.id, score=80.0, status="new")
            uj_missing_dt = _UJ(user_id=carol_uid, job_id=jl_missing_dt.id, score=80.0, status="new")
            # Simulate a falsely-marked legacy synced job for jl_new_id_today -> reconcile must restore it to 'new'!
            uj_new_id_today = _UJ(
                user_id=carol_uid, job_id=jl_new_id_today.id, score=88.0, status="applied",
                applied_at=_dt(2026, 12, 11, 9, 0), notes="[Synced: already applied via mail/local history]",
            )
            uj_diff_role = _UJ(user_id=carol_uid, job_id=jl_diff_role.id, score=82.0, status="new")
            sdb.add_all([uj_old_repost, uj_missing_dt, uj_new_id_today, uj_diff_role])
            sdb.commit()

            rec_fix = reconcile_queue_with_sent_history(sdb, carol_uid)
            assert rec_fix["restored_to_queue"] >= 1 and rec_fix["marked_applied"] >= 2, rec_fix
            sdb.refresh(uj_new_id_today)
            sdb.refresh(uj_old_repost)
            sdb.refresh(uj_missing_dt)
            assert uj_new_id_today.status == "new", uj_new_id_today.status
            assert uj_old_repost.status == "applied" and uj_missing_dt.status == "applied"

            # Also verify apply_user_jobs_batch directly skips an unreconciled older duplicate while sending new Job ID & diff role
            jl_old_batch = _JL(source="infopark", ext_id="old-batch-3", title="Backend Python Engineer", company="AlreadyEmailedCo", location="Kochi", url="https://infopark.in/jobs/883", description="Python role", email="hr@alreadyemailed.example", posted="11-12-2026")
            sdb.add(jl_old_batch)
            sdb.flush()
            uj_old_batch = _UJ(user_id=carol_uid, job_id=jl_old_batch.id, score=80.0, status="new")
            sdb.add(uj_old_batch)
            sdb.commit()

            with patch("backend.services.outreach._https_email_request", return_value={"messageId": "msg-test-1"}) as mock_http:
                b_res = apply_user_jobs_batch(
                    sdb, carol_uid, prof_c, {"brevo_api_key": "fake-key"},
                    [uj_old_batch.id, uj_new_id_today.id, uj_diff_role.id],
                    verify_mx=False,
                    refresh_content=False,
                )
                sent_ids_out = [x["id"] for x in b_res["sent"]]
                skipped_ids_out = [x["id"] for x in b_res["skipped"]]
                assert uj_old_batch.id in skipped_ids_out, b_res
                assert uj_new_id_today.id in sent_ids_out and uj_diff_role.id in sent_ids_out, b_res
                sent_bodies = [call.kwargs.get("payload", {}).get("textContent", "") for call in mock_http.call_args_list]
                assert any("Ref: #infopark:new-opening-999" in txt for txt in sent_bodies), sent_bodies

            # Verify Gmail Apps Script Bridge list_sent fallback
            prof_bridge = sdb.query(_UP).filter(_UP.user_id == carol_uid).first()
            with patch("backend.services.outreach._https_email_request", return_value={
                "ok": True,
                "email": "carol@example.com",
                "messages": [{
                    "to": "talent@bridgeco.example",
                    "cc": "",
                    "subject": "Application for Python Developer",
                    "date": "2026-12-10T08:00:00Z",
                    "body_snippet": "Hi BridgeCo Hiring Team, applying for Python Developer at BridgeCo.\nRef: #infopark:bridge-101",
                }],
            }):
                br_res = sync_user_sent_mail(
                    sdb, carol_uid, prof_bridge,
                    {"gmail_bridge_url": "https://script.google.com/macros/s/demo/exec"},
                    days=180,
                )
                assert br_res["scanned_sent"] == 1 and br_res["new_sent_recipients"] == 1, br_res

            # Verify reply classification fixes (auto-ack false rejection, offer/interview phrases)
            assert classify_reply_stage("Thank you for applying", "Thank you for applying. Unfortunately we cannot respond individually.") is None
            assert classify_reply_kind("Thank you for applying", "Thank you for applying. Unfortunately we cannot respond individually.") == "auto_ack"
            assert classify_reply_stage("Next step", "We'd like to schedule a technical discussion / f2f round") == "interview"
            assert classify_reply_stage("Selection update", "We are pleased to select you and share your joining letter") == "offer"
            assert classify_reply_stage("Update", "We regret to inform you we are not moving forward") == "rejected"

        st_exp, exp_api = alice.req("GET", "/api/profile/export-sync")
        assert st_exp == 200 and isinstance(exp_api, dict) and "jobs" in exp_api, (st_exp, type(exp_api))
        st_imp, imp_api = carol.req("POST", "/api/profile/import-sync", exp_api)
        assert st_imp == 200 and imp_api.get("ok") is True, (st_imp, imp_api)

        # 7n. Realistic ATS audit avoids fake 100% on resumes with unquantified bullets / hyphen breaks / padding / wrong JD
        from backend.services.ats_checker import analyze_resume_ats as _analyze_ats
        messy_resume = (
            "JANE DOE\njane@example.com | +91 9876543210 | linkedin.com/in/janedoe | github.com/janedoe\n"
            "SUMMARY\nHardworking fast learner software developer.\n"
            "SKILLS\nPython, Django, FastAPI, PostgreSQL, HTML, CSS, Git, Figma, Photoshop, Premiere Pro\n"
            "EXPERIENCE\nSoftware Developer — FooCorp\nOctober 2025 – april 2026\n"
            "– Worked on backend modules with comprehen-\nsive client workflows and regis-\ntrations.\n"
            "– Implemented database queries for portal views.\n"
            "EDUCATION\nB.Tech Computer Science 2021 – 2025\n"
            "Higher Secondary Class XII 2021 — 78.5%\nSecondary School Class X 2019 — 69.6%\n"
        )
        rep_messy = _analyze_ats(messy_resume, "messy.txt")
        assert rep_messy["overall_score"] < 85, f"Unpolished resume should not score >= 85: {rep_messy}"
        assert any("lowercase month" in c["title"].lower() or "hyphenated" in c["title"].lower() for c in rep_messy["checks"])
        rep_mismatch = _analyze_ats(messy_resume, "messy.txt", job_description="Looking for React, TypeScript, Kubernetes, AWS, Docker, CI/CD engineer.")
        assert rep_mismatch["jd_match"]["score"] < 30 and rep_mismatch["overall_score"] < 65, rep_mismatch

        # 7o. Overleaf LaTeX reverse engineering, ATS-Friendly Gate, Cover Letter PDF & multi-attachment send
        from backend.services.resume_builder import cover_letter_to_pdf_bytes, draft_to_latex, parse_latex_to_draft
        sample_tex = draft_to_latex({**edited_draft, "template": "latex"})
        assert "\\resumeSubheading" in sample_tex and "\\usepackage[none]{hyphenat}" in sample_tex
        parsed_tex_draft = parse_latex_to_draft(sample_tex)
        assert parsed_tex_draft["template"] == "latex"
        assert parsed_tex_draft["personal"]["full_name"] == "Alice Python"
        assert parsed_tex_draft["personal"]["email"] == "alice@example.com"
        assert len(parsed_tex_draft["experience"]) >= 1 and parsed_tex_draft["experience"][0]["company"] == "Acme Cloud"
        assert len(parsed_tex_draft["projects"]) >= 1 and parsed_tex_draft["projects"][0]["name"] == "PingHR Engine"
        latex_text = extract_resume_text(sample_tex.encode("utf-8"), "resume.tex")
        assert "Alice Python" in latex_text and "Acme Cloud" in latex_text
        assert "[leftmargin" not in latex_text and "label=" not in latex_text, latex_text
        rep_latex = _analyze_ats(latex_text, "resume.tex", raw_bytes=sample_tex.encode("utf-8"), job_description="Looking for Python FastAPI Docker engineer")
        assert rep_latex["ats_friendly"] is True and not rep_latex["gate_blockers"]
        assert "alice@example.com" in rep_latex["extracted_summary"]["emails"]
        assert len(rep_latex["extracted_summary"]["date_ranges"]) >= 1

        # Scanned/unstructured resume must be blocked by the ATS-Friendly gate
        rep_blocked = _analyze_ats("Too short without email or sections", "scanned.pdf")
        assert rep_blocked["ats_friendly"] is False and len(rep_blocked["gate_blockers"]) >= 2 and rep_blocked["overall_score"] <= 59

        # API roundtrip for .tex export + /latex/from-draft + /latex/to-draft + latex PDF template
        st_lt, lt_res = alice.req("POST", "/api/resume/latex/from-draft", {"draft": {**edited_draft, "template": "latex"}})
        assert st_lt == 200 and "\\section{Experience}" in lt_res["latex"]
        st_lp, lp_res = alice.req("POST", "/api/resume/latex/to-draft", {"latex": lt_res["latex"]})
        assert st_lp == 200 and lp_res["draft"]["template"] == "latex" and lp_res["ats"]["ats_friendly"] is True
        latex_pdf = draft_to_pdf_bytes({**edited_draft, "template": "latex"})
        assert latex_pdf.startswith(b"%PDF-1.4") and "Alice Python" in extract_resume_text(latex_pdf, "resume.pdf")
        st_ex_tex, ex_tex_body = alice.req("POST", "/api/resume/export", {"draft": edited_draft, "format": "tex"})
        assert st_ex_tex == 200 and "\\documentclass" in str(ex_tex_body)

        # Cover Letter PDF generator + endpoint + multi-attachment Brevo payload check
        prof_sample = SimpleNamespace(full_name="Alice Python", contact_email="alice@example.com", phone="+1 555 234 5678", location="Remote", headline="Backend Engineer", links_json='["https://github.com/alicepython"]')
        cl_pdf = cover_letter_to_pdf_bytes(prof_sample, "Python Engineer", "Acme Corp", "Dear Hiring Team,\n\nI built FastAPI services.\n\nBest,\nAlice")
        assert cl_pdf.startswith(b"%PDF-1.4") and "Acme Corp" in extract_resume_text(cl_pdf, "cover_letter.pdf")

        # Job detail should expose recruiter_dm, linkedin_search_url & downloadable /cover-letter.pdf
        if jobs_a.get("jobs"):
            jid_test = jobs_a["jobs"][0]["id"]
            st_jd, jd_detail = alice.req("GET", f"/api/jobs/{jid_test}")
            assert st_jd == 200 and jd_detail.get("recruiter_dm") and "linkedin.com" in (jd_detail.get("linkedin_search_url") or "")
            with alice.opener.open(f"{alice.base_url}/api/jobs/{jid_test}/cover-letter.pdf", timeout=15) as cl_resp:
                assert cl_resp.status == 200 and cl_resp.read().startswith(b"%PDF-1.4")

        # Verify send_user_email attaches both Resume and Cover_Letter PDF cleanly (Gmail Bridge + Brevo)
        from unittest.mock import patch as _mock_patch
        from backend.database import SessionLocal as _SL
        from backend.models import UserProfile as _UP
        from backend.services.outreach import send_user_email as _send_user_email
        with _SL() as sdb2:
            prof_s = sdb2.query(_UP).filter(_UP.resume_text != "").first()
            assert prof_s is not None
            captured_payloads = []
            def _fake_https(url, headers, payload=None):
                captured_payloads.append((url, payload))
                return {"ok": True, "messageId": "<multi@test>"}
            with _mock_patch("backend.services.outreach._https_email_request", side_effect=_fake_https):
                # 1) Gmail Bridge multi-attachment + backward-compat single attachment fields
                prof_s.email_provider = "gmail_bridge"
                _send_user_email(
                    sdb2, prof_s.user_id, prof_s,
                    {"gmail_bridge_url": "https://script.google.com/macros/s/demo/exec"},
                    "hr@testcorp.com", "Backend Engineer",
                    "Hello HR,\n\nPlease find my resume and cover letter attached.",
                    extra_attachments=[(cl_pdf, "Cover_Letter_TestCorp.pdf", "pdf")],
                )
                # 2) Brevo multi-attachment
                prof_s.email_provider = "brevo"
                _send_user_email(
                    sdb2, prof_s.user_id, prof_s, {"brevo_api_key": "fake-brevo"}, "hr@testcorp.com", "Backend Engineer",
                    "Hello HR,\n\nPlease find my resume and cover letter attached.",
                    extra_attachments=[(cl_pdf, "Cover_Letter_TestCorp.pdf", "pdf")],
                )
            assert len(captured_payloads) == 2
            gb_payload = captured_payloads[0][1]
            br_payload = captured_payloads[1][1]
            assert len(gb_payload["attachments"]) == 2 and gb_payload["attachments"][1]["name"] == "Cover_Letter_TestCorp.pdf"
            assert gb_payload["attachment_name"] == gb_payload["attachments"][0]["name"]
            assert len(br_payload["attachment"]) == 2 and br_payload["attachment"][1]["name"] == "Cover_Letter_TestCorp.pdf"

        # 7p. Per-job safe resume tailoring, ATS Gate fallback, /tailored-resume.pdf & batch outreach attachment
        from backend.services.resume_builder import build_tailored_resume_for_job, tailor_draft_for_job
        multi_draft = {
            **edited_draft,
            "skills": [
                {"category": "Core", "items": ["Python", "FastAPI", "Django", "React", "TypeScript", "Docker", "PostgreSQL"]},
            ],
            "projects": [
                {
                    "name": "FastAPI Pipeline",
                    "tech": "Python, FastAPI, PostgreSQL",
                    "link": "",
                    "bullets": ["Processed 10,000+ daily async jobs with 99.9% uptime."],
                },
                {
                    "name": "React Dashboard UI",
                    "tech": "React, TypeScript, Docker",
                    "link": "",
                    "bullets": ["Built interactive analytics dashboard cutting load time by 40%."],
                },
            ],
        }
        prof_tailor = SimpleNamespace(
            full_name="Alice Python",
            contact_email="alice@example.com",
            phone="+1 555 234 5678",
            location="Remote",
            headline="Software Engineer",
            custom_skills_json='["react", "typescript", "docker"]',
            resume_skills_json='["python", "fastapi", "postgresql"]',
            github_cache_json='{"skills": ["docker"]}',
            links_json='["https://github.com/alicepython"]',
            resume_draft_json=json.dumps(multi_draft),
            resume_filename="alice.pdf",
            resume_text="Alice Python React TypeScript FastAPI",
            tailor_resume_per_job=True,
        )
        t_draft, t_changes, t_note = tailor_draft_for_job(
            prof_tailor,
            multi_draft,
            job_title="Frontend React Developer",
            company="VisualLabs",
            job_description="We need React, TypeScript, Docker frontend skills plus Rust and SAP experience.",
            matched_skills=["react", "typescript"],
        )
        assert t_draft["projects"][0]["name"] == "React Dashboard UI", f"Expected React project ranked first: {t_draft['projects']}"
        assert "Docker" in t_draft["experience"][0]["bullets"][0] or "React" in t_draft["experience"][0]["bullets"][0], t_draft["experience"][0]["bullets"]
        assert t_draft["skills"][0]["items"][0].lower() in ("react", "typescript", "docker")
        # Never invent unverified skills (Rust / SAP)
        flat_sk = " ".join(s.lower() for g in t_draft["skills"] for s in g["items"])
        assert "rust" not in flat_sk and "sap" not in flat_sk and "Acme Cloud" == t_draft["experience"][0]["company"]
        assert "Tailored Resume PDF" in t_note and len(t_changes) >= 2

        # Dense multi-project resume should auto-compact cleanly to 1 page in build_tailored_resume_for_job
        dense_draft = json.loads(json.dumps(multi_draft))
        dense_draft["template"] = "latex"
        for k in range(1, 7):
            dense_draft["projects"].append({
                "name": f"Legacy Tool {k}",
                "tech": "Python, SQL",
                "link": "",
                "bullets": [f"Built internal reporting script #{k} processing 1,000+ monthly records with automated alerts."] * 2,
            })
        prof_dense = SimpleNamespace(**{**prof_tailor.__dict__, "resume_draft_json": json.dumps(dense_draft)})
        dense_built = build_tailored_resume_for_job(
            prof_dense,
            job_title="Frontend React Developer",
            company="VisualLabs",
            job_description="We need React, TypeScript, Docker frontend skills.",
            matched_skills=["react", "typescript"],
            require_ats_gate=True,
        )
        from pypdf import PdfReader as _PdfReader
        import io as _io
        assert dense_built["used_tailored"] is True and len(_PdfReader(_io.BytesIO(dense_built["pdf_bytes"])).pages) == 1, dense_built

        t_built = build_tailored_resume_for_job(
            prof_tailor,
            job_title="Frontend React Developer",
            company="VisualLabs",
            job_description="Looking for React, TypeScript, Docker engineers.",
            matched_skills=["react", "typescript"],
            require_ats_gate=True,
        )
        assert t_built["used_tailored"] is True and t_built["pdf_bytes"].startswith(b"%PDF-1.4")
        assert t_built["filename"] == "Alice_Python_Resume_VisualLabs.pdf"
        assert t_built["ats"]["ats_friendly"] is True

        # Incomplete resume draft safely falls back rather than sending a broken generated PDF
        incomplete_prof = SimpleNamespace(full_name="New", contact_email="", resume_draft_json="", resume_text="Too short", resume_filename="short.txt", tailor_resume_per_job=True)
        t_fallback = build_tailored_resume_for_job(incomplete_prof, "Dev", "NoCo", "Python", require_ats_gate=True)
        assert t_fallback["used_tailored"] is False and t_fallback["pdf_bytes"] is None

        # Live API endpoints: /api/jobs/{id}/tailored-resume.pdf + tailor_resume_per_job toggle in settings
        if jobs_a.get("jobs"):
            jid_t = jobs_a["jobs"][0]["id"]
            st_jd2, jd_det2 = alice.req("GET", f"/api/jobs/{jid_t}")
            assert st_jd2 == 200 and "tailor_note" in jd_det2
            with alice.opener.open(f"{alice.base_url}/api/jobs/{jid_t}/tailored-resume.pdf", timeout=15) as tr_resp:
                tr_raw = tr_resp.read()
                assert tr_resp.status == 200 and tr_raw.startswith(b"%PDF-1.4") and tr_resp.headers.get("X-Resume-Filename")
        st_pt, pt_res = alice.req("PUT", "/api/profile", {"apply": {"tailor_resume_per_job": False}})
        assert st_pt == 200 and pt_res["profile"]["apply"]["tailor_resume_per_job"] is False
        st_pt2, pt_res2 = alice.req("PUT", "/api/profile", {"apply": {"tailor_resume_per_job": True}})
        assert st_pt2 == 200 and pt_res2["profile"]["apply"]["tailor_resume_per_job"] is True

        # Batch send attaches per-job tailored resume PDF + Cover Letter PDF and records note
        from backend.models import JobListing as _JL2, UserJob as _UJ2
        with _SL() as sdb3:
            prof_t3 = sdb3.query(_UP).filter(_UP.resume_text != "").first()
            prof_t3.email_provider = "brevo"
            prof_t3.verify_mx = False
            prof_t3.tailor_resume_per_job = True
            prof_t3.attach_cover_letter_pdf = True
            jl_tailor = _JL2(
                source="company_careers", ext_id="tailor-batch-1", title="Python FastAPI Engineer",
                company="TailorCorp", location="Remote", url="https://tailorcorp.example/jobs/1",
                description="Build FastAPI Docker APIs.", email="careers@tailorcorp.example",
            )
            sdb3.add(jl_tailor)
            sdb3.flush()
            uj_tailor = _UJ2(
                user_id=prof_t3.user_id, job_id=jl_tailor.id, score=90.0,
                matched_skills_json='["python","fastapi","docker"]', status="new",
            )
            sdb3.add(uj_tailor)
            sdb3.commit()
            batch_payloads = []
            def _fake_batch_https(url, headers, payload=None):
                batch_payloads.append(payload)
                return {"messageId": "<tailor-batch@test>"}
            with _mock_patch("backend.services.outreach._https_email_request", side_effect=_fake_batch_https):
                b_out = apply_user_jobs_batch(
                    sdb3, prof_t3.user_id, prof_t3, {"brevo_api_key": "fake-brevo"},
                    [uj_tailor.id], ignore_limit=True, verify_mx=False,
                )
            assert len(b_out["sent"]) == 1 and len(batch_payloads) == 1, b_out
            atts = batch_payloads[0]["attachment"]
            assert len(atts) == 2 and "TailorCorp.pdf" in atts[0]["name"] and "Cover_Letter_TailorCorp.pdf" == atts[1]["name"], atts
            sdb3.refresh(uj_tailor)
            assert "Tailored Resume PDF" in (uj_tailor.notes or ""), uj_tailor.notes

        # 7q. Wrapped PDF bullet un-hyphenation & TECHNICAL PROJECTS / no-company separation into Projects
        from backend.services.resume_builder import parse_resume_to_draft
        wrapped_pdf_text = (
            "AKHIL TEST\nakhil@example.com\n"
            "PROFESSIONAL EXPERIENCE\n"
            "Odoo Developer July 2026 – Present\n"
            "EMPIRE AE Infopark Phase 2, Kochi\n"
            "– Develop enterprise Odoo modules including comprehen-\n"
            "sive jewellery management workflows.\n"
            "– Engineer POS integrations with Arab\n"
            "Financial Services and Pine Labs.\n"
            "Freelance Developer March 2026 – Present\n"
            "Kovax Studio\n"
            "– Shipped client portals.\n"
            "TECHNICAL PROJECTS\n"
            "Sign Sync\n"
            "AI Sign Language Translator (Major Project)\n"
            "– Built bidirectional translation using FastAPI and MediaPipe.\n"
            "Journey Sync\n"
            "Smart Ticketing System\n"
            "– Built MongoDB booking backend.\n"
            "EDUCATION\n"
            "B.Tech Computer Science 2021 – 2025\n"
            "St Joseph College\n"
            "LEADERSHIP & COMMUNITY INVOLVEMENT\n"
            "Campus Lead\n"
            "Mulearn\n"
            "– Scaled campus chapter to state rank #1.\n"
        )
        p_wrap = parse_resume_to_draft(SimpleNamespace(resume_text=wrapped_pdf_text, full_name="Akhil Test", contact_email="akhil@example.com"))
        assert len(p_wrap["experience"]) == 3, f"Expected 2 work + 1 college leadership experience, got {p_wrap['experience']}"
        assert p_wrap["experience"][0]["company"] == "EMPIRE AE Infopark Phase 2, Kochi"
        assert "comprehensive jewellery" in p_wrap["experience"][0]["bullets"][0]
        assert "Arab Financial Services" in p_wrap["experience"][0]["bullets"][1]
        assert p_wrap["experience"][2]["role"] == "Campus Lead" and p_wrap["experience"][2]["company"] == "Mulearn", p_wrap["experience"][2]
        proj_names = [pr["name"] for pr in p_wrap["projects"]]
        assert "Sign Sync" in proj_names and "Journey Sync" in proj_names, proj_names
        assert all("Mulearn" not in pr.get("name", "") and "Mulearn" not in pr.get("tech", "") for pr in p_wrap["projects"]), p_wrap["projects"]
        assert all("Mulearn" not in ed.get("details", "") for ed in p_wrap["education"])

        # 7r-latex. Real-world Overleaf LaTeX templates (no \resumeSubheading, itemize[leftmargin=...], tabular*, custom \newcommand, rSection, duplicate URLs)
        real_overleaf_tex = r"""
\documentclass[letterpaper,10pt]{article}
\usepackage{enumitem}
\usepackage[hidelinks]{hyperref}
\newcommand{\workEntry}[4]{\textbf{#1} \hfill #2 \\ \textit{#3}\hfill\textit{#4}}
\begin{document}
\begin{center}
  \textbf{\Huge AKHIL SABU} \\ \vspace{2pt}
  \small python developer \\ \vspace{2pt}
  \small \href{mailto:akhilsabu2052003@gmail.com}{akhilsabu2052003@gmail.com} $|$ +91 8138902541 $|$ Kochi $|$ \href{https://akhilsabu-a.dev/~me--v2}{akhilsabu-a.dev} $|$ \href{https://www.linkedin.com/in/akhil-sabu}{linkedin.com/in/akhil-sabu} $|$ \href{https://github.com/AKHIL001/proj}{github.com/AKHIL001/proj}
\end{center}

\section*{Summary}
Software Engineer experienced in Odoo ERP, FastAPI, and PostgreSQL.

\section{\textcolor{NavyBlue}{Technical Skills}}
\begin{itemize}[leftmargin=0.15in, label={}]
  \small{\item{
    \textbf{Programming Languages}{: Python, JavaScript, XML,
      HTML5, CSS3, SQL} \\
    \textbf{Frameworks \& ERP}{: Odoo, Django, FastAPI}
  }}
\end{itemize}

\section{Experience}
\begin{itemize}[leftmargin=0.15in, label={}]
  \item
    \textbf{Odoo Developer} \hfill July 2026 -- Present \\ % keep comment stripped
    \textit{EMPIRE AE}\hfill\textit{Infopark Phase 2, Kakkanad, Kochi}
    \begin{itemize}[leftmargin=0.2in]
      \item Develop, customize, and deploy enterprise Odoo ERP modules achieving 100\% accuracy.
      \item Engineer POS hardware integrations with Pine Labs terminals.
    \end{itemize}
  \item
    \begin{tabular*}{0.97\textwidth}[t]{l@{\extracolsep{\fill}}r}
      \textbf{Python Full Stack Developer Intern} & Jan 2025 -- Jun 2025 \\
      \textit{Altus Technologies India} & \textit{Kochi, India} \\
    \end{tabular*}
    \begin{itemize}[leftmargin=0.2in]
      \item Built RESTful APIs with Django and PostgreSQL.
    \end{itemize}
  \item
    \workEntry{Freelance Graphic Designer}{March 2026 -- Present}{Kavas Freelance}{Remote}
\end{itemize}

\section{Projects}
\begin{itemize}[leftmargin=0.15in, label={}]
  \item
    \textbf{Sign Sync} $|$ \emph{Python, FastAPI, MediaPipe} \hfill \href{https://github.com/AKHIL001/sign-sync}{GitHub}
    \begin{itemize}[leftmargin=0.2in]
      \item Engineered real-time sign language translator with 94\% accuracy.
    \end{itemize}
\end{itemize}

\section{Education}
\begin{itemize}[leftmargin=0.15in, label={}]
  \item
    \textbf{St. Joseph College} \hfill Palai, Kerala \\
    \textit{B.Tech in Computer Science} \hfill 2021 -- 2025
    \begin{itemize}[leftmargin=0.2in]
      \item CGPA: 8.6/10
    \end{itemize}
\end{itemize}
\end{document}
"""
        real_plain = extract_resume_text(real_overleaf_tex.encode("utf-8"), "main.tex")
        assert "[leftmargin" not in real_plain and "label=" not in real_plain and "NavyBlue" not in real_plain, real_plain
        assert "0.97" not in real_plain and "extracolsep" not in real_plain and "keep comment" not in real_plain, real_plain
        assert "EMPIRE AEInfopark" not in real_plain and "EMPIRE AE | Infopark Phase 2, Kakkanad, Kochi" in real_plain, real_plain

        real_draft = parse_latex_to_draft(real_overleaf_tex)
        assert real_draft["personal"]["full_name"] == "AKHIL SABU", real_draft["personal"]
        assert real_draft["personal"]["headline"] == "python developer", real_draft["personal"]
        assert real_draft["personal"]["location"] == "Kochi", real_draft["personal"]
        assert real_draft["personal"]["email"] == "akhilsabu2052003@gmail.com", real_draft["personal"]
        assert "https://akhilsabu-a.dev/~me--v2" in real_draft["personal"]["links"], real_draft["personal"]["links"]
        li_links = [lk for lk in real_draft["personal"]["links"] if "linkedin.com" in lk.lower()]
        assert len(li_links) == 1, f"Expected deduplicated LinkedIn URL, got {real_draft['personal']['links']}"

        assert len(real_draft["skills"]) == 2 and "SQL" in real_draft["skills"][0]["items"], real_draft["skills"]
        assert len(real_draft["experience"]) == 3, f"Expected 3 experiences (no leftmargin junk), got {real_draft['experience']}"
        e0, e1, e2 = real_draft["experience"]
        assert e0["role"] == "Odoo Developer" and e0["company"] == "EMPIRE AE" and e0["location"] == "Infopark Phase 2, Kakkanad, Kochi", e0
        assert e0["start"] == "July 2026" and e0["end"] == "Present" and len(e0["bullets"]) == 2, e0
        assert "100% accuracy" in e0["bullets"][0], e0
        assert e1["role"] == "Python Full Stack Developer Intern" and e1["company"] == "Altus Technologies India" and e1["location"] == "Kochi, India", e1
        assert e2["role"] == "Freelance Graphic Designer" and e2["company"] == "Kavas Freelance" and e2["start"] == "March 2026", e2
        assert len(real_draft["projects"]) == 1 and real_draft["projects"][0]["name"] == "Sign Sync" and real_draft["projects"][0]["link"] == "https://github.com/AKHIL001/sign-sync", real_draft["projects"]
        assert "GitHub" not in real_draft["projects"][0]["tech"], real_draft["projects"]
        assert len(real_draft["education"]) == 1 and "B.Tech" in real_draft["education"][0]["degree"] and "8.6/10" in real_draft["education"][0]["details"], real_draft["education"]

        # Also check rSection/rSubsection & \resumeSubheading role/company & direct (no outer itemize) format
        rsec_tex = r"""
\begin{document}
\name{Jane Doe}
\address{Bengaluru, India}
\href{mailto:jane@example.com}{jane@example.com} $|$ +91 9876543210 $|$ \href{https://github.com/janedoe}{GitHub}
\begin{rSection}{Experience}
  \begin{rSubsection}{Acme Labs}{Jan 2024 -- Present}{Backend Engineer}{Remote}
    \item Built FastAPI services cutting latency by 40\%.
  \end{rSubsection}
\end{rSection}
\begin{rSection}{Education}
  \begin{rSubsection}{MIT}{2019 -- 2023}{B.S. in Computer Science}{Cambridge, MA}
  \end{rSubsection}
\end{rSection}
\end{document}
"""
        rsec_draft = parse_latex_to_draft(rsec_tex)
        assert rsec_draft["personal"]["full_name"] == "Jane Doe" and rsec_draft["personal"]["location"] == "Bengaluru, India", rsec_draft["personal"]
        assert len(rsec_draft["experience"]) == 1 and rsec_draft["experience"][0]["role"] == "Backend Engineer" and rsec_draft["experience"][0]["company"] == "Acme Labs", rsec_draft["experience"]
        assert len(rsec_draft["education"]) == 1 and rsec_draft["education"][0]["school"] == "MIT", rsec_draft["education"]

        fa_moderncv_tex = r"""
\begin{document}
\name{Akhil}{Sabu}
\phone[mobile]{+91 8138902541}
\faEnvelope[regular] \href{mailto:akhil@example.com}{akhil@example.com} $|$ \faLinkedin \href{https://linkedin.com/in/akhilsabu}{LinkedIn}
\section{Experience}
\cventry{2025 -- Present}{Software Engineer}{Acme Tech}{Kochi}{}{Built distributed FastAPI microservices.}
\section{Projects}
\textbf{Pulse AI} $|$ \emph{Python, React} \hfill \href{https://github.com/akhil/pulse}{GitHub} \\
Built real-time telemetry analyzer processing 10k events per second.
\end{document}
"""
        fa_draft = parse_latex_to_draft(fa_moderncv_tex)
        assert fa_draft["personal"]["full_name"] == "Akhil Sabu", fa_draft["personal"]
        assert "[regular]" not in " ".join([fa_draft["personal"]["headline"], fa_draft["personal"]["email"], fa_draft["personal"]["location"]]), fa_draft["personal"]
        assert fa_draft["experience"][0]["role"] == "Software Engineer" and fa_draft["experience"][0]["company"] == "Acme Tech", fa_draft["experience"]
        assert fa_draft["projects"][0]["name"] == "Pulse AI" and "telemetry analyzer" in (fa_draft["projects"][0]["bullets"] or [""])[0], fa_draft["projects"]

        # 7s. GitHub username/URL normalization, project ranking, and POST /api/resume/github-projects
        from backend.services.matcher import extract_github_username_from_profile, normalize_github_username
        from backend.services.resume_builder import github_projects_to_draft_entries
        assert normalize_github_username("https://github.com/AKHXI1/") == "AKHXI1"
        assert normalize_github_username("@AKHXI1") == "AKHXI1"
        assert extract_github_username_from_profile(SimpleNamespace(github_user="", links_json='["https://github.com/AKHXI1"]', resume_text="")) == "AKHXI1"

        ranked_gh = _parse_github_repos_html("akhxi1", """
        <div id="user-repositories-list"><ul>
          <li class="col-12 d-flex fork"><a itemprop="name codeRepository" href="/akhxi1/someone-else-fork">someone-else-fork</a><span>Forked from other/repo</span><span itemprop="programmingLanguage">Python</span></li>
          <li><a itemprop="name codeRepository" href="/akhxi1/toy-basics">toy-basics</a><span itemprop="programmingLanguage">Python</span></li>
          <li><a itemprop="name codeRepository" href="/akhxi1/sign-language-ai">sign-language-ai</a><p itemprop="description">Major Project AI translator</p><span itemprop="programmingLanguage">Python</span><a class="topic-tag">tensorflow</a><a href="/akhxi1/sign-language-ai/stargazers">5</a></li>
        </ul></div>
        """)
        assert len(ranked_gh["projects"]) == 2 and all("someone-else-fork" != p["name"] for p in ranked_gh["projects"]), ranked_gh["projects"]
        assert ranked_gh["projects"][0]["name"] == "sign-language-ai", ranked_gh["projects"]
        draft_gh_entries = github_projects_to_draft_entries(ranked_gh)
        assert draft_gh_entries[0]["name"] == "Sign Language AI" and "TensorFlow" in draft_gh_entries[0]["tech"], draft_gh_entries[0]
        assert draft_gh_entries[0]["bullets"][0] == "Major Project AI translator.", draft_gh_entries[0]

        with _Sess() as sdb4:
            prof_gh = sdb4.query(_UP).filter(_UP.user_id == alice_uid).first()
            prof_gh.github_user = "akhxi1"
            prof_gh.github_cache_json = json.dumps(ranked_gh)
            sdb4.commit()
        st_ghp, ghp_res = alice.req("POST", "/api/resume/github-projects", {"github_user": "https://github.com/akhxi1", "refresh": False})
        assert st_ghp == 200 and ghp_res["ok"] is True and ghp_res["username"] == "akhxi1", (st_ghp, ghp_res)
        assert len(ghp_res["projects"]) == 2 and ghp_res["projects"][0]["name"] == "Sign Language AI", ghp_res["projects"]
        assert ghp_res["projects"][0]["concept"] and ghp_res["engine"] == "readme_summary", ghp_res["projects"][0]

        # 7t. README summarization, lowercase month capitalization, 1-page Overleaf LaTeX PDF & consistent editor ATS score
        from backend.services.matcher import summarize_github_readme
        from backend.services.resume_builder import draft_to_pdf_bytes, normalize_draft

        readme_sample = """# PingHR Autopilot
![CI](https://img.shields.io/badge/build-passing-green)

> Automated AI job search, resume tailoring, and direct HR email outreach platform.

## Features
- Automatically scores job listings against candidate resumes and GitHub repos.
- Generates tailored single-page ATS-friendly PDF resumes per job description.
```bash
uvicorn backend.main:app
```
"""
        rs = summarize_github_readme("pinghr-autopilot", readme_sample, skills=["Python", "FastAPI"])
        assert rs["readme_found"] is True and "Automated AI job search" in rs["concept"], rs
        assert 1 <= len(rs["summary_lines"]) <= 2, rs
        assert not any("img.shields.io" in ln or "uvicorn" in ln for ln in rs["summary_lines"]), rs

        gh_with_readme = {
            "username": "akhxi1",
            "projects": [{
                "name": "pinghr-autopilot",
                "url": "https://github.com/akhxi1/pinghr-autopilot",
                "description": "",
                "language": "Python",
                "languages": ["Python", "React"],
                "skills": ["FastAPI"],
                "stars": 12,
                "concept": rs["concept"],
                "summary_lines": rs["summary_lines"],
                "readme_found": True,
                "readme_excerpt": rs["readme_excerpt"],
            }],
        }
        readme_entries = github_projects_to_draft_entries(gh_with_readme)
        assert len(readme_entries) == 1 and readme_entries[0]["readme_found"] is True, readme_entries[0]
        assert readme_entries[0]["bullets"] == [x if x.endswith((".", "!", "?")) else x + "." for x in rs["summary_lines"]], readme_entries[0]

        # Lowercase month normalization + Overleaf EMPIRE AE | location split + 1-page LaTeX PDF
        date_norm = normalize_draft({
            "template": "latex",
            "personal": {"full_name": "Akhil Sabu", "email": "akhil@example.com", "phone": "+91 9000000000", "location": "Kochi", "links": ["https://github.com/AKHXI1"]},
            "summary": "Software developer skilled in Python, Odoo ERP, FastAPI, Django, and PostgreSQL.",
            "skills": [
                {"category": "Programming Languages", "items": ["Python", "JavaScript", "SQL", "HTML5", "CSS3"]},
                {"category": "Frameworks & ERP", "items": ["Odoo", "Django", "FastAPI", "React", "Mongoose"]},
            ],
            "experience": [
                {"role": "Odoo Developer", "company": "EMPIRE AE", "location": "Kochi", "start": "july 2026", "end": "present", "bullets": ["Developed enterprise Odoo ERP modules and integrated POS hardware APIs."]},
                {"role": "Python Full Stack Intern", "company": "Altus Technologies", "location": "Remote", "start": "october 2025", "end": "april 2026", "bullets": ["Built Django REST APIs and optimized PostgreSQL queries for internal dashboards."]},
                {"role": "Freelance Developer", "company": "Kavas", "location": "Remote", "start": "march 2026", "end": "present", "bullets": ["Delivered custom automation tools and branding assets for 4 clients."]},
            ],
            "projects": readme_entries,
            "education": [{"degree": "B.Tech in Computer Science", "school": "KTU", "location": "Kerala", "dates": "november 2021 - may 2025", "details": ""}],
        })
        assert date_norm["experience"][0]["start"] == "July 2026" and date_norm["experience"][0]["end"] == "Present", date_norm["experience"][0]
        assert date_norm["experience"][1]["end"] == "April 2026", date_norm["experience"][1]
        assert date_norm["education"][0]["dates"] == "November 2021 - May 2025", date_norm["education"][0]

        split_loc_tex = r"""
\begin{document}
\section{Experience}
\resumeSubheading{Odoo Developer}{july 2026 -- present}{EMPIRE AE | Infopark Phase 2, Kakkanad, Kochi}{}
\resumeItem{Built ERP workflows.}
\end{document}
"""
        parsed_split = parse_latex_to_draft(split_loc_tex)
        assert parsed_split["experience"][0]["company"] == "EMPIRE AE", parsed_split["experience"]
        assert parsed_split["experience"][0]["location"] == "Infopark Phase 2, Kakkanad, Kochi", parsed_split["experience"]
        assert parsed_split["experience"][0]["bullets"] == ["Built ERP workflows."], parsed_split["experience"]

        latex_pdf = draft_to_pdf_bytes(date_norm)
        assert latex_pdf.startswith(b"%PDF-1.4") and b"/Count 1 >>" in latex_pdf and b"/Times-Bold" in latex_pdf and b"/Times-Italic" in latex_pdf, "Expected compact 1-page Overleaf LaTeX PDF with bold & italic fonts"

        # Consistent ATS score between PUT /api/resume/draft, GET /api/resume/draft, and POST /api/resume/ats-preview
        st_put, put_res = alice.req("PUT", "/api/resume/draft", {"draft": date_norm})
        assert st_put == 200 and put_res.get("ats"), (st_put, put_res)
        st_get, get_res = alice.req("GET", "/api/resume/draft")
        assert st_get == 200 and get_res.get("ats"), (st_get, get_res)
        st_prev, prev_res = alice.req("POST", "/api/resume/ats-preview", {"draft": date_norm})
        assert st_prev == 200 and prev_res.get("ats"), (st_prev, prev_res)
        assert put_res["ats"]["overall_score"] == get_res["ats"]["overall_score"] == prev_res["ats"]["overall_score"], (
            put_res["ats"]["overall_score"],
            get_res["ats"]["overall_score"],
            prev_res["ats"]["overall_score"],
        )

        # Migration guard + Overleaf Leadership section goes to Experience, never Projects
        lead_tex = r"""
\begin{document}
\section{Experience}
\resumeSubheading{Odoo Developer}{July 2026 -- Present}{EMPIRE AE}{Kochi}
\resumeItem{Built ERP workflows.}
\section{Projects}
\resumeProjectHeading{\textbf{Sign Sync} $|$ \emph{Python, FastAPI}}{2025}
\resumeItem{Built real-time sign translation.}
\section{Leadership}
\resumeSubheading{Campus Lead \& Department Coordinator}{}{Mulearn}{}
\resumeItem{Led St. Joseph's College of Engineering to #1.}
\end{document}
"""
        lead_draft = parse_latex_to_draft(lead_tex)
        assert len(lead_draft["projects"]) == 1 and lead_draft["projects"][0]["name"] == "Sign Sync", lead_draft["projects"]
        assert len(lead_draft["experience"]) == 2 and lead_draft["experience"][1]["company"] == "Mulearn", lead_draft["experience"]

        migrated = normalize_draft({
            "experience": [{"role": "Odoo Developer", "company": "EMPIRE AE", "start": "July 2026", "end": "Present", "bullets": []}],
            "projects": [
                {"name": "Sign Sync", "tech": "Python, FastAPI", "bullets": ["Built translation engine."]},
                {"name": "Campus Lead & Department Coordinator", "tech": "Mulearn · Leadership", "bullets": ["Led college chapter."]},
                {"name": "Intern & Educator", "tech": "Young Innovators Program (YIP) · Leadership", "bullets": ["Conducted innovation sessions."]},
            ],
        })
        assert len(migrated["projects"]) == 1 and migrated["projects"][0]["name"] == "Sign Sync", migrated["projects"]
        assert len(migrated["experience"]) == 3 and migrated["experience"][1]["company"] == "Mulearn" and migrated["experience"][2]["company"] == "Young Innovators Program (YIP)", migrated["experience"]

        st_ghp_ai, ghp_ai_res = alice.req("POST", "/api/resume/github-project-ai", {
            "name": "Sign Language AI",
            "repo_name": "sign-language-ai",
            "link": "https://github.com/akhxi1/sign-language-ai",
            "tech": "Python, TensorFlow",
            "concept": "Major Project AI translator",
        })
        assert st_ghp_ai == 200 and ghp_ai_res["ok"] is True, (st_ghp_ai, ghp_ai_res)
        assert ghp_ai_res["project"]["link"] == "https://github.com/akhxi1/sign-language-ai" and len(ghp_ai_res["project"]["bullets"]) >= 1, ghp_ai_res

        # 7o. 1-Click ATS Auto-Fix endpoint (school marks, non-SWE tools, action verbs, 1-page fit, metric prompts)
        unoptimized_draft = {
            "template": "modern",
            "accent_color": "#1e3a8a",
            "personal": {
                "full_name": "Akhil Sabu",
                "headline": "Python Developer",
                "email": "akhil@example.com",
                "phone": "+91 8138902941",
                "location": "Kochi",
                "links": ["https://linkedin.com/in/akhxi1/", "https://github.com/AKHXI1"],
            },
            "summary": "I am a hardworking fast learner software developer experienced in Python, Odoo ERP, FastAPI, Django, PostgreSQL, and React web applications across enterprise workflows and API integrations.",
            "skills": [
                {"category": "Engineering", "items": ["Python", "Django", "FastAPI", "PostgreSQL", "React", "Docker", "Git", "Odoo"]},
                {"category": "Design Tools", "items": ["Photoshop", "Illustrator", "Premiere Pro", "After Effects"]},
            ],
            "experience": [
                {
                    "role": "Odoo Developer",
                    "company": "EMPIRE AE",
                    "location": "Kochi",
                    "start": "July 2026",
                    "end": "Present",
                    "bullets": [
                        "Worked on enterprise Odoo ERP modules and Point of Sale integrations.",
                        "API integration with custom backend REST workflows and database models.",
                    ],
                },
                {
                    "role": "Python Full Stack Intern",
                    "company": "Altus Technologies",
                    "location": "Remote",
                    "start": "October 2025",
                    "end": "April 2026",
                    "bullets": [
                        "Responsible for Django REST APIs and PostgreSQL queries for internal dashboards.",
                        "Building responsive frontend views for reporting portals.",
                    ],
                },
            ],
            "projects": [
                {"name": f"Project {i}", "tech": "Python, FastAPI, PostgreSQL", "link": "", "bullets": [f"Worked on module {i} backend endpoints and automated deployments.", f"Helped with data validation and API schema design for module {i}."]}
                for i in range(1, 7)
            ],
            "education": [
                {"degree": "B.Tech in Computer Science", "school": "KTU", "location": "Kerala", "dates": "2021 - 2025", "details": ""},
                {"degree": "Class XII (Higher Secondary)", "school": "CBSE Board", "location": "Kerala", "dates": "2021", "details": "94%"},
                {"degree": "Class X (Secondary School)", "school": "CBSE Board", "location": "Kerala", "dates": "2019", "details": "95%"},
            ],
            "certifications": [],
        }
        st_pre_fix, pre_fix_res = alice.req("POST", "/api/resume/ats-preview", {"draft": unoptimized_draft})
        assert st_pre_fix == 200 and pre_fix_res["ats"], (st_pre_fix, pre_fix_res)
        pre_checks = pre_fix_res["ats"]["checks"]
        assert any(c.get("fix_id") == "remove_school_marks" for c in pre_checks), pre_checks
        assert any(c.get("fix_id") == "trim_creative_tools" for c in pre_checks), pre_checks
        assert any(c.get("fix_id") == "fix_action_verbs" for c in pre_checks), pre_checks
        assert any(c.get("fix_id") == "fix_quantified_metrics" for c in pre_checks), pre_checks

        st_fix_all, fix_all_res = alice.req("POST", "/api/resume/ats-fix", {"draft": unoptimized_draft, "fix_id": "all"})
        assert st_fix_all == 200 and fix_all_res["ok"] is True, (st_fix_all, fix_all_res)
        fixed_d = fix_all_res["draft"]
        assert len(fixed_d["education"]) == 1 and "B.Tech" in fixed_d["education"][0]["degree"], fixed_d["education"]
        all_fixed_skills = [x.lower() for g in fixed_d["skills"] for x in g["items"]]
        assert not any(t in all_fixed_skills for t in ("photoshop", "illustrator", "premiere pro", "after effects")), all_fixed_skills
        assert fix_all_res["ats"]["overall_score"] > pre_fix_res["ats"]["overall_score"], (
            pre_fix_res["ats"]["overall_score"],
            fix_all_res["ats"]["overall_score"],
        )
        assert fix_all_res["ats"]["stats"]["pages"] == 1, fix_all_res["ats"]["stats"]
        assert len(fix_all_res["metric_prompts"]) >= 1, fix_all_res
        fixed_checks = fix_all_res["ats"]["checks"]
        assert not any(c.get("fix_id") in ("remove_school_marks", "trim_creative_tools", "fix_action_verbs", "tighten_page_fit") for c in fixed_checks), fixed_checks

        # 7v. Email transport test_user_smtp provider field, Apps Script HTML login error handling, and SMTP port-block guidance
        from backend.services.outreach import _https_email_request, _smtp_connect_and_login, test_user_smtp

        with _mock_patch("backend.services.outreach._https_email_request", return_value={"ok": True, "email": "alice@gmail.com"}):
            t_gb = test_user_smtp(
                SimpleNamespace(email_provider="gmail_bridge", smtp_user="alice@gmail.com", contact_email="alice@gmail.com"),
                {"gmail_bridge_url": "https://script.google.com/macros/s/demo/exec"},
            )
            assert t_gb["provider"] == "gmail_bridge" and t_gb["user"] == "alice@gmail.com", t_gb

        class _FakeHtmlResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return b"<!doctype html><html><title>Sign in - Google Accounts</title></html>"

        with _mock_patch("backend.services.outreach.urllib.request.urlopen", return_value=_FakeHtmlResp()):
            try:
                _https_email_request("https://script.google.com/macros/s/demo/exec", {}, payload={"action": "ping"})
                assert False, "Expected clear RuntimeError on Apps Script HTML response"
            except RuntimeError as html_err:
                assert "Who has access: Anyone" in str(html_err), str(html_err)

        with _mock_patch("backend.services.outreach.smtplib.SMTP_SSL", side_effect=OSError(101, "Network is unreachable")):
            try:
                _smtp_connect_and_login(
                    SimpleNamespace(smtp_user="alice@gmail.com", contact_email="alice@gmail.com", smtp_host="smtp.gmail.com", smtp_port=465),
                    {"smtp_password": "abcd efgh ijkl mnop"},
                )
                assert False, "Expected SMTP connection RuntimeError"
            except RuntimeError as smtp_err:
                assert "1-Click Connect Gmail" in str(smtp_err) and "Brevo/Resend API key" in str(smtp_err), str(smtp_err)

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
        try:
            log_file.close()
        except Exception:
            pass
        try:
            from backend.database import engine as _eng
            _eng.dispose()
        except Exception:
            pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
