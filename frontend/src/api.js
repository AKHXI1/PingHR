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
    const msg = data?.detail || data?.error || data?.message || `Request failed (${res.status})`
    const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg))
    err.status = res.status
    throw err
  }
  return data
}
