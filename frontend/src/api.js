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
    if (typeof msg !== 'string') msg = JSON.stringify(msg)
    const trimmed = msg.trim().toLowerCase()
    if (trimmed.startsWith('<!doctype') || trimmed.startsWith('<html')) {
      msg = res.status >= 502 && res.status <= 504
        ? `Server temporarily unavailable or request timed out (HTTP ${res.status}). Wait a moment and retry, or select fewer Regions when fetching live jobs.`
        : `Server returned an HTML error page (HTTP ${res.status}). Check Render logs if it persists.`
    }
    const err = new Error(msg)
    err.status = res.status
    throw err
  }
  return data
}
