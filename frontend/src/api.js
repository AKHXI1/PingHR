export async function apiFetch(path, options = {}) {
  const { body, headers, ...rest } = options
  const isFormData = body instanceof FormData
  const res = await fetch(path, {
    credentials: 'include',
    headers: isFormData
      ? headers
      : { 'Content-Type': 'application/json', ...(headers || {}) },
    body: body && !isFormData && typeof body !== 'string' ? JSON.stringify(body) : body,
    ...rest,
  })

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
    if (typeof msg === 'string' && msg.trim().toLowerCase().startsWith('<!doctype')) {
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
