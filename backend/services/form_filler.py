import json
import os
import tempfile
import threading
from pathlib import Path

from backend.config import DATA_DIR
from backend.models import JobListing, User, UserJob, UserProfile


def build_applicant_kit(
    user: User,
    profile: UserProfile | None,
    uj: UserJob,
    listing: JobListing,
    cover_letter: str = "",
) -> dict:
    """Build a structured 1-click copy / auto-fill payload for external ATS forms."""
    full_name = ((profile.full_name if profile else "") or user.full_name or "").strip()
    parts = full_name.split(None, 1)
    first_name = parts[0] if parts else ""
    last_name = parts[1] if len(parts) > 1 else ""
    email = ((profile.contact_email if profile else "") or (profile.smtp_user if profile else "") or user.email or "").strip()
    phone = (profile.phone if profile else "").strip()
    location = (profile.location if profile else "").strip()
    headline = (profile.headline if profile else "").strip()

    linkedin = ""
    github = f"https://github.com/{profile.github_user.strip()}" if profile and (profile.github_user or "").strip() else ""
    portfolio = ""
    if profile:
        try:
            links = json.loads(profile.links_json or "[]")
        except Exception:
            links = []
        for lnk in links:
            u = str(lnk or "").strip()
            if not u:
                continue
            low = u.lower()
            if "linkedin.com" in low and not linkedin:
                linkedin = u
            elif "github.com" in low and not github:
                github = u
            elif not portfolio:
                portfolio = u

    has_resume = bool(profile and ((profile.resume_path and Path(profile.resume_path).exists()) or profile.resume_blob))
    return {
        "full_name": full_name,
        "first_name": first_name,
        "last_name": last_name,
        "email": email,
        "phone": phone,
        "location": location,
        "headline": headline,
        "linkedin": linkedin,
        "github": github,
        "portfolio": portfolio,
        "cover_letter": (cover_letter or uj.cover_letter or "").strip(),
        "apply_url": (listing.url or "").strip(),
        "has_resume_file": has_resume,
        "resume_filename": (profile.resume_filename if profile else "") or "",
    }


_FIELD_SELECTORS = [
    ("first_name", [
        'input[name*="first_name" i]', 'input[id*="first_name" i]',
        'input[autocomplete="given-name"]', 'input[placeholder*="First name" i]',
        'input[aria-label*="First name" i]',
    ]),
    ("last_name", [
        'input[name*="last_name" i]', 'input[id*="last_name" i]',
        'input[autocomplete="family-name"]', 'input[placeholder*="Last name" i]',
        'input[aria-label*="Last name" i]',
    ]),
    ("full_name", [
        'input[name="name" i]', 'input[id="name" i]', 'input[autocomplete="name"]',
        'input[name*="full_name" i]', 'input[placeholder*="Full name" i]',
        'input[aria-label*="Full name" i]',
    ]),
    ("email", [
        'input[type="email"]', 'input[name*="email" i]', 'input[id*="email" i]',
        'input[autocomplete="email"]', 'input[placeholder*="email" i]',
    ]),
    ("phone", [
        'input[type="tel"]', 'input[name*="phone" i]', 'input[id*="phone" i]',
        'input[autocomplete="tel"]', 'input[placeholder*="phone" i]',
    ]),
    ("location", [
        'input[name*="location" i]', 'input[id*="location" i]',
        'input[name*="city" i]', 'input[placeholder*="Location" i]',
        'input[aria-label*="Location" i]',
    ]),
    ("linkedin", [
        'input[name*="linkedin" i]', 'input[id*="linkedin" i]',
        'input[placeholder*="LinkedIn" i]', 'input[aria-label*="LinkedIn" i]',
    ]),
    ("github", [
        'input[name*="github" i]', 'input[id*="github" i]',
        'input[placeholder*="GitHub" i]', 'input[aria-label*="GitHub" i]',
    ]),
    ("portfolio", [
        'input[name*="website" i]', 'input[name*="portfolio" i]',
        'input[placeholder*="Website" i]', 'input[placeholder*="Portfolio" i]',
    ]),
    ("cover_letter", [
        'textarea[name*="cover" i]', 'textarea[id*="cover" i]',
        'textarea[name*="comments" i]', 'textarea[name*="additional" i]',
        'textarea[placeholder*="cover letter" i]', 'textarea',
    ]),
]


def _resolve_resume_temp_file(resume_path: str, resume_blob: bytes | None, resume_filename: str) -> tuple[str, bool]:
    if resume_path and Path(resume_path).exists():
        return str(resume_path), False
    if resume_blob:
        suffix = Path(resume_filename or "resume.pdf").suffix or ".pdf"
        fd, tmp_path = tempfile.mkstemp(prefix="pinghr_resume_", suffix=suffix)
        with os.fdopen(fd, "wb") as f:
            f.write(resume_blob)
        return tmp_path, True
    return "", False


def is_playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def auto_fill_application_form(
    kit: dict,
    resume_path: str = "",
    resume_blob: bytes | None = None,
    resume_filename: str = "",
    headless: bool = False,
    auto_submit: bool = False,
) -> dict:
    """Open an external ATS URL in local Chromium via Playwright and pre-fill (or auto-submit) applicant fields."""
    url = (kit.get("apply_url") or "").strip()
    if not url:
        return {"ok": False, "supported": True, "submitted": False, "message": "No external application URL on this job."}

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "ok": False,
            "supported": False,
            "submitted": False,
            "message": (
                "Playwright is not installed on this server (expected on Render Free). "
                "Use the 1-Click Copy Kit below, or run locally after: pip install playwright && playwright install chromium"
            ),
        }

    done_evt = threading.Event()
    result_box: dict = {}

    def _detect_gate(page) -> bool:
        gate_selectors = [
            'iframe[src*="recaptcha" i]', 'iframe[src*="hcaptcha" i]',
            'iframe[src*="turnstile" i]', '.g-recaptcha', '.h-captcha',
            '.cf-turnstile', 'input[type="password"]',
        ]
        for gsel in gate_selectors:
            try:
                if page.locator(gsel).count() > 0:
                    return True
            except Exception:
                pass
        return False

    def _worker():
        tmp_resume, should_cleanup = _resolve_resume_temp_file(resume_path, resume_blob, resume_filename)
        is_linkedin = "linkedin.com" in url.lower()
        if is_linkedin and headless:
            result_box.update({
                "ok": False,
                "supported": True,
                "submitted": False,
                "message": "LinkedIn Easy Apply requires manual Auto-Fill (account safety).",
            })
            done_evt.set()
            return
        try:
            with sync_playwright() as p:
                if is_linkedin:
                    user_data_dir = DATA_DIR / "chrome_profile"
                    user_data_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        context = p.chromium.launch_persistent_context(
                            str(user_data_dir),
                            channel="chrome",
                            headless=False,
                        )
                    except Exception:
                        context = p.chromium.launch_persistent_context(str(user_data_dir), headless=False)
                    browser = None
                    page = context.pages[0] if context.pages else context.new_page()
                else:
                    try:
                        browser = p.chromium.launch(channel="chrome", headless=headless)
                    except Exception:
                        browser = p.chromium.launch(headless=headless)
                    context = browser.new_context()
                    page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1400)

                # If this is a job description page with an inline/next-step Apply button (e.g. LinkedIn Easy Apply/Lever/Greenhouse/Ashby), click or follow it once
                try:
                    has_email_inp = page.locator('input[type="email"], input[name*="email" i]').count() > 0
                    if not has_email_inp:
                        apply_selectors = (
                            (
                                'button.jobs-apply-button',
                                'button:has-text("Easy Apply")',
                                'a:has-text("Easy Apply")',
                            )
                            if is_linkedin
                            else (
                                'a:has-text("Apply for this job")',
                                'button:has-text("Apply for this job")',
                                'a:has-text("Apply now")',
                                'button:has-text("Apply now")',
                                'a:has-text("Apply for Job")',
                                'button:has-text("Apply")',
                            )
                        )
                        for btn_sel in apply_selectors:
                            btn = page.locator(btn_sel).first
                            if btn.count() > 0 and btn.is_visible():
                                href = btn.get_attribute("href") if btn.evaluate("el => el.tagName.toLowerCase()") == "a" else None
                                if href and href.startswith(("http://", "https://")):
                                    page.goto(href, wait_until="domcontentloaded", timeout=20000)
                                else:
                                    btn.click()
                                page.wait_for_timeout(1500)
                                break
                except Exception:
                    pass

                gate_detected = _detect_gate(page)

                filled: list[str] = []
                for field_key, selectors in _FIELD_SELECTORS:
                    val = (kit.get(field_key) or "").strip()
                    if not val:
                        continue
                    for sel in selectors:
                        try:
                            loc = page.locator(sel).first
                            if loc.count() > 0 and loc.is_visible():
                                existing = (loc.input_value() or "").strip()
                                if not existing:
                                    loc.fill(val)
                                    filled.append(field_key)
                                break
                        except Exception:
                            continue

                if tmp_resume:
                    try:
                        file_inp = page.locator('input[type="file"]').first
                        if file_inp.count() > 0:
                            file_inp.set_input_files(tmp_resume)
                            filled.append("resume_file")
                    except Exception:
                        pass

                submitted = False
                if auto_submit and not gate_detected and len(filled) >= 2 and ("email" in filled or "resume_file" in filled):
                    pre_url = page.url
                    for sub_sel in (
                        'button:has-text("Submit application")',
                        'button:has-text("Submit Application")',
                        'button[type="submit"]',
                        'input[type="submit"]',
                        'button:has-text("Submit")',
                    ):
                        try:
                            sub_btn = page.locator(sub_sel).first
                            if sub_btn.count() > 0 and sub_btn.is_visible() and sub_btn.is_enabled():
                                sub_btn.click()
                                page.wait_for_timeout(2500)
                                body_low = (page.inner_text("body") or "").lower()
                                post_url = page.url.lower()
                                if (
                                    post_url != pre_url.lower()
                                    or any(k in post_url for k in ("thank", "confirm", "success"))
                                    or any(k in body_low for k in (
                                        "thank you for applying", "application has been submitted",
                                        "application received", "we have received your application",
                                        "successfully submitted", "thanks for applying",
                                    ))
                                ):
                                    submitted = True
                                break
                        except Exception:
                            continue

                if submitted:
                    msg = f"Auto-submitted external form ({len(filled)} field(s): {', '.join(filled)})."
                else:
                    msg = (
                        f"Pre-filled {len(filled)} field(s) ({', '.join(filled) or 'none'}). "
                        + (
                            "Login or CAPTCHA detected — manual completion required."
                            if gate_detected
                            else (
                                "Could not verify auto-submission — manual review recommended."
                                if auto_submit
                                else "Review the pre-filled form in the opened Chrome window and click Submit."
                            )
                        )
                    )
                result_box.update({
                    "ok": submitted if auto_submit else True,
                    "supported": True,
                    "submitted": submitted,
                    "filled": filled,
                    "needs_manual_review": not submitted,
                    "gate_detected": gate_detected,
                    "message": msg,
                })
                done_evt.set()
                if not headless:
                    try:
                        page.wait_for_event("close", timeout=300000)
                    except Exception:
                        pass
                try:
                    if browser is not None:
                        browser.close()
                    else:
                        context.close()
                except Exception:
                    pass
        except Exception as e:
            result_box.update({
                "ok": False,
                "supported": False,
                "submitted": False,
                "message": f"Browser auto-fill unavailable: {e}",
            })
            done_evt.set()
        finally:
            if should_cleanup and tmp_resume and os.path.exists(tmp_resume):
                try:
                    os.remove(tmp_resume)
                except Exception:
                    pass

    threading.Thread(target=_worker, daemon=True, name="pinghr-playwright-fill").start()
    done_evt.wait(timeout=35)
    if not done_evt.is_set():
        return {"ok": False, "supported": True, "message": "Timed out loading external application page."}
    return result_box
