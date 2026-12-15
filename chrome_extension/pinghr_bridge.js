// Marks PingHR web UI as connected to this running Chrome profile's extension and relays active job kits.
(() => {
  if (!/\bPingHR\b/i.test(document.title || '') && !document.querySelector('.auth-minimal-page, .shell')) {
    return;
  }
  try {
    document.documentElement.dataset.pinghrExt = '1';
    window.dispatchEvent(new CustomEvent('pinghr:ext-ready', { detail: { version: '1.0.0' } }));
  } catch {
    // ignore
  }

  window.addEventListener('message', (event) => {
    if (event.source !== window || !event.data) return;
    if (event.data.type === 'PINGHR_PING_EXT') {
      document.documentElement.dataset.pinghrExt = '1';
      window.postMessage({ type: 'PINGHR_PONG_EXT', version: '1.0.0' }, '*');
      return;
    }
    if (event.data.type === 'PINGHR_STAGE_KIT' && event.data.kit) {
      chrome.runtime.sendMessage(
        { type: 'PINGHR_STORE_KIT', kit: event.data.kit, origin: window.location.origin },
        () => {}
      );
      return;
    }
    if (event.data.type === 'PINGHR_SET_USER') {
      chrome.runtime.sendMessage(
        { type: 'PINGHR_SET_USER', userId: event.data.userId ?? null, origin: window.location.origin },
        () => {}
      );
      return;
    }
    if (event.data.type === 'PINGHR_CLEAR_KIT') {
      chrome.runtime.sendMessage(
        { type: 'PINGHR_CLEAR_KIT', origin: window.location.origin },
        () => {}
      );
    }
  });
})();
