(() => {
  if (/\bPingHR\b/i.test(document.title || '') || document.querySelector('.auth-minimal-page')) {
    return;
  }
  const IS_TOP = window === window.top;
  let cachedKit = null;
  let cachedResume = null;
  let cachedResumeJobId = null;
  let autoRanUrl = '';
  let panelEl = null;

  const STRICT_ATS_HOST_RE = /(greenhouse\.io|lever\.co|ashbyhq\.com|smartrecruiters\.com|myworkdayjobs\.com|workable\.com|breezy\.hr|recruitee\.com|bamboohr\.com|pinpointhq\.com|dover\.com|rippling\.com|icims\.com|taleo\.net|successfactors\.com|zohorecruit\.com|keka\.com|darwinbox\.com|freshteam\.com|wellfound\.com|smartapply\.indeed\.com|naukri\.com)/i;
  const FORM_HOST_RE = /(docs\.google\.com|tally\.so|typeform\.com|jotform\.com)/i;
  const NON_JOB_HOST_RE = /(^|\.)(youtube\.com|youtu\.be|music\.youtube\.com|github\.com|gitlab\.com|bitbucket\.org|stackoverflow\.com|mail\.google\.com|drive\.google\.com|calendar\.google\.com|meet\.google\.com|sheets\.google\.com|slides\.google\.com|web\.whatsapp\.com|instagram\.com|facebook\.com|x\.com|twitter\.com|reddit\.com|chatgpt\.com|openai\.com|claude\.ai|gemini\.google\.com|netflix\.com|primevideo\.com|hotstar\.com|spotify\.com|amazon\.[a-z.]+|flipkart\.com|wikipedia\.org|medium\.com|twitch\.tv)$/i;

  function isOwnAppPage() {
    if (document.documentElement?.dataset?.pinghrExt === '1') return true;
    if (/\bPingHR\b/i.test(document.title || '')) return true;
    if (document.querySelector('.auth-minimal-page, .shell')) return true;
    return false;
  }

  function isBlockedNonJobHost() {
    const host = (window.location.hostname || '').toLowerCase();
    if (!host) return true;
    if (NON_JOB_HOST_RE.test(host)) return true;
    if (host === 'docs.google.com' && !window.location.pathname.includes('/forms')) return true;
    if (/^www\.google\.[a-z.]+$/i.test(host)) return true;
    return false;
  }

  if (isOwnAppPage() || isBlockedNonJobHost()) {
    return;
  }

  function setNativeValue(el, value) {
    if (el.value === value) return false;
    const proto = el.tagName === 'TEXTAREA'
      ? HTMLTextAreaElement.prototype
      : (el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype);
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && typeof desc.set === 'function') {
      desc.set.call(el, value);
    } else {
      el.value = value;
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    el.dispatchEvent(new Event('blur', { bubbles: true }));
    return true;
  }

  function isVisible(el) {
    if (!el || el.disabled || el.readOnly) return false;
    const type = (el.type || '').toLowerCase();
    if (type === 'hidden' || type === 'password' || type === 'submit' || type === 'button') return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (type !== 'file' && el.offsetParent === null && style.position !== 'fixed') return false;
    return true;
  }

  function getFieldLabelText(el) {
    const parts = [
      el.getAttribute('aria-label') || '',
      el.placeholder || '',
      el.name || '',
      el.id || '',
      el.getAttribute('autocomplete') || '',
      el.getAttribute('data-automation-id') || '',
    ];
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) parts.push(lbl.innerText || '');
    }
    const parentLbl = el.closest('label');
    if (parentLbl) parts.push(parentLbl.innerText || '');
    const wrap = el.closest('[data-automation-id], .fb-dash-form-element, .jobs-easy-apply-form-section__grouping, .field, .form-group, fieldset');
    if (wrap) {
      parts.push(wrap.getAttribute('data-automation-id') || '');
      const lblNode = wrap.querySelector('label, legend, span.label, .fb-dash-form-element__label');
      if (lblNode) parts.push(lblNode.innerText || '');
    }
    return parts.join(' ').replace(/\s+/g, ' ').trim().toLowerCase();
  }

  function isSearchOrNonAppInput(el, hint) {
    const type = (el.type || '').toLowerCase();
    if (type === 'search') return true;
    if (/\b(search|global-nav|keyword|filter|newsletter|subscribe|coupon|promo)\b/i.test(hint)) return true;
    return false;
  }

  function matchFieldValue(hint, el, kit) {
    const tag = el.tagName;
    const type = (el.type || '').toLowerCase();
    const defs = kit.ats_defaults || {};

    if (tag === 'TEXTAREA') {
      if (/\b(cover|letter|summary|additional|note|why|interest|about|message|comments?)\b/i.test(hint) || hint.length < 30) {
        return { key: 'cover_letter', val: kit.cover_letter || '' };
      }
      return null;
    }

    if (type === 'email' || /\b(e-?mail)\b/i.test(hint)) {
      return { key: 'email', val: kit.email || '' };
    }
    if (type === 'tel' || /\b(phone|mobile|whatsapp|contact number|telephone)\b/i.test(hint)) {
      return { key: 'phone', val: kit.phone || '' };
    }
    if (/\b(first[ _-]?name|given[ _-]?name|legalnamesection_firstname)\b/i.test(hint)) {
      return { key: 'first_name', val: kit.first_name || '' };
    }
    if (/\b(last[ _-]?name|family[ _-]?name|surname|legalnamesection_lastname)\b/i.test(hint)) {
      return { key: 'last_name', val: kit.last_name || '' };
    }
    if (/\b(full[ _-]?name|your name|candidate name|applicant name)\b/i.test(hint) || el.name === 'name' || el.id === 'name') {
      return { key: 'full_name', val: kit.full_name || '' };
    }
    if (/\b(linkedin)\b/i.test(hint)) {
      return { key: 'linkedin', val: kit.linkedin || '' };
    }
    if (/\b(github)\b/i.test(hint)) {
      return { key: 'github', val: kit.github || '' };
    }
    if (/\b(portfolio|website|personal site|blog|urls?\[other\])\b/i.test(hint)) {
      return { key: 'portfolio', val: kit.portfolio || kit.github || '' };
    }
    if (/\b(city|location|addresssection_city|current location|residence)\b/i.test(hint)) {
      return { key: 'location', val: kit.location || '' };
    }
    if (/\b(years? of experience|experience \(years\)|total experience|how many years)\b/i.test(hint)) {
      const expStr = defs.experience_years == null ? '' : String(defs.experience_years).trim();
      return expStr ? { key: 'experience_years', val: expStr } : null;
    }
    if (/\b(notice period|how soon|availability|available to start|joining time)\b/i.test(hint)) {
      const npStr = String(defs.notice_period || '').trim();
      return npStr ? { key: 'notice_period', val: npStr } : null;
    }
    if (/\b(salary|ctc|compensation|expected pay)\b/i.test(hint) && defs.expected_salary) {
      return { key: 'expected_salary', val: String(defs.expected_salary) };
    }
    if (/\b(headline|current title|job title|role)\b/i.test(hint) && !/\b(company)\b/i.test(hint)) {
      return { key: 'headline', val: kit.headline || '' };
    }
    return null;
  }

  function fillSelectElement(el, hint, kit) {
    const defs = kit.ats_defaults || {};
    const options = Array.from(el.options || []);
    if (!options.length) return '';

    const pickOption = (patterns) => {
      for (const pat of patterns) {
        const opt = options.find((o) => !o.disabled && o.value && pat.test(`${o.text} ${o.value}`));
        if (opt && el.value !== opt.value) {
          setNativeValue(el, opt.value);
          return opt.text;
        }
      }
      return '';
    };

    if (/\b(country)\b/i.test(hint)) {
      const firstCountry = Array.isArray(defs.work_authorized_countries) ? String(defs.work_authorized_countries[0] || '').trim() : '';
      if (!firstCountry) return '';
      const c = firstCountry.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      return pickOption([new RegExp(`^${c}$`, 'i'), new RegExp(`\\b${c}\\b`, 'i')]) ? 'country' : '';
    }
    if (/\b(authorized|eligible to work|right to work|legally authorized)\b/i.test(hint)) {
      return pickOption([/^yes$/i, /\byes\b/i]) ? 'work_auth' : '';
    }
    if (/\b(sponsor|visa)\b/i.test(hint)) {
      const wantYes = Boolean(defs.requires_sponsorship);
      return pickOption(wantYes ? [/^yes$/i, /\byes\b/i] : [/^no$/i, /\bno\b/i]) ? 'sponsorship' : '';
    }
    if (/\b(relocat)\b/i.test(hint)) {
      const wantYes = defs.willing_to_relocate !== false;
      return pickOption(wantYes ? [/^yes$/i, /\byes\b/i] : [/^no$/i, /\bno\b/i]) ? 'relocate' : '';
    }
    if (defs.decline_eeo !== false && /\b(gender|ethnicity|race|veteran|disability|demographic|hispanic|pronoun)\b/i.test(hint)) {
      return pickOption([/prefer not/i, /decline/i, /do not wish/i, /not to answer/i]) ? 'eeo_decline' : '';
    }
    return '';
  }

  async function ensureResumeFile(origin, userJobId = null) {
    const targetId = userJobId || null;
    if (cachedResume && cachedResumeJobId === targetId) return cachedResume;
    const res = await chrome.runtime.sendMessage({ type: 'PINGHR_GET_RESUME', origin, userJobId: targetId });
    if (res && res.ok && res.base64) {
      const bin = atob(res.base64);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) arr[i] = bin.charCodeAt(i);
      cachedResume = new File([arr], res.filename || 'resume.pdf', { type: res.mimeType || 'application/pdf' });
      cachedResumeJobId = targetId;
      return cachedResume;
    }
    return null;
  }

  async function runAutoFill(kit, attachResume = true, origin = '') {
    if (!kit) return { filled: [] };
    const filled = [];

    const inputs = document.querySelectorAll('input, textarea, select');
    for (const el of inputs) {
      if (!isVisible(el)) continue;
      const type = (el.type || '').toLowerCase();
      const hint = getFieldLabelText(el);
      if (isSearchOrNonAppInput(el, hint)) continue;

      if (type === 'file') {
        if (attachResume && !el.files?.length) {
          try {
            const file = await ensureResumeFile(origin, kit.user_job_id || null);
            if (file) {
              const dt = new DataTransfer();
              dt.items.add(file);
              el.files = dt.files;
              el.dispatchEvent(new Event('input', { bubbles: true }));
              el.dispatchEvent(new Event('change', { bubbles: true }));
              filled.push('resume_file');
            }
          } catch {
            // user can upload manually if blocked
          }
        }
        continue;
      }

      if (type === 'checkbox') {
        const defs = kit.ats_defaults || {};
        if (defs.privacy_consent !== false && !el.checked && /\b(privacy|consent|terms|agree|acknowledge|certify|confirm)\b/i.test(hint)) {
          el.click();
          filled.push('consent');
        }
        continue;
      }

      if (el.tagName === 'SELECT') {
        const sk = fillSelectElement(el, hint, kit);
        if (sk) filled.push(sk);
        continue;
      }

      if ((el.value || '').trim()) continue;
      const matched = matchFieldValue(hint, el, kit);
      if (matched && (matched.val || '').trim()) {
        if (setNativeValue(el, matched.val.trim())) {
          filled.push(matched.key);
        }
      }
    }

    return { filled: [...new Set(filled)] };
  }

  function looksLikeApplicationForm() {
    if (isOwnAppPage() || isBlockedNonJobHost()) return false;
    const host = (window.location.hostname || '').toLowerCase();

    if (/linkedin\.com$/i.test(host)) {
      return Boolean(document.querySelector('.jobs-easy-apply-modal'));
    }

    const controls = Array.from(document.querySelectorAll('input, textarea, select'));
    let visiblePasswords = 0;
    let fileInputs = 0;
    let applicantFields = 0;

    for (const el of controls) {
      if (el.disabled || el.readOnly) continue;
      const t = (el.type || '').toLowerCase();
      if (t === 'hidden' || t === 'submit' || t === 'button') continue;
      const st = window.getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden') continue;
      if (t === 'password') {
        visiblePasswords += 1;
        continue;
      }
      const hint = getFieldLabelText(el);
      if (isSearchOrNonAppInput(el, hint)) continue;
      if (t === 'file') {
        if (!/\b(avatar|profile\s*photo|video|thumbnail|comment|chat|attachment)\b/i.test(hint)) {
          fileInputs += 1;
        }
        continue;
      }
      if (t === 'email' || t === 'tel') {
        applicantFields += 1;
      } else if (
        /\b(first[ _-]?name|last[ _-]?name|full[ _-]?name|candidate|applicant|linkedin|github|portfolio|website|resume|cv|cover|notice|salary|ctc|experience|city|location|authorized|sponsor|relocat|why\s+you)\b/i.test(hint)
      ) {
        applicantFields += 1;
      }
    }

    // Ignore pure sign-in / create-account walls with password fields
    if (visiblePasswords > 0 && applicantFields < 3) return false;

    const explicitAppForm = Boolean(
      document.querySelector('#application_form, #application-form, form[action*="apply" i], [data-automation-id="applyManually"]')
    );

    if (STRICT_ATS_HOST_RE.test(host)) {
      return explicitAppForm || fileInputs >= 1 || applicantFields >= 2;
    }

    if (FORM_HOST_RE.test(host)) {
      const txtSample = (document.body?.innerText || '').slice(0, 5000);
      const hasJobFormText = /\b(resume|cv|cover\s*letter|apply\s+for|job\s+application|position|years?\s+of\s+experience|expected\s+ctc|notice\s+period|work\s+authorization)\b/i.test(txtSample);
      return hasJobFormText && (fileInputs >= 1 || applicantFields >= 2);
    }

    // Generic company career portals: require job/apply URL/title/form cue PLUS real applicant inputs
    const jobContext = explicitAppForm
      || /(careers?|jobs?|apply|application|recruit|hiring|candidate|opening|position|vacancy)/i.test(`${window.location.href} ${document.title || ''}`);
    if (!jobContext) return false;
    return (fileInputs >= 1 && applicantFields >= 1) || applicantFields >= 3;
  }

  function updateStatus(msg) {
    if (!panelEl) return;
    const st = panelEl.querySelector('#pinghr-ext-status');
    if (st) st.textContent = msg;
  }

  function mountWidget(kit, origin) {
    if (!IS_TOP || panelEl || !kit) return;
    const wrap = document.createElement('div');
    wrap.id = 'pinghr-autofill-pill';
    wrap.style.cssText = [
      'position:fixed', 'right:16px', 'bottom:16px', 'z-index:2147483647',
      'background:#0f172a', 'color:#f8fafc', 'border:1px solid #6366f1',
      'border-radius:12px', 'padding:10px 12px', 'width:290px',
      'font-family:Inter,system-ui,-apple-system,sans-serif', 'font-size:12px',
      'box-shadow:0 14px 36px rgba(0,0,0,0.45)',
    ].join(';');

    const titleLine = kit.job_title ? `${kit.job_title} · ${kit.company || ''}` : `${kit.full_name || 'Your PingHR Profile'}`;
    wrap.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;">
        <strong style="color:#a5b4fc;font-size:12px;">⚡ PingHR Connected Chrome</strong>
        <button id="pinghr-ext-close" style="background:transparent;border:none;color:#94a3b8;cursor:pointer;font-size:15px;line-height:1;">×</button>
      </div>
      <div id="pinghr-ext-title" style="color:#cbd5e1;font-size:11px;margin-bottom:8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;"></div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button id="pinghr-ext-fill" style="flex:1;background:#6366f1;color:#fff;border:none;border-radius:7px;padding:6px 8px;font-weight:600;cursor:pointer;font-size:11.5px;">⚡ Auto-Fill Form</button>
        ${kit.user_job_id ? '<button id="pinghr-ext-mark" style="background:#10b981;color:#052e16;border:none;border-radius:7px;padding:6px 8px;font-weight:700;cursor:pointer;font-size:11.5px;">✓ Applied</button>' : ''}
      </div>
      <div id="pinghr-ext-status" style="margin-top:6px;color:#94a3b8;font-size:11px;">Ready — signed-in Chrome profile active.</div>
    `;
    const titleNode = wrap.querySelector('#pinghr-ext-title');
    if (titleNode) {
      titleNode.textContent = titleLine;
      titleNode.title = titleLine;
    }

    document.body.appendChild(wrap);
    panelEl = wrap;

    wrap.querySelector('#pinghr-ext-close')?.addEventListener('click', () => {
      wrap.remove();
      panelEl = null;
    });

    wrap.querySelector('#pinghr-ext-fill')?.addEventListener('click', async () => {
      updateStatus('Filling fields & attaching resume...');
      const localRes = await runAutoFill(kit, true, origin);
      chrome.runtime.sendMessage({ type: 'PINGHR_FILL_TAB', kit, attachResume: true, origin, skipTopFrame: true });
      updateStatus(
        localRes.filled.length
          ? `Pre-filled: ${localRes.filled.join(', ')}. Review & click Submit.`
          : 'Scanned page — open Apply form/modal first, then click Auto-Fill again.'
      );
    });

    wrap.querySelector('#pinghr-ext-mark')?.addEventListener('click', async () => {
      updateStatus('Marking Applied in PingHR...');
      const res = await chrome.runtime.sendMessage({ type: 'PINGHR_MARK_JOB', userJobId: kit.user_job_id, status: 'applied' });
      if (res && res.ok) {
        updateStatus('✓ Marked Applied in PingHR!');
      } else {
        updateStatus(`Could not mark: ${res?.error || 'Open PingHR tab & sign in'}`);
      }
    });
  }

  async function ensureKitLoaded() {
    if (cachedKit) return { kit: cachedKit, origin: '', stagedAt: 0 };
    const res = await chrome.runtime.sendMessage({ type: 'PINGHR_GET_KIT' });
    if (res && res.kit) {
      cachedKit = res.kit;
      return res;
    }
    return null;
  }

  async function initAndMaybeFill() {
    try {
      if (!looksLikeApplicationForm()) return;
      const res = await ensureKitLoaded();
      if (!res || !res.kit) return;
      cachedKit = res.kit;
      const origin = res.origin || '';
      const stagedRecently = res.stagedAt && (Date.now() - res.stagedAt) < 20 * 60 * 1000;

      mountWidget(cachedKit, origin);
      if (stagedRecently && autoRanUrl !== window.location.href) {
        autoRanUrl = window.location.href;
        const fillRes = await runAutoFill(cachedKit, true, origin);
        if (fillRes.filled.length > 0) {
          updateStatus(`Auto-filled ${fillRes.filled.length} field(s): ${fillRes.filled.join(', ')}`);
        }
      }
    } catch {
      // ignore on restricted pages
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (isOwnAppPage()) return false;
    if (msg.type === 'PINGHR_SHOW_WIDGET' && msg.kit) {
      cachedKit = msg.kit;
      if (IS_TOP) {
        mountWidget(msg.kit, msg.origin || '');
        updateStatus('Activated on this tab — click Auto-Fill Form when ready.');
      }
      sendResponse({ ok: true });
      return false;
    }
    if (msg.type === 'PINGHR_DO_FILL' && msg.kit) {
      if (msg.skipTopFrame && IS_TOP) {
        sendResponse({ ok: true, filled: [] });
        return false;
      }
      cachedKit = msg.kit;
      runAutoFill(msg.kit, msg.attachResume !== false, msg.origin || '').then((r) => {
        if (IS_TOP) {
          mountWidget(msg.kit, msg.origin || '');
          updateStatus(
            r.filled.length
              ? `Filled: ${r.filled.join(', ')}. Review & Submit.`
              : 'Bar turned on — open Apply modal/fields first, then click Auto-Fill.'
          );
        }
        sendResponse({ ok: true, filled: r.filled });
      });
      return true;
    }
  });

  function shouldObserveSpaChanges() {
    const host = (window.location.hostname || '').toLowerCase();
    if (STRICT_ATS_HOST_RE.test(host) || FORM_HOST_RE.test(host) || /linkedin\.com$/i.test(host)) {
      return true;
    }
    return /(careers?|jobs?|apply|application|recruit|hiring|candidate|opening)/i.test(window.location.href);
  }

  if (document.body) {
    initAndMaybeFill();
    if (shouldObserveSpaChanges()) {
      let timer = null;
      const obs = new MutationObserver(() => {
        if (timer) clearTimeout(timer);
        timer = setTimeout(async () => {
          const hasForm = looksLikeApplicationForm();
          if (!hasForm) return;
          const res = await ensureKitLoaded();
          if (!res || !res.kit) return;
          const origin = res.origin || '';
          if (!panelEl) {
            mountWidget(cachedKit, origin);
          }
          if (autoRanUrl !== window.location.href) {
            const st = await chrome.storage.local.get(['pinghrStagedAt']);
            const stagedRecently = st.pinghrStagedAt && (Date.now() - st.pinghrStagedAt) < 20 * 60 * 1000;
            if (stagedRecently) {
              autoRanUrl = window.location.href;
              const fillRes = await runAutoFill(cachedKit, true, origin);
              if (fillRes.filled.length > 0) {
                updateStatus(`Auto-filled ${fillRes.filled.length} field(s): ${fillRes.filled.join(', ')}`);
              }
            }
          }
        }, 900);
      });
      obs.observe(document.body, { childList: true, subtree: true });
    }
  }
})();
