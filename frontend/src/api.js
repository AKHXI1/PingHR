export async function apiFetch(path, options = {}) {
  const { body, headers, ...rest } = options
  const isFormData = body instanceof FormData
  const method = String(rest.method || 'GET').toUpperCase()
  const maxAttempts = method === 'GET' ? 3 : 1

  let res = null
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    res = await fetch(path, {
      credentials: 'include',
      headers: isFormData
        ? headers
        : { 'Content-Type': 'application/json', ...(headers || {}) },
      body: body && !isFormData && typeof body !== 'string' ? JSON.stringify(body) : body,
      ...rest,
    })
    if ((res.status === 502 || res.status === 503) && attempt < maxAttempts) {
      await new Promise((r) => setTimeout(r, attempt * 1500))
      continue
    }
    break
  }

  if (res.status === 204) return null
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    data = { detail: text }
  }
  if (!res.ok) {
    let msg = data?.detail || data?.error || data?.message || `Request failed (${res.status})`
    const rawLow = typeof msg === 'string' ? msg.trim().toLowerCase() : ''
    if (res.status === 503 && (!data?.detail || rawLow.startsWith('<!doctype') || rawLow.includes('service unavailable'))) {
      msg = 'Backend server is waking up or finishing a deploy (503). Wait 15–20 seconds and retry.'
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
