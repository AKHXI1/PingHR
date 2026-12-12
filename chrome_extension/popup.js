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

async function init() {
  const st = await chrome.storage.local.get(['pinghrOrigin', 'pinghrKit']);
  if (st.pinghrOrigin) originEl.value = st.pinghrOrigin;
  if (st.pinghrKit) activeKit = st.pinghrKit;
  renderKit();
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
  if (!activeKit) {
    const syncRes = await chrome.runtime.sendMessage({ type: 'PINGHR_REFRESH_KIT', origin: originEl.value.trim() });
    if (syncRes && syncRes.ok) activeKit = syncRes.kit;
  }
  if (!activeKit) {
    statusEl.textContent = 'Please log into PingHR first, then click Sync.';
    return;
  }
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id) return;
  await chrome.tabs.sendMessage(tab.id, { type: 'PINGHR_DO_FILL', kit: activeKit, attachResume: true, origin: originEl.value.trim() }).catch(() => {});
  statusEl.textContent = 'Triggered auto-fill & resume attach on this tab!';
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
