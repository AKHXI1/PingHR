const originEl = document.getElementById('origin');
const jobLabelEl = document.getElementById('job-label');
const statusEl = document.getElementById('status');
const markBtn = document.getElementById('mark-btn');

let activeKit = null;

function renderKit() {
  if (!activeKit) {
    jobLabelEl.textContent = 'No kit cached yet. Open PingHR and click Sync.';
    markBtn.style.display = 'none';
    return;
  }
  jobLabelEl.textContent = activeKit.job_title
    ? `Active Job: ${activeKit.job_title} @ ${activeKit.company || ''}`
    : `Profile Ready: ${activeKit.full_name || activeKit.email || 'Connected'}`;
  markBtn.style.display = activeKit.user_job_id ? 'block' : 'none';
}

async function syncKitQuiet() {
  const origin = originEl.value.trim();
  const res = await chrome.runtime.sendMessage({ type: 'PINGHR_REFRESH_KIT', origin }).catch(() => null);
  if (res && res.ok && res.kit) {
    activeKit = res.kit;
    renderKit();
    return true;
  }
  return false;
}

async function init() {
  const st = await chrome.storage.local.get(['pinghrOrigin', 'pinghrKit', 'pinghrStagedAt']);
  if (st.pinghrOrigin) originEl.value = st.pinghrOrigin;
  if (st.pinghrKit) activeKit = st.pinghrKit;
  renderKit();
  if (!activeKit || Date.now() - (st.pinghrStagedAt || 0) > 90000) {
    const ok = await syncKitQuiet();
    if (ok) {
      statusEl.textContent = 'Ready — click Auto-Fill Form Now to fill this tab.';
    } else if (!activeKit) {
      statusEl.textContent = 'Open PingHR and sign in first, then click Sync below.';
    }
  }
}

async function ensureActiveKit() {
  if (!activeKit) await syncKitQuiet();
  if (!activeKit) {
    statusEl.textContent = 'Open PingHR and sign in first, then click Sync.';
    return null;
  }
  return activeKit;
}

async function sendToActiveTab(payload) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !tab.url || !tab.url.startsWith('http')) {
    statusEl.textContent = 'Open a job application page first.';
    return null;
  }
  try {
    return await chrome.tabs.sendMessage(tab.id, payload);
  } catch {
    // Fallback for tabs that were open before extension install/reload
    try {
      await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, files: ['autofill_content.js'] });
      return await chrome.tabs.sendMessage(tab.id, payload);
    } catch {
      return null;
    }
  }
}

document.getElementById('sync-btn').addEventListener('click', async () => {
  statusEl.textContent = 'Syncing with PingHR...';
  const res = await chrome.runtime.sendMessage({ type: 'PINGHR_REFRESH_KIT', origin: originEl.value.trim() });
  if (res && res.ok) {
    activeKit = res.kit;
    renderKit();
    statusEl.textContent = 'Synced live profile & cover letter from PingHR!';
  } else {
    statusEl.textContent = res?.error || 'Could not reach PingHR. Make sure PingHR is open and signed in.';
  }
});

document.getElementById('fill-btn').addEventListener('click', async () => {
  const kit = await ensureActiveKit();
  if (!kit) return;
  statusEl.textContent = 'Filling form fields & attaching resume...';
  const r = await sendToActiveTab({
    type: 'PINGHR_DO_FILL',
    kit,
    attachResume: true,
    origin: originEl.value.trim(),
  });
  if (r && r.ok) {
    statusEl.textContent = r.filled?.length
      ? `✓ Filled: ${r.filled.join(', ')}. Review & Submit!`
      : 'Bar turned on for this tab — open Apply fields first, then click Auto-Fill.';
  } else {
    statusEl.textContent = 'Cannot auto-fill this restricted Chrome/PingHR page.';
  }
});

document.getElementById('show-btn').addEventListener('click', async () => {
  const kit = await ensureActiveKit();
  if (!kit) return;
  const r = await sendToActiveTab({
    type: 'PINGHR_SHOW_WIDGET',
    kit,
    origin: originEl.value.trim(),
  });
  statusEl.textContent = r && r.ok
    ? '✓ Fill bar turned on for this tab!'
    : 'Cannot mount widget on this restricted Chrome/PingHR page.';
});

markBtn.addEventListener('click', async () => {
  if (!activeKit?.user_job_id) return;
  const res = await chrome.runtime.sendMessage({ type: 'PINGHR_MARK_JOB', userJobId: activeKit.user_job_id, status: 'applied', origin: originEl.value.trim() });
  statusEl.textContent = res && res.ok ? '✓ Marked Applied in PingHR!' : (res?.error || 'Failed to mark applied');
});

document.getElementById('import-btn').addEventListener('click', async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !tab.url || !tab.url.startsWith('http')) {
    statusEl.textContent = 'Open a company career or job webpage first.';
    return;
  }
  statusEl.textContent = 'Scanning page & matching skills in PingHR...';
  let snap = { url: tab.url, title: tab.title || '', html: '' };
  try {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => ({
        url: location.href,
        title: document.title || '',
        html: (document.documentElement ? document.documentElement.outerHTML : '').slice(0, 800000),
      }),
    });
    if (result && result.url) snap = result;
  } catch {
    // Fallback to URL-only backend fetch if script capture is blocked
  }
  const scanDirectory = Boolean(document.getElementById('scan-dir')?.checked);
  const saveCareerSite = Boolean(document.getElementById('watch-site')?.checked);
  const res = await chrome.runtime.sendMessage({
    type: 'PINGHR_IMPORT_PAGE',
    origin: originEl.value.trim(),
    url: snap.url,
    title: snap.title,
    html: snap.html,
    scanDirectory,
    autoApplyNow: true,
    saveCareerSite,
  });
  if (res && res.ok && res.result) {
    const r = res.result;
    statusEl.textContent = `✓ Scanned ${r.scanned} · Matched ${r.matched} · Added ${r.added} · Sent ${r.applied} HR email(s)`;
  } else {
    statusEl.textContent = res?.error || 'Could not import page into PingHR.';
  }
});

init();
