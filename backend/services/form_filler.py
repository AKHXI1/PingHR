import json
import os
import re
import tempfile
import threading
import urllib.parse
import urllib.request
from pathlib import Path

from backend.config import DATA_DIR
from backend.models import DEFAULT_ATS_DEFAULTS, JobListing, User, UserJob, UserProfile
from backend.services.storage import unpack_resume_blob


def _load_ats_defaults(profile: UserProfile | None) -> dict:
    merged = dict(DEFAULT_ATS_DEFAULTS)
    if profile is not None:
        try:
            raw = json.loads(getattr(profile, "ats_defaults_json", "") or "{}")
            if isinstance(raw, dict):
                merged.update(raw)
        except Exception:
            pass
    return merged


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
    apply_url = (getattr(listing, "apply_url", "") or listing.url or "").strip()
    return {
        "user_id": getattr(user, "id", None),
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
        "apply_url": apply_url,
        "job_url": (listing.url or "").strip(),
        "job_location": (listing.location or "").strip(),
        "ats_defaults": _load_ats_defaults(profile),
        "has_resume_file": has_resume,
        "resume_filename": (profile.resume_filename if profile else "") or "",
    }


_FIELD_SELECTORS = [
    ("first_name", [
        'input[name="first_name" i]', 'input[id="first_name" i]',
        'input[name*="first_name" i]', 'input[id*="first_name" i]',
        'input[autocomplete="given-name"]', 'input[placeholder*="First name" i]',
        'input[aria-label*="First name" i]',
    ]),
    ("last_name", [
        'input[name="last_name" i]', 'input[id="last_name" i]',
        'input[name*="last_name" i]', 'input[id*="last_name" i]',
        'input[autocomplete="family-name"]', 'input[placeholder*="Last name" i]',
        'input[aria-label*="Last name" i]',
    ]),
    ("full_name", [
        'input[id="_systemfield_name" i]', 'input[name="_systemfield_name" i]',
        'input[name="name" i]', 'input[id="name" i]', 'input[autocomplete="name"]',
        'input[name*="full_name" i]', 'input[placeholder*="Full name" i]',
        'input[aria-label*="Full name" i]',
    ]),
    ("email", [
        'input[id="_systemfield_email" i]', 'input[name="_systemfield_email" i]',
        'input[type="email"]', 'input[name*="email" i]', 'input[id*="email" i]',
        'input[autocomplete="email"]', 'input[placeholder*="email" i]',
    ]),
    ("phone", [
        'input[id="_systemfield_phone" i]', 'input[name="_systemfield_phone" i]',
        'input[type="tel"]', 'input[name*="phone" i]', 'input[id*="phone" i]',
        'input[autocomplete="tel"]', 'input[placeholder*="phone" i]',
    ]),
    ("location", [
        'input[name*="location" i]', 'input[id*="location" i]',
        'input[name*="city" i]', 'input[placeholder*="Location" i]',
        'input[placeholder*="City" i]', 'input[aria-label*="Location" i]',
    ]),
    ("linkedin", [
        'input[name="urls[LinkedIn]" i]', 'input[name*="linkedin" i]',
        'input[id*="linkedin" i]', 'input[placeholder*="LinkedIn" i]',
        'input[aria-label*="LinkedIn" i]',
    ]),
    ("github", [
        'input[name="urls[GitHub]" i]', 'input[name*="github" i]',
        'input[id*="github" i]', 'input[placeholder*="GitHub" i]',
        'input[aria-label*="GitHub" i]',
    ]),
    ("portfolio", [
        'input[name="urls[Portfolio]" i]', 'input[name="urls[Other]" i]',
        'input[name*="website" i]', 'input[name*="portfolio" i]',
        'input[placeholder*="Website" i]', 'input[placeholder*="Portfolio" i]',
    ]),
    ("cover_letter", [
        'textarea[name="comments" i]', 'textarea[name*="cover" i]',
        'textarea[id*="cover" i]', 'textarea[name*="additional" i]',
        'textarea[placeholder*="cover letter" i]', 'textarea',
    ]),
]


def _resolve_resume_temp_file(
    resume_path: str,
    resume_blob: bytes | None,
    resume_filename: str,
    raw_resume_bytes: bytes = b"",
) -> tuple[str, bool]:
    if raw_resume_bytes:
        suffix = Path(resume_filename or "resume.pdf").suffix or ".pdf"
        fd, tmp_path = tempfile.mkstemp(prefix="pinghr_resume_", suffix=suffix)
        with os.fdopen(fd, "wb") as f:
            f.write(raw_resume_bytes)
        return tmp_path, True
    if resume_path and Path(resume_path).exists():
        return str(resume_path), False
    if resume_blob:
        raw = unpack_resume_blob(resume_blob)
        if raw:
            suffix = Path(resume_filename or "resume.pdf").suffix or ".pdf"
            fd, tmp_path = tempfile.mkstemp(prefix="pinghr_resume_", suffix=suffix)
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            return tmp_path, True
    return "", False


def is_playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def _find_form_root(page):
    """Return the most specific visible application form container to avoid touching newsletter footers."""
    for sel in (
        'form#application-form',
        'form#application_form',
        'form[action*="apply" i]',
        'form:has(input[type="file"])',
        'form:has(input[name*="first_name" i])',
        'form:has(input[id="_systemfield_name" i])',
        'form:has(input[name="urls[LinkedIn]" i])',
        '#application-form',
        '#application',
    ):
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def _has_real_application_form(page) -> bool:
    try:
        if _find_form_root(page) is not None:
            return True
        if page.locator('input[type="file"]').count() > 0:
            return True
        if page.locator('input[name*="first_name" i], input[id="_systemfield_name" i], input[name="urls[LinkedIn]" i]').count() > 0:
            return True
    except Exception:
        pass
    return False


_AGGREGATOR_HOSTS = (
    "remotive.com", "remoteok.com", "arbeitnow.", "jobicy.com",
    "weworkremotely.com", "himalayas.app", "workingnomads.com",
    "news.ycombinator.com", "ycombinator.com",
)
_MANUAL_PORTAL_HOSTS = ("linkedin.com", "myworkdayjobs.com", "indeed.com", "naukri.com", "glassdoor.com")


def _navigate_to_apply_form(context, page, url: str, is_linkedin: bool):
    """Follow JD-page Apply buttons (Lever /apply, SmartRecruiters I'm interested, Greenhouse, aggregators) and switch tabs if opened."""
    u_low = url.lower()
    if "jobs.lever.co/" in u_low and not u_low.rstrip("/").endswith("/apply"):
        apply_target = url.split("?")[0].rstrip("/") + "/apply"
        try:
            page.goto(apply_target, wait_until="domcontentloaded", timeout=22000)
            page.wait_for_timeout(1200)
            if _has_real_application_form(page):
                return page
        except Exception:
            pass

    if _has_real_application_form(page) and not any(h in page.url.lower() for h in _AGGREGATOR_HOSTS):
        return page

    if is_linkedin:
        apply_selectors = (
            'button.jobs-apply-button',
            'button:has-text("Easy Apply")',
            'a:has-text("Easy Apply")',
        )
    elif "smartrecruiters.com" in u_low:
        apply_selectors = (
            'a:has-text("I\'m interested")',
            'button:has-text("I\'m interested")',
            '[data-test="apply-button"]',
            '#st-apply',
            'a:has-text("Apply")',
            'button:has-text("Apply")',
        )
    else:
        apply_selectors = (
            'a:has-text("Apply for this job")',
            'button:has-text("Apply for this job")',
            'a:has-text("Apply for Job")',
            'a:has-text("Apply now")',
            'button:has-text("Apply now")',
            'a:has-text("Apply on company")',
            'a:has-text("Apply")',
            'a[href*="/apply"]',
            'button:has-text("Apply")',
        )

    for btn_sel in apply_selectors:
        try:
            btn = page.locator(btn_sel).first
            if btn.count() > 0 and btn.is_visible():
                tag = btn.evaluate("el => el.tagName.toLowerCase()")
                href = btn.get_attribute("href") if tag == "a" else None
                pages_before = len(context.pages)
                if href and not href.startswith(("#", "javascript:")):
                    full_href = urllib.parse.urljoin(page.url, href)
                    page.goto(full_href, wait_until="domcontentloaded", timeout=20000)
                else:
                    btn.click()
                page.wait_for_timeout(2000)
                if len(context.pages) > pages_before:
                    page = context.pages[-1]
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except Exception:
                        pass
                    page.wait_for_timeout(1200)
                if _has_real_application_form(page) or not any(h in page.url.lower() for h in _AGGREGATOR_HOSTS):
                    break
        except Exception:
            continue
    return page


def _is_authorized_for_job(kit: dict) -> tuple[bool, bool]:
    """Determine (work_authorized_here, requires_sponsorship_here) from ATS defaults & job location."""
    defaults = kit.get("ats_defaults") or {}
    auth_countries = [str(c).strip().lower() for c in (defaults.get("work_authorized_countries") or []) if str(c).strip()]
    req_spons = bool(defaults.get("requires_sponsorship", False))
    jloc = (kit.get("job_location") or "").lower()

    if any(c in jloc for c in auth_countries):
        return True, False
    if not jloc or any(k in jloc for k in ("anywhere", "worldwide", "global")):
        return True, False
    if "remote" in jloc and not re.search(r"\b(us|usa|united states|uk|canada|europe|germany|france|netherlands|uae|dubai)\b", jloc):
        return True, False
    return False, req_spons


def _select_option_matching(select_loc, patterns: tuple[str, ...]) -> bool:
    try:
        options = select_loc.evaluate(
            "el => Array.from(el.options).map((o, i) => ({idx: i, value: o.value, text: (o.textContent || '').trim()}))"
        )
    except Exception:
        return False
    for pat in patterns:
        rx = re.compile(pat, re.I)
        for opt in options:
            txt = opt.get("text") or ""
            val = opt.get("value") or ""
            if not val and not txt:
                continue
            if rx.search(txt) or rx.search(val):
                try:
                    select_loc.select_option(index=opt["idx"])
                    return True
                except Exception:
                    try:
                        select_loc.select_option(value=val)
                        return True
                    except Exception:
                        continue
    return False


def _fill_custom_ats_questions(page, scope, kit: dict) -> list[str]:
    """Answer standard required ATS questions (work auth, sponsorship, EEO, consent, notice period) safely."""
    defaults = kit.get("ats_defaults") or {}
    auth_here, needs_spons = _is_authorized_for_job(kit)
    answered: list[str] = []

    # 1. Privacy / consent / terms checkboxes
    if defaults.get("privacy_consent", True):
        try:
            cbs = scope.locator('input[type="checkbox"]')
            for i in range(min(cbs.count(), 20)):
                cb = cbs.nth(i)
                if not cb.is_visible() or cb.is_checked():
                    continue
                lbl = cb.evaluate(
                    """el => {
                        const id = el.id;
                        const byFor = id ? document.querySelector('label[for="' + CSS.escape(id) + '"]') : null;
                        const wrap = el.closest('label, .field, .application-question, [class*="field"]');
                        return ((byFor ? byFor.innerText : '') + ' ' + (wrap ? wrap.innerText : '') + ' ' + (el.getAttribute('aria-label') || '')).trim();
                    }"""
                )
                if re.search(r"\b(privacy|consent|agree|terms|gdpr|acknowledge|policy|certify|confirm)\b", lbl or "", re.I):
                    cb.check()
                    answered.append("consent_checkbox")
        except Exception:
            pass

    # 2. Native <select> dropdowns
    try:
        selects = scope.locator("select")
        for i in range(min(selects.count(), 25)):
            sel = selects.nth(i)
            if not sel.is_visible():
                continue
            cur_val = (sel.input_value() or "").strip()
            if cur_val and cur_val not in ("", "select", "choose", "-1"):
                continue
            lbl = sel.evaluate(
                """el => {
                    const id = el.id;
                    const byFor = id ? document.querySelector('label[for="' + CSS.escape(id) + '"]') : null;
                    const wrap = el.closest('.field, .application-question, fieldset, [class*="field"], div');
                    return ((byFor ? byFor.innerText : '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (wrap ? wrap.innerText : '')).slice(0, 300);
                }"""
            ) or ""
            low = lbl.lower()
            if any(k in low for k in ("authorized to work", "legally authorized", "eligible to work", "right to work")):
                pats = (r"^yes\b", r"\byes\b") if auth_here else (r"^no\b", r"\bno\b")
                if _select_option_matching(sel, pats):
                    answered.append("work_auth")
            elif any(k in low for k in ("sponsorship", "require a visa", "visa sponsor")):
                pats = (r"^yes\b", r"\byes\b") if needs_spons else (r"^no\b", r"\bno\b")
                if _select_option_matching(sel, pats):
                    answered.append("sponsorship")
            elif any(k in low for k in ("relocate", "relocation")):
                pats = (r"^yes\b", r"\byes\b") if defaults.get("willing_to_relocate", True) else (r"^no\b", r"\bno\b")
                if _select_option_matching(sel, pats):
                    answered.append("relocate")
            elif any(k in low for k in ("gender", "race", "ethnicity", "hispanic", "veteran", "disability")):
                if defaults.get("decline_eeo", True):
                    if _select_option_matching(sel, (r"decline", r"prefer not", r"do not wish", r"don't wish", r"not to say")):
                        answered.append("eeo_decline")
            elif any(k in low for k in ("how did you hear", "referral source", "hear about us")):
                if _select_option_matching(sel, (r"job board", r"company website", r"online", r"career", r"other")):
                    answered.append("hear_about")
    except Exception:
        pass

    # 3. Visible empty custom text/number inputs matched by label
    try:
        inputs = scope.locator('input[type="text"], input[type="number"], input:not([type])')
        for i in range(min(inputs.count(), 30)):
            inp = inputs.nth(i)
            if not inp.is_visible():
                continue
            try:
                if (inp.input_value() or "").strip():
                    continue
            except Exception:
                continue
            lbl = inp.evaluate(
                """el => {
                    const id = el.id;
                    const byFor = id ? document.querySelector('label[for="' + CSS.escape(id) + '"]') : null;
                    const wrap = el.closest('.field, .application-question, fieldset, [class*="field"], div');
                    return ((byFor ? byFor.innerText : '') + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.placeholder || '') + ' ' + (wrap ? wrap.innerText : '')).slice(0, 300);
                }"""
            ) or ""
            low = lbl.lower()
            if any(k in low for k in ("years of experience", "how many years", "total experience")):
                exp_val = str(defaults.get("experience_years") if defaults.get("experience_years") is not None else "").strip()
                if exp_val:
                    inp.fill(exp_val)
                    answered.append("experience_years")
            elif any(k in low for k in ("notice period", "when can you start", "earliest start", "availability")):
                np_val = str(defaults.get("notice_period") or "").strip()
                if np_val:
                    inp.fill(np_val)
                    answered.append("notice_period")
            elif any(k in low for k in ("salary", "compensation", "ctc")) and defaults.get("expected_salary"):
                inp.fill(str(defaults["expected_salary"]).strip())
                answered.append("expected_salary")
    except Exception:
        pass

    return answered


def _missing_required_fields(scope) -> list[str]:
    """Return labels/names of any visible required inputs/selects/textareas in the form still left empty."""
    try:
        missing = scope.evaluate(
            """root => {
                const reqs = Array.from(root.querySelectorAll('[required], [aria-required="true"]'));
                const out = [];
                for (const el of reqs) {
                    const tag = el.tagName.toLowerCase();
                    if (!['input', 'select', 'textarea'].includes(tag)) continue;
                    const type = (el.getAttribute('type') || '').toLowerCase();
                    if (type === 'hidden' || type === 'submit' || type === 'button') continue;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0 && rect.height === 0 && type !== 'file') continue;
                    if (type === 'checkbox' || type === 'radio') {
                        if (type === 'checkbox' && !el.checked) out.push(el.name || el.id || 'checkbox');
                        continue;
                    }
                    if (type === 'file') {
                        if (!el.files || el.files.length === 0) out.push('resume_file');
                        continue;
                    }
                    if (!(el.value || '').trim()) {
                        out.push(el.getAttribute('aria-label') || el.name || el.id || tag);
                    }
                }
                return out.slice(0, 6);
            }"""
        )
        return list(missing or [])
    except Exception:
        return []


def auto_fill_application_form(
    kit: dict,
    resume_path: str = "",
    resume_blob: bytes | None = None,
    resume_filename: str = "",
    headless: bool = False,
    auto_submit: bool = False,
    raw_resume_bytes: bytes = b"",
) -> dict:
    """Open an external ATS URL in local Chromium via Playwright and pre-fill (or auto-submit) applicant fields."""
    url = (kit.get("apply_url") or kit.get("job_url") or "").strip()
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
                "Playwright is not installed on this server (expected on Vercel serverless). "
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
        try:
            body_low = (page.inner_text("body") or "")[:3000].lower()
            if any(k in body_low for k in ("sign in to apply", "create an account to apply", "verification code sent")):
                return True
        except Exception:
            pass
        return False

    def _worker():
        tmp_resume, should_cleanup = _resolve_resume_temp_file(
            resume_path, resume_blob, resume_filename, raw_resume_bytes=raw_resume_bytes
        )
        is_linkedin = "linkedin.com" in url.lower()
        if is_linkedin and headless:
            result_box.update({
                "ok": False,
                "supported": True,
                "submitted": False,
                "gate_detected": True,
                "needs_manual_review": True,
                "message": "Auto-Fill Ready: LinkedIn Easy Apply requires manual Chrome review (account safety).",
            })
            done_evt.set()
            return
        try:
            with sync_playwright() as p:
                attached_cdp = False
                browser = None
                if not headless:
                    cdp_url = os.environ.get("PINGHR_CHROME_CDP_URL", "http://127.0.0.1:9222").strip()
                    try:
                        with urllib.request.urlopen(f"{cdp_url}/json/version", timeout=0.5) as resp:
                            if resp.status == 200:
                                browser = p.chromium.connect_over_cdp(cdp_url, no_defaults=True)
                                context = browser.contexts[0] if browser.contexts else browser.new_context()
                                page = context.new_page()
                                attached_cdp = True
                    except Exception:
                        attached_cdp = False
                        browser = None

                if not attached_cdp:
                    if not headless:
                        # Always use a persistent Chrome profile for manual Auto-Fill so logins stay saved across all ATS portals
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
                            browser = p.chromium.launch(channel="chrome", headless=True)
                        except Exception:
                            browser = p.chromium.launch(headless=True)
                        context = browser.new_context()
                        page = context.new_page()

                try:
                    page.bring_to_front()
                except Exception:
                    pass
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1400)
                page = _navigate_to_apply_form(context, page, url, is_linkedin)

                cur_url_low = (page.url or "").lower()
                if auto_submit and any(h in cur_url_low for h in _AGGREGATOR_HOSTS) and _find_form_root(page) is None:
                    result_box.update({
                        "ok": False,
                        "supported": True,
                        "submitted": False,
                        "filled": [],
                        "needs_manual_review": True,
                        "final_url": page.url,
                        "message": "Aggregator listing did not expose an external ATS form.",
                    })
                    done_evt.set()
                    if attached_cdp and browser is not None:
                        browser.close()
                    elif browser is not None:
                        browser.close()
                    else:
                        context.close()
                    return
                if auto_submit and any(h in cur_url_low for h in _MANUAL_PORTAL_HOSTS):
                    result_box.update({
                        "ok": False,
                        "supported": True,
                        "submitted": False,
                        "filled": [],
                        "gate_detected": True,
                        "needs_manual_review": True,
                        "final_url": page.url,
                        "message": "Auto-Fill Ready: Redirected to external login/portal requiring manual Chrome review.",
                    })
                    done_evt.set()
                    if attached_cdp and browser is not None:
                        browser.close()
                    elif browser is not None:
                        browser.close()
                    else:
                        context.close()
                    return

                gate_detected = _detect_gate(page)
                scope = _find_form_root(page) or page

                filled: list[str] = []
                for field_key, selectors in _FIELD_SELECTORS:
                    val = (kit.get(field_key) or "").strip()
                    if not val:
                        continue
                    for sel in selectors:
                        try:
                            loc = scope.locator(sel).first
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
                        file_inp = scope.locator('input[type="file"]').first
                        if file_inp.count() == 0:
                            file_inp = page.locator('input[type="file"]').first
                        if file_inp.count() > 0:
                            file_inp.set_input_files(tmp_resume)
                            filled.append("resume_file")
                    except Exception:
                        pass

                custom_answered = _fill_custom_ats_questions(page, scope, kit)
                filled.extend(custom_answered)
                missing_req = _missing_required_fields(scope)

                submitted = False
                if (
                    auto_submit
                    and not gate_detected
                    and not missing_req
                    and len(filled) >= 2
                    and ("email" in filled or "resume_file" in filled)
                ):
                    pre_url = page.url
                    for sub_sel in (
                        'button:has-text("Submit application")',
                        'button:has-text("Submit Application")',
                        'button:has-text("Submit your application")',
                        'button[type="submit"]',
                        'input[type="submit"]',
                        'button:has-text("Submit")',
                    ):
                        try:
                            sub_btn = scope.locator(sub_sel).first
                            if sub_btn.count() == 0:
                                sub_btn = page.locator(sub_sel).first
                            if sub_btn.count() > 0 and sub_btn.is_visible() and sub_btn.is_enabled():
                                sub_btn.click()
                                page.wait_for_timeout(3200)
                                body_low = (page.inner_text("body") or "").lower()
                                post_url = page.url.lower()
                                if (
                                    post_url != pre_url.lower()
                                    or any(k in post_url for k in ("thank", "confirm", "success"))
                                    or any(k in body_low for k in (
                                        "thank you for applying", "application has been submitted",
                                        "application was submitted", "application submitted",
                                        "application received", "we have received your application",
                                        "we've received your application", "your application has been received",
                                        "successfully submitted", "thanks for applying",
                                        "application confirmation", "thanks for your interest",
                                    ))
                                ):
                                    submitted = True
                                break
                        except Exception:
                            continue

                if submitted:
                    msg = f"Auto-submitted external form ({len(filled)} field(s): {', '.join(filled)})."
                elif gate_detected:
                    msg = (
                        f"Auto-Fill Ready: Pre-filled {len(filled)} field(s) ({', '.join(filled) or 'none'}). "
                        "Login or CAPTCHA detected — open 1-Click Auto-Fill to submit."
                    )
                elif missing_req:
                    msg = (
                        f"Auto-Fill Ready: Pre-filled {len(filled)} field(s). "
                        f"Remaining required question(s): {', '.join(missing_req)} — open 1-Click Auto-Fill to finish."
                    )
                else:
                    msg = (
                        f"Pre-filled {len(filled)} field(s) ({', '.join(filled) or 'none'}). "
                        + (
                            "Could not verify auto-submission — manual review recommended."
                            if auto_submit
                            else "Review the pre-filled form in the opened Chrome window and click Submit."
                        )
                    )
                result_box.update({
                    "ok": submitted if auto_submit else True,
                    "supported": True,
                    "submitted": submitted,
                    "filled": filled,
                    "missing_required": missing_req,
                    "needs_manual_review": not submitted,
                    "gate_detected": gate_detected,
                    "final_url": page.url,
                    "message": msg,
                })
                done_evt.set()
                if not headless and not attached_cdp:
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
    done_evt.wait(timeout=40)
    if not done_evt.is_set():
        return {"ok": False, "supported": True, "message": "Timed out loading external application page."}
    return result_box
