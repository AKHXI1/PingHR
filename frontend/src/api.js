const RENDER_HEALTH_URL = 'https://pinghr.onrender.com/api/health?db=1'

let _wakePromise = null

export function wakeRenderBackend(maxWaitMs = 35000) {
  if (typeof window === 'undefined' || !window.location.hostname.endsWith('.vercel.app')) {
    return Promise.resolve(false)
  }
  if (_wakePromise) return _wakePromise
  _wakePromise = (async () => {
    const deadline = Date.now() + maxWaitMs
    while (Date.now() < deadline) {
      try {
        const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null
        const t = ctrl ? setTimeout(() => ctrl.abort(), 12000) : null
        const r = await fetch(RENDER_HEALTH_URL, { mode: 'cors', credentials: 'omit', signal: ctrl?.signal })
        if (t) clearTimeout(t)
        if (r.ok) return true
      } catch {
        // Render container still waking up; retry shortly
      }
      await new Promise((r) => setTimeout(r, 2500))
    }
    return false
  })().finally(() => {
    _wakePromise = null
  })
  return _wakePromise
}

function isProxyColdStartFailure(status, text) {
  if (status === 502 || status === 503 || status === 504) return true
  const low = String(text || '').trim().toLowerCase()
  if (status === 500 && (low === 'internal server error' || low.includes('waking up') || low.includes('reconnecting'))) {
    return true
  }
  return (
    low.includes('router_external_target_error') ||
    low.includes('function_invocation_timeout') ||
    low.includes('service unavailable')
  )
}

function isRetryableSafeEndpoint(method, path) {
  if (method === 'GET') return true
  return (
    path.startsWith('/api/auth/') ||
    path.startsWith('/api/resume/') ||
    path.startsWith('/api/jobs/fetch') ||
    path.startsWith('/api/outreach/sync-sent-mail') ||
    path.startsWith('/api/outreach/check-replies') ||
    path.startsWith('/api/outreach/analyze-jobs') ||
    path.startsWith('/api/outreach/watch-replies') ||
    path.startsWith('/api/outreach/autopilot')
  )
}

export async function apiFetch(path, options = {}) {
  const { body, headers, ...rest } = options
  const isFormData = body instanceof FormData
  const method = String(rest.method || 'GET').toUpperCase()
  const maxAttempts = isRetryableSafeEndpoint(method, path) ? 3 : 1

  let res = null
  let text = ''
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    res = await fetch(path, {
      credentials: 'include',
      headers: isFormData
        ? headers
        : { 'Content-Type': 'application/json', ...(headers || {}) },
      body: body && !isFormData && typeof body !== 'string' ? JSON.stringify(body) : body,
      ...rest,
    })
    if (res.status === 204) return null
    text = await res.text()
    if (isProxyColdStartFailure(res.status, text) && attempt < maxAttempts) {
      const woke = await wakeRenderBackend(30000)
      if (!woke) {
        await new Promise((r) => setTimeout(r, 2000 * attempt))
      }
      continue
    }
    break
  }

  let data = null
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    data = { detail: text }
  }
  if (!res.ok) {
    let msg = data?.detail || data?.error || data?.message || `Request failed (${res.status})`
    const rawLow = typeof msg === 'string' ? msg.trim().toLowerCase() : ''
    if (rawLow.includes('router_external_target_error') || rawLow.includes('function_invocation_timeout')) {
      wakeRenderBackend(25000)
      msg = 'Backend server is waking up or busy (Render timeout). Wait 15–20 seconds and retry — or use Start 24/7 Autopilot for heavy syncing.'
    } else if (res.status === 503 && (!data?.detail || rawLow.startsWith('<!doctype') || rawLow.includes('service unavailable'))) {
      msg = 'Backend server is waking up or finishing a deploy (503). Wait 15–20 seconds and retry.'
    } else if (res.status === 500 && rawLow === 'internal server error') {
      msg = 'Backend or database is waking up from idle sleep. Wait 10–15 seconds and click Sign In again.'
    } else if (rawLow.startsWith('<!doctype')) {
      msg = res.status === 502 || res.status === 504
        ? `Server busy or timed out (${res.status}). Wait a moment and retry, or filter by 1–2 Regions in Jobs.`
        : `Server error (${res.status}). Please retry in a moment.`
    }
    const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg))
    err.status = res.status
    throw err
  }
  return data
}
