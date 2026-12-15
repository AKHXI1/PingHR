import { apiFetch } from './api'

export async function launchGmailOAuth() {
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const data = await apiFetch(`/api/profile/gmail/auth-url?origin=${encodeURIComponent(origin)}`)
  const authUrl = data?.url
  if (!authUrl) {
    throw new Error('Google OAuth authorization URL unavailable.')
  }

  return new Promise((resolve, reject) => {
    const w = 540
    const h = 660
    const left = Math.max(0, Math.round((window.screen.width - w) / 2))
    const top = Math.max(0, Math.round((window.screen.height - h) / 2))
    const popup = window.open(
      authUrl,
      'pinghr_gmail_oauth',
      `width=${w},height=${h},left=${left},top=${top},noopener=no`,
    )

    if (!popup) {
      window.location.assign(authUrl)
      resolve({ redirected: true })
      return
    }

    let settled = false
    const cleanup = () => {
      window.removeEventListener('message', onMsg)
      clearInterval(pollClose)
      clearTimeout(timeoutId)
    }

    const onMsg = (event) => {
      if (event.origin !== window.location.origin) return
      const payload = event.data
      if (!payload || payload.type !== 'pinghr_gmail_oauth') return
      settled = true
      cleanup()
      if (payload.ok) {
        resolve({ ok: true, email: payload.email || '' })
      } else {
        reject(new Error(payload.error || 'Google sign-in was cancelled or failed.'))
      }
    }

    window.addEventListener('message', onMsg)

    const pollClose = setInterval(() => {
      if (settled) return
      try {
        if (popup.closed) {
          settled = true
          cleanup()
          resolve({ closed: true })
        }
      } catch {
        // Ignore cross-origin window.closed checks while consent page is on accounts.google.com
      }
    }, 500)

    const timeoutId = setTimeout(() => {
      if (settled) return
      settled = true
      cleanup()
      reject(new Error('Google sign-in timed out. Please try again.'))
    }, 180000)
  })
}

export async function disconnectGmailOAuth() {
  return apiFetch('/api/profile/gmail/disconnect', { method: 'POST' })
}
