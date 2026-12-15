const DEFAULT_ORIGIN = 'http://127.0.0.1:8765';

async function getStored() {
  return chrome.storage.local.get(['pinghrOrigin', 'pinghrKit', 'pinghrStagedAt', 'pinghrUserId']);
}

async function fetchActiveKit(origin) {
  const base = (origin || DEFAULT_ORIGIN).replace(/\/+$/, '');
  const resp = await fetch(`${base}/api/jobs/active-apply-kit`, {
    method: 'GET',
    credentials: 'include',
  });
  if (resp.status === 401 || resp.status === 403) {
    await chrome.storage.local.remove(['pinghrKit', 'pinghrStagedAt', 'pinghrUserId']);
    throw new Error(`PingHR auth/status ${resp.status} — make sure PingHR is open and signed in at ${base}`);
  }
  if (!resp.ok) {
    throw new Error(`PingHR auth/status ${resp.status} — make sure PingHR is open and signed in at ${base}`);
  }
  const data = await resp.json();
  if (data && data.kit) {
    await chrome.storage.local.set({
      pinghrOrigin: base,
      pinghrKit: data.kit,
      pinghrUserId: data.kit.user_id ?? null,
      pinghrStagedAt: Date.now(),
    });
  }
  return data;
}

async function fetchResumeBase64(origin, userJobId = null) {
  const base = (origin || DEFAULT_ORIGIN).replace(/\/+$/, '');
  let resp = null;
  if (userJobId) {
    resp = await fetch(`${base}/api/jobs/${userJobId}/tailored-resume.pdf`, {
      method: 'GET',
      credentials: 'include',
    }).catch(() => null);
  }
  if (!resp || !resp.ok) {
    resp = await fetch(`${base}/api/profile/resume-file`, {
      method: 'GET',
      credentials: 'include',
    });
  }
  if (!resp.ok) {
    throw new Error(`Resume unavailable (${resp.status})`);
  }
  const filename = resp.headers.get('X-Resume-Filename') || 'resume.pdf';
  const mimeType = resp.headers.get('Content-Type') || 'application/pdf';
  const buf = await resp.arrayBuffer();
  const bytes = new Uint8Array(buf);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return { filename, mimeType, base64: btoa(binary) };
}

async function markJobStatus(origin, userJobId, status) {
  const base = (origin || DEFAULT_ORIGIN).replace(/\/+$/, '');
  const resp = await fetch(`${base}/api/jobs/${userJobId}/mark`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status }),
  });
  if (!resp.ok) throw new Error(`Mark failed (${resp.status})`);
  return resp.json();
}

async function importUrlToPingHR(origin, payload) {
  const base = (origin || DEFAULT_ORIGIN).replace(/\/+$/, '');
  const resp = await fetch(`${base}/api/jobs/import-url`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      url: payload.url || '',
      html: payload.html || '',
      title: payload.title || '',
      scan_directory: payload.scanDirectory !== false,
      auto_apply_now: payload.autoApplyNow !== false,
      save_career_site: Boolean(payload.saveCareerSite),
    }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data?.detail || `Import failed (${resp.status}) — ensure PingHR is open and signed in at ${base}`);
  }
  return data;
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    try {
      if (msg.type === 'PINGHR_CLEAR_KIT') {
        await chrome.storage.local.remove(['pinghrKit', 'pinghrStagedAt', 'pinghrUserId']);
        sendResponse({ ok: true });
        return;
      }
      if (msg.type === 'PINGHR_SET_USER') {
        const st = await getStored();
        const nextUid = msg.userId ?? null;
        const nextOrigin = (msg.origin || st.pinghrOrigin || DEFAULT_ORIGIN).replace(/\/+$/, '');
        if (st.pinghrUserId !== nextUid || st.pinghrOrigin !== nextOrigin) {
          await chrome.storage.local.remove(['pinghrKit', 'pinghrStagedAt']);
        }
        await chrome.storage.local.set({ pinghrOrigin: nextOrigin, pinghrUserId: nextUid });
        sendResponse({ ok: true });
        return;
      }
      if (msg.type === 'PINGHR_STORE_KIT') {
        const st = await getStored();
        await chrome.storage.local.set({
          pinghrOrigin: (msg.origin || DEFAULT_ORIGIN).replace(/\/+$/, ''),
          pinghrKit: msg.kit,
          pinghrUserId: msg.kit?.user_id ?? st.pinghrUserId ?? null,
          pinghrStagedAt: Date.now(),
        });
        sendResponse({ ok: true });
        return;
      }
      if (msg.type === 'PINGHR_GET_KIT') {
        const st = await getStored();
        const sameUser = st.pinghrUserId == null || !st.pinghrKit || st.pinghrKit.user_id === st.pinghrUserId;
        if (sameUser && st.pinghrKit && Date.now() - (st.pinghrStagedAt || 0) < 120000) {
          sendResponse({ ok: true, kit: st.pinghrKit, origin: st.pinghrOrigin || DEFAULT_ORIGIN, stagedAt: st.pinghrStagedAt || 0 });
          return;
        }
        try {
          const fresh = await fetchActiveKit(st.pinghrOrigin || DEFAULT_ORIGIN);
          sendResponse({ ok: true, kit: fresh.kit, origin: st.pinghrOrigin || DEFAULT_ORIGIN, stagedAt: Date.now() });
        } catch {
          const safeKit = sameUser ? (st.pinghrKit || null) : null;
          sendResponse({ ok: Boolean(safeKit), kit: safeKit, origin: st.pinghrOrigin || DEFAULT_ORIGIN, stagedAt: safeKit ? (st.pinghrStagedAt || 0) : 0 });
        }
        return;
      }
      if (msg.type === 'PINGHR_REFRESH_KIT') {
        const st = await getStored();
        const origin = msg.origin || st.pinghrOrigin || DEFAULT_ORIGIN;
        const fresh = await fetchActiveKit(origin);
        sendResponse({ ok: true, kit: fresh.kit, origin });
        return;
      }
      if (msg.type === 'PINGHR_GET_RESUME') {
        const st = await getStored();
        const origin = msg.origin || st.pinghrOrigin || DEFAULT_ORIGIN;
        const jobId = msg.userJobId || (st.pinghrKit && st.pinghrKit.user_job_id) || null;
        const fileData = await fetchResumeBase64(origin, jobId);
        sendResponse({ ok: true, ...fileData });
        return;
      }
      if (msg.type === 'PINGHR_MARK_JOB') {
        const st = await getStored();
        const origin = msg.origin || st.pinghrOrigin || DEFAULT_ORIGIN;
        if (!msg.userJobId) throw new Error('No PingHR job ID linked to this session.');
        await markJobStatus(origin, msg.userJobId, msg.status || 'applied');
        sendResponse({ ok: true });
        return;
      }
      if (msg.type === 'PINGHR_IMPORT_PAGE') {
        const st = await getStored();
        const origin = msg.origin || st.pinghrOrigin || DEFAULT_ORIGIN;
        const result = await importUrlToPingHR(origin, msg);
        sendResponse({ ok: true, result });
        return;
      }
      if (msg.type === 'PINGHR_FILL_TAB') {
        const st = await getStored();
        const origin = msg.origin || st.pinghrOrigin || DEFAULT_ORIGIN;
        const tabId = msg.tabId || sender?.tab?.id;
        if (tabId) {
          chrome.tabs.sendMessage(tabId, {
            type: 'PINGHR_DO_FILL',
            kit: msg.kit,
            attachResume: msg.attachResume !== false,
            origin,
            skipTopFrame: Boolean(msg.skipTopFrame),
          }).catch(() => {});
        }
        sendResponse({ ok: true });
      }
    } catch (err) {
      sendResponse({ ok: false, error: String(err?.message || err) });
    }
  })();
  return true;
});
