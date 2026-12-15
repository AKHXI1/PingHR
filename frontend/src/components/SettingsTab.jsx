import React, { useEffect, useState } from 'react'
import { CheckCircle2, Copy, ExternalLink, HelpCircle, KeyRound, Mail, MailCheck, Save, Sliders, Sparkles } from 'lucide-react'
import { apiFetch } from '../api'
import { disconnectGmailOAuth, launchGmailOAuth } from '../gmailOAuth'
import { APPS_SCRIPT_SNIPPET } from '../setupGuides'

export default function SettingsTab({ profile, isPremium = false, onRequestPremium, onReloadProfile, onReloadJobs, onNotify }) {
  const [titles, setTitles] = useState('')
  const [exclude, setExclude] = useState('')
  const [locations, setLocations] = useState('')
  const [minScore, setMinScore] = useState(20)
  const [maxExp, setMaxExp] = useState(3)
  const [sources, setSources] = useState([])
  const [ghBoards, setGhBoards] = useState('')
  const [leverBoards, setLeverBoards] = useState('')
  const [ashbyBoards, setAshbyBoards] = useState('')
  const [srBoards, setSrBoards] = useState('')
  const [workdayBoards, setWorkdayBoards] = useState('')
  const [maxPerDay, setMaxPerDay] = useState(25)
  const [emailProvider, setEmailProvider] = useState('auto')
  const [smtpHost, setSmtpHost] = useState('smtp.gmail.com')
  const [smtpPort, setSmtpPort] = useState(465)
  const [smtpUser, setSmtpUser] = useState('')
  const [aiProvider, setAiProvider] = useState('auto')
  const [verifyMx, setVerifyMx] = useState(true)
  const [dedupeDomain, setDedupeDomain] = useState(true)
  const [attachCoverLetterPdf, setAttachCoverLetterPdf] = useState(true)
  const [tailorResumePerJob, setTailorResumePerJob] = useState(true)
  const [showAdvanced, setShowAdvanced] = useState(false)

  const [smtpPassword, setSmtpPassword] = useState('')
  const [gmailBridgeUrl, setGmailBridgeUrl] = useState('')
  const [brevoKey, setBrevoKey] = useState('')
  const [resendKey, setResendKey] = useState('')
  const [geminiKey, setGeminiKey] = useState('')
  const [anthropicKey, setAnthropicKey] = useState('')
  const [adzunaId, setAdzunaId] = useState('')
  const [adzunaKey, setAdzunaKey] = useState('')
  const [jsearchKey, setJsearchKey] = useState('')
  const [joobleKey, setJoobleKey] = useState('')
  const [busy, setBusy] = useState('')

  useEffect(() => {
    if (!profile) return
    setTitles((profile.search?.titles || []).join(', '))
    setExclude((profile.search?.exclude || []).join(', '))
    setLocations((profile.search?.locations || []).join(', '))
    setMinScore(profile.search?.min_score ?? 20)
    setMaxExp(profile.search?.max_experience_years ?? 3)
    setSources(profile.sources?.enabled || [])
    setGhBoards((profile.sources?.ats_boards?.greenhouse || []).join(', '))
    setLeverBoards((profile.sources?.ats_boards?.lever || []).join(', '))
    setAshbyBoards((profile.sources?.ats_boards?.ashby || []).join(', '))
    setSrBoards((profile.sources?.ats_boards?.smartrecruiters || []).join(', '))
    setWorkdayBoards((profile.sources?.ats_boards?.workday || []).join('\n'))
    setMaxPerDay(profile.apply?.max_per_day ?? 25)
    setEmailProvider(profile.apply?.email_provider || 'auto')
    setSmtpHost(profile.apply?.smtp_host || 'smtp.gmail.com')
    setSmtpPort(profile.apply?.smtp_port ?? 465)
    setSmtpUser(profile.apply?.smtp_user || '')
    setAiProvider(profile.ai?.provider || 'auto')
    setVerifyMx(profile.safety?.verify_mx ?? true)
    setDedupeDomain(profile.safety?.dedupe_domain ?? true)
    setAttachCoverLetterPdf(profile.apply?.attach_cover_letter_pdf ?? true)
    setTailorResumePerJob(profile.apply?.tailor_resume_per_job ?? true)
  }, [profile])

  async function savePreferences(rescore = false) {
    setBusy('prefs')
    try {
      await apiFetch('/api/profile', {
        method: 'PUT',
        body: {
          search: {
            titles: titles.split(',').map((s) => s.trim()).filter(Boolean),
            exclude: exclude.split(',').map((s) => s.trim()).filter(Boolean),
            locations: locations.split(',').map((s) => s.trim()).filter(Boolean),
            min_score: Number(minScore),
            max_experience_years: Number(maxExp),
          },
          sources: {
            enabled: sources,
            ats_boards: {
              greenhouse: ghBoards.split(',').map((s) => s.trim()).filter(Boolean),
              lever: leverBoards.split(',').map((s) => s.trim()).filter(Boolean),
              ashby: ashbyBoards.split(',').map((s) => s.trim()).filter(Boolean),
              smartrecruiters: srBoards.split(',').map((s) => s.trim()).filter(Boolean),
              workday: workdayBoards.split('\n').map((s) => s.trim()).filter(Boolean),
            },
          },
          apply: {
            max_per_day: Number(maxPerDay),
            email_provider: emailProvider,
            attach_cover_letter_pdf: attachCoverLetterPdf,
            tailor_resume_per_job: tailorResumePerJob,
            smtp_host: smtpHost,
            smtp_port: Number(smtpPort),
            smtp_user: smtpUser,
          },
          ai: { provider: aiProvider },
          safety: { verify_mx: verifyMx, dedupe_domain: dedupeDomain },
          rescore,
        },
      })
      onNotify(rescore ? 'Settings saved & queued jobs re-scored.' : 'Settings saved.', 'ok')
      await Promise.all([onReloadProfile(), onReloadJobs()])
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  function resolveEffectiveEmailProvider() {
    const nextProvider = (
      emailProvider === 'smtp' &&
      (gmailBridgeUrl.trim() || brevoKey.trim() || resendKey.trim()) &&
      !smtpPassword.trim()
    ) ? 'auto' : emailProvider
    if (nextProvider !== emailProvider) {
      setEmailProvider(nextProvider)
    }
    return nextProvider
  }

  async function syncEmailApplySettings(effectiveProvider = resolveEffectiveEmailProvider()) {
    const curApply = profile?.apply || {}
    const needsApplySync = (
      effectiveProvider !== (curApply.email_provider || 'auto') ||
      smtpUser !== (curApply.smtp_user || '') ||
      (showAdvanced && (
        smtpHost !== (curApply.smtp_host || 'smtp.gmail.com') ||
        Number(smtpPort) !== Number(curApply.smtp_port ?? 465)
      ))
    )
    if (!needsApplySync) return false
    await apiFetch('/api/profile', {
      method: 'PUT',
      body: {
        apply: {
          email_provider: effectiveProvider,
          smtp_user: smtpUser,
          ...(showAdvanced ? { smtp_host: smtpHost, smtp_port: Number(smtpPort) } : {}),
        },
      },
    })
    return true
  }

  async function saveSecrets(e) {
    e.preventDefault()
    setBusy('secrets')
    try {
      await syncEmailApplySettings()
      await apiFetch('/api/profile/secrets', {
        method: 'PUT',
        body: {
          smtp_password: smtpPassword || null,
          gmail_bridge_url: gmailBridgeUrl || null,
          brevo_key: brevoKey || null,
          resend_key: resendKey || null,
          gemini_key: geminiKey || null,
          anthropic_key: anthropicKey || null,
          adzuna_app_id: adzunaId || null,
          adzuna_app_key: adzunaKey || null,
          jsearch_key: jsearchKey || null,
          jooble_key: joobleKey || null,
        },
      })
      setSmtpPassword('')
      setGmailBridgeUrl('')
      setBrevoKey('')
      setResendKey('')
      setGeminiKey('')
      setAnthropicKey('')
      setAdzunaId('')
      setAdzunaKey('')
      setJsearchKey('')
      setJoobleKey('')
      onNotify('Encrypted credentials saved to your account.', 'ok')
      await Promise.all([onReloadProfile(), onReloadJobs()])
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function testSmtp() {
    setBusy('test-smtp')
    try {
      const syncedApply = await syncEmailApplySettings()
      const hasPendingEmailKey = Boolean(
        smtpPassword.trim() || gmailBridgeUrl.trim() || brevoKey.trim() || resendKey.trim()
      )
      if (hasPendingEmailKey) {
        await apiFetch('/api/profile/secrets', {
          method: 'PUT',
          body: {
            smtp_password: smtpPassword || null,
            gmail_bridge_url: gmailBridgeUrl || null,
            brevo_key: brevoKey || null,
            resend_key: resendKey || null,
          },
        })
        setSmtpPassword('')
        setGmailBridgeUrl('')
        setBrevoKey('')
        setResendKey('')
      }
      const res = await apiFetch('/api/profile/test-smtp', { method: 'POST' })
      if (syncedApply || hasPendingEmailKey) {
        await Promise.all([onReloadProfile(), onReloadJobs()])
      }
      onNotify(`Email connection verified via ${res.host} (${res.user}).`, 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleConnectGmail() {
    setBusy('gmail-oauth')
    try {
      const res = await launchGmailOAuth()
      if (res?.redirected) return
      await Promise.all([onReloadProfile(), onReloadJobs()])
      if (res?.ok) {
        onNotify(`Gmail connected (${res.email || 'your Google account'})!`, 'ok')
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleDisconnectGmail() {
    setBusy('gmail-disconnect')
    try {
      await disconnectGmailOAuth()
      await Promise.all([onReloadProfile(), onReloadJobs()])
      onNotify('Disconnected Gmail OAuth account.', 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  const keys = profile?.keys || {}
  const ALL_SOURCES = [
    'remotive', 'remoteok', 'arbeitnow', 'jobicy', 'weworkremotely', 'himalayas', 'workingnomads', 'hn_hiring',
    'greenhouse', 'lever', 'ashby', 'smartrecruiters', 'workday',
    'infopark', 'technopark', 'cyberpark', 'adzuna', 'jsearch', 'jooble', 'linkedin', 'partners',
  ]
  const PREMIUM_SOURCES = new Set(['workday', 'smartrecruiters', 'greenhouse', 'lever', 'ashby'])

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="card settings-mode-bar" style={{ padding: '10px 14px' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
          <div style={{ fontSize: '0.84rem', color: 'var(--muted)' }}>
            <strong style={{ color: 'var(--text)' }}>
              {showAdvanced ? '🛠️ Advanced Power Settings' : '⚡ Quick Setup Mode (Essentials Only)'}
            </strong>{' '}
            — {showAdvanced ? 'All job boards, custom slugs, and optional API keys shown.' : 'Shows only your core job search & email setup so configuration takes 2 minutes.'}
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button
              type="button"
              className={`btn sm ${!showAdvanced ? 'primary' : ''}`}
              onClick={() => setShowAdvanced(false)}
            >
              <Sparkles size={13} /> Quick Setup
            </button>
            <button
              type="button"
              className={`btn sm ${showAdvanced ? 'primary' : ''}`}
              onClick={() => setShowAdvanced(true)}
            >
              <Sliders size={13} /> Advanced Settings
            </button>
          </div>
        </div>
      </div>

    <div className="grid-2">
      <div className="card">
        <h3 style={{ margin: '0 0 12px', display: 'flex', alignItems: 'center', gap: 8 }}>
          <Sliders size={18} /> {showAdvanced ? 'Search, Sources & Outreach Rules' : '1. Essential Search & Email Rules'}
        </h3>
        <div className="field">
          <label className="field-label">Target Job Titles (comma-separated) <span className="pill high">Required</span></label>
          <textarea className="input" rows={2} value={titles} onChange={(e) => setTitles(e.target.value)} />
        </div>
        {showAdvanced && (
          <div className="field">
            <label className="field-label">Excluded Title Keywords</label>
            <textarea className="input" rows={2} value={exclude} onChange={(e) => setExclude(e.target.value)} />
          </div>
        )}
        <div className="field">
          <label className="field-label">Allowed Locations (leave blank for all worldwide &amp; local jobs)</label>
          <input className="input" placeholder="e.g. Remote, United States, UK (or blank for anywhere)" value={locations} onChange={(e) => setLocations(e.target.value)} />
        </div>

        <div className={showAdvanced ? 'grid-3' : 'grid-2'}>
          <div className="field">
            <label className="field-label">Min Score (%)</label>
            <input className="input" type="number" min={0} max={100} value={minScore} onChange={(e) => setMinScore(e.target.value)} />
          </div>
          {showAdvanced && (
            <div className="field">
              <label className="field-label">Max Exp (yrs)</label>
              <input className="input" type="number" min={0} max={20} value={maxExp} onChange={(e) => setMaxExp(e.target.value)} />
            </div>
          )}
          <div className="field">
            <label className="field-label">Daily Send Cap ({isPremium ? 'max 100' : 'Free max 5'})</label>
            <input
              className="input"
              type="number"
              min={1}
              max={isPremium ? 100 : 5}
              value={isPremium ? maxPerDay : Math.min(5, Number(maxPerDay || 5))}
              onChange={(e) => setMaxPerDay(e.target.value)}
            />
          </div>
        </div>

        {showAdvanced && (
          <>
            <div className="field">
              <label className="field-label">
                Enabled Job Sources {!isPremium && <span style={{ color: 'var(--amber)' }}>(MNC Portals require PRO)</span>}
              </label>
              <div className="chip-grid">
                {ALL_SOURCES.map((s) => {
                  const locked = !isPremium && PREMIUM_SOURCES.has(s)
                  return (
                    <button
                      key={s}
                      type="button"
                      className={`chip-btn ${sources.includes(s) && !locked ? 'active' : ''}`}
                      onClick={() => {
                        if (locked) {
                          onNotify(`Direct MNC portal '${s}' is a Premium feature.`, 'warn')
                          onRequestPremium?.()
                          return
                        }
                        setSources((p) => p.includes(s) ? p.filter((x) => x !== s) : [...p, s])
                      }}
                    >
                      {s}{locked ? ' 🔒' : ''}
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="grid-3">
              <div className="field">
                <label className="field-label">Greenhouse Company Slugs</label>
                <input className="input" placeholder="gitlab, stripe, figma" value={ghBoards} onChange={(e) => setGhBoards(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Lever Company Slugs</label>
                <input className="input" placeholder="spotify, palantir" value={leverBoards} onChange={(e) => setLeverBoards(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Ashby Company Slugs</label>
                <input className="input" placeholder="linear, ramp" value={ashbyBoards} onChange={(e) => setAshbyBoards(e.target.value)} />
              </div>
            </div>

            <div className="grid-2">
              <div className="field">
                <label className="field-label">SmartRecruiters MNC Slugs</label>
                <input className="input" placeholder="BoschGroup, ServiceNow" value={srBoards} onChange={(e) => setSrBoards(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Workday MNC Career URLs (one per line)</label>
                <textarea className="input" rows={2} placeholder="https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite" value={workdayBoards} onChange={(e) => setWorkdayBoards(e.target.value)} />
              </div>
            </div>

            <div className="grid-3">
              <div className="field">
                <label className="field-label">SMTP Host</label>
                <input className="input" value={smtpHost} onChange={(e) => setSmtpHost(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">SMTP Port</label>
                <input className="input" type="number" value={smtpPort} onChange={(e) => setSmtpPort(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">AI Provider</label>
                <select className="input" value={aiProvider} onChange={(e) => setAiProvider(e.target.value)}>
                  <option value="auto">Auto (Gemini/Claude/Smart)</option>
                  <option value="gemini">Gemini Only</option>
                  <option value="claude">Claude Only</option>
                  <option value="template">Built-in Smart Matcher</option>
                </select>
              </div>
            </div>
          </>
        )}

        <div className="grid-2">
          <div className="field">
            <label className="field-label">Email Delivery Method <span className="pill high">Required for Auto</span></label>
            <select className="input" value={emailProvider} onChange={(e) => setEmailProvider(e.target.value)}>
              <option value="auto">Auto (Gmail OAuth / Brevo / Resend → SMTP)</option>
              <option value="gmail_oauth">Gmail OAuth (1-Click Google · Recommended)</option>
              <option value="brevo">Brevo HTTPS API (Free 300/day)</option>
              <option value="resend">Resend HTTPS API (Free 100/day)</option>
              <option value="gmail_bridge">Gmail Apps Script (Advanced Legacy)</option>
              <option value="smtp">Direct SMTP (Local / Paid Host)</option>
            </select>
          </div>
          <div className="field">
            <label className="field-label">Sender Email Address (Your Gmail) <span className="pill high">Required</span></label>
            <input className="input" placeholder="you@gmail.com" value={smtpUser} onChange={(e) => setSmtpUser(e.target.value)} />
          </div>
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 16, marginBottom: 14, fontSize: '0.86rem' }}>
          <label><input type="checkbox" checked={tailorResumePerJob} onChange={(e) => setTailorResumePerJob(e.target.checked)} /> Auto-tailor Resume PDF per job (real skills &amp; projects)</label>
          <label><input type="checkbox" checked={attachCoverLetterPdf} onChange={(e) => setAttachCoverLetterPdf(e.target.checked)} /> Attach tailored Cover Letter PDF (with Resume)</label>
          {showAdvanced && (
            <>
              <label><input type="checkbox" checked={verifyMx} onChange={(e) => setVerifyMx(e.target.checked)} /> Verify DNS MX before sending</label>
              <label><input type="checkbox" checked={dedupeDomain} onChange={(e) => setDedupeDomain(e.target.checked)} /> Dedupe company domains</label>
            </>
          )}
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          <button type="button" className="btn primary" disabled={!!busy} onClick={() => savePreferences(false)}>
            <Save size={14} /> Save Settings
          </button>
          <button type="button" className="btn" disabled={!!busy} onClick={() => savePreferences(true)}>
            Save &amp; Re-score Queue
          </button>
        </div>
      </div>

      <form className="card" onSubmit={saveSecrets}>
        <h3 style={{ margin: '0 0 8px', display: 'flex', alignItems: 'center', gap: 8 }}>
          <KeyRound size={18} /> {showAdvanced ? 'Encrypted Personal Keys' : '2. Email Connection'}
        </h3>
        <p style={{ margin: '0 0 14px', fontSize: '0.83rem', color: 'var(--muted)' }}>
          Connect Gmail in one click for HTTPS sending + reply tracking, or use Brevo / Resend / SMTP keys (encrypted with Fernet per account).
        </p>

        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12, marginBottom: 14, display: 'grid', gap: 8 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
            <div>
              <strong style={{ fontSize: '0.88rem' }}>1-Click Gmail Account Connection (Recommended)</strong>
              <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 2 }}>
                Sign in with Google once to send directly from Gmail &amp; track replies over HTTPS (works on Render Free without App Passwords).
              </div>
            </div>
            {keys.gmail_oauth_set && (
              <span className="pill high"><CheckCircle2 size={12} /> {keys.gmail_oauth_email || 'Connected'}</span>
            )}
          </div>
          {!keys.google_oauth_available && (
            <div className="banner warn" style={{ marginBottom: 0, fontSize: '0.78rem' }}>
              <span>
                Google OAuth is not configured on this server yet (missing <code>GOOGLE_CLIENT_ID</code> / <code>GOOGLE_CLIENT_SECRET</code>). Use <strong>Brevo API Key</strong> or <strong>SMTP App Password</strong> below.
              </span>
            </div>
          )}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            <button
              type="button"
              className="btn sm primary"
              disabled={!!busy || !keys.google_oauth_available}
              onClick={handleConnectGmail}
            >
              <Mail size={13} /> {busy === 'gmail-oauth' ? 'Waiting for Google...' : (keys.gmail_oauth_set ? 'Reconnect Gmail' : 'Connect Gmail with Google')}
            </button>
            {keys.gmail_oauth_set && (
              <button type="button" className="btn sm" disabled={!!busy} onClick={handleDisconnectGmail}>
                Disconnect
              </button>
            )}
          </div>
        </div>

        {(emailProvider === 'smtp' || (keys.smtp_password_set && !keys.gmail_oauth_set && !keys.gmail_bridge_set && !keys.brevo_key_set && !keys.resend_key_set)) && (
          <div className="banner warn" style={{ marginBottom: 12, fontSize: '0.8rem' }}>
            <span>
              <strong>Cloud Hosting Note (Render Free):</strong> Outbound SMTP ports <code>465/587</code> are blocked on Render Free (<code>Network is unreachable</code>). Use <strong>1-Click Connect Gmail</strong> above or add a free <strong>Brevo API Key</strong> with Delivery Method set to <strong>Auto</strong> to send over HTTPS.
            </span>
          </div>
        )}

        {(showAdvanced || emailProvider === 'auto' || emailProvider === 'brevo' || emailProvider === 'resend') && (
          <div className="grid-2">
            {(showAdvanced || emailProvider === 'auto' || emailProvider === 'brevo') && (
              <div className="field">
                <label className="field-label">
                  Brevo API Key (Optional · 300/day free) {keys.brevo_key_set && <span className="pill high">Configured</span>}
                </label>
                <input className="input" type="password" placeholder="xkeysib-..." value={brevoKey} onChange={(e) => setBrevoKey(e.target.value)} />
              </div>
            )}
            {(showAdvanced || emailProvider === 'auto' || emailProvider === 'resend') && (
              <div className="field">
                <label className="field-label">
                  Resend API Key (Optional · 100/day) {keys.resend_key_set && <span className="pill high">Configured</span>}
                </label>
                <input className="input" type="password" placeholder="re_..." value={resendKey} onChange={(e) => setResendKey(e.target.value)} />
              </div>
            )}
          </div>
        )}

        {(showAdvanced || emailProvider === 'smtp') && (
          <div className="field">
            <label className="field-label">
              SMTP / Gmail App Password {keys.smtp_password_set && <span className="pill high">Configured</span>}
            </label>
            <input className="input" type="password" placeholder="16-char Gmail App Password" value={smtpPassword} onChange={(e) => setSmtpPassword(e.target.value)} />
            <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 4 }}>
              Used for IMAP inbox reply tracking &amp; direct SMTP on local/self-hosted servers.
            </div>
          </div>
        )}

        {(showAdvanced || emailProvider === 'gmail_bridge' || keys.gmail_bridge_set) && (
          <details open={emailProvider === 'gmail_bridge'} style={{ marginBottom: 12 }}>
            <summary style={{ cursor: 'pointer', fontSize: '0.8rem', color: 'var(--muted)', marginBottom: 6 }}>
              Advanced / Legacy Fallback: Google Apps Script Web App {keys.gmail_bridge_set && <span className="pill high">Configured</span>}
            </summary>
            <div className="field" style={{ marginBottom: 0 }}>
              <input className="input" type="password" placeholder="https://script.google.com/macros/s/.../exec" value={gmailBridgeUrl} onChange={(e) => setGmailBridgeUrl(e.target.value)} />
              <div style={{ fontSize: '0.74rem', color: 'var(--muted)', marginTop: 4 }}>
                Optional self-deployed HTTPS relay if Google OAuth is unavailable on your server.
              </div>
            </div>
          </details>
        )}

        {showAdvanced && (
          <>
            <div className="field">
              <label className="field-label">
                Gemini API Key (Optional) {keys.gemini_key_set && <span className="pill high">Configured</span>}
              </label>
              <input className="input" type="password" placeholder="AIza..." value={geminiKey} onChange={(e) => setGeminiKey(e.target.value)} />
            </div>

            <div className="field">
              <label className="field-label">
                Anthropic Claude API Key (Optional) {keys.anthropic_key_set && <span className="pill high">Configured</span>}
              </label>
              <input className="input" type="password" placeholder="sk-ant-..." value={anthropicKey} onChange={(e) => setAnthropicKey(e.target.value)} />
            </div>

            <div className="grid-2">
              <div className="field">
                <label className="field-label">Adzuna App ID {keys.adzuna_set && <span className="pill high">Configured</span>}</label>
                <input className="input" type="password" value={adzunaId} onChange={(e) => setAdzunaId(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Adzuna App Key</label>
                <input className="input" type="password" value={adzunaKey} onChange={(e) => setAdzunaKey(e.target.value)} />
              </div>
            </div>

            <div className="grid-2">
              <div className="field">
                <label className="field-label">JSearch RapidAPI Key {keys.jsearch_key_set && <span className="pill high">Configured</span>}</label>
                <input className="input" type="password" placeholder="RapidAPI X-RapidAPI-Key" value={jsearchKey} onChange={(e) => setJsearchKey(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Jooble Global API Key {keys.jooble_key_set && <span className="pill high">Configured</span>}</label>
                <input className="input" type="password" placeholder="Jooble API key" value={joobleKey} onChange={(e) => setJoobleKey(e.target.value)} />
              </div>
            </div>
          </>
        )}

        {!showAdvanced && (
          <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginBottom: 10 }}>
            Need Gemini AI, JSearch, Jooble, or IMAP reply tracking? Switch to <strong>Advanced Settings</strong> above anytime.
          </div>
        )}

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 8 }}>
          <button type="submit" className="btn primary" disabled={!!busy}>
            <Save size={14} /> {busy === 'secrets' ? 'Encrypting...' : 'Save Encrypted Keys'}
          </button>
          <button type="button" className="btn" disabled={!!busy} onClick={testSmtp}>
            <MailCheck size={14} /> {busy === 'test-smtp' ? 'Testing...' : 'Test Email Connection'}
          </button>
        </div>
      </form>
    </div>

    <div className="card">
      <h3 style={{ margin: '0 0 10px', display: 'flex', alignItems: 'center', gap: 8 }}>
        <HelpCircle size={18} /> Step-by-Step Setup Guides for Keys &amp; APIs
      </h3>
      <div className="grid-2">
        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6, gap: 6 }}>
            <strong>1. Connect Gmail in 1-Click (Google OAuth · Recommended)</strong>
            <button
              type="button"
              className="btn sm primary"
              disabled={!!busy || !keys.google_oauth_available}
              onClick={handleConnectGmail}
            >
              <Mail size={12} /> {keys.gmail_oauth_set ? 'Reconnect' : 'Connect Gmail'}
            </button>
          </div>
          <ol style={{ margin: '6px 0 8px', paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
            <li>Click <strong>Connect Gmail</strong> above and approve sending + reading replies/sent mail in the Google consent popup.</li>
            <li>PingHR sends applications straight from your Gmail over HTTPS and detects HR replies automatically.</li>
          </ol>
          <details style={{ marginTop: 6 }}>
            <summary style={{ cursor: 'pointer', fontSize: '0.78rem', color: 'var(--muted)' }}>
              Advanced Legacy Alternative: Deploy Google Apps Script
            </summary>
            <div style={{ marginTop: 8, display: 'grid', gap: 6 }}>
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => {
                    navigator.clipboard?.writeText(APPS_SCRIPT_SNIPPET)
                    onNotify('Apps Script code copied!', 'ok')
                  }}
                >
                  <Copy size={12} /> Copy Script
                </button>
                <a className="btn sm" href="https://script.google.com/home/start" target="_blank" rel="noreferrer">
                  Apps Script <ExternalLink size={12} />
                </a>
              </div>
              <ol style={{ margin: 0, paddingLeft: 18, fontSize: '0.78rem', color: 'var(--muted)', display: 'grid', gap: 3 }}>
                <li>Open <strong>script.google.com</strong> → <strong>New project</strong> and paste the copied script.</li>
                <li>Deploy as <strong>Web app</strong> (Execute as: <strong>Me</strong>, Who has access: <strong>Anyone</strong>) and paste the <code>/exec</code> URL into the Advanced fallback field above.</li>
              </ol>
              <pre style={{ margin: 0, padding: 8, borderRadius: 6, background: 'var(--panel)', border: '1px solid var(--border)', fontSize: '0.7rem', overflowX: 'auto' }}>
                {APPS_SCRIPT_SNIPPET}
              </pre>
            </div>
          </details>
        </div>

        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong>2. Brevo Free HTTPS Email (Alternative · 300/day)</strong>
            <a className="btn sm" href="https://app.brevo.com/settings/keys/api" target="_blank" rel="noreferrer">
              Open Brevo <ExternalLink size={12} />
            </a>
          </div>
          <ol style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
            <li>Create a free account on <strong>Brevo.com</strong> (no credit card required).</li>
            <li>Verify your personal Gmail under <strong>Senders &amp; IP → Senders</strong>.</li>
            <li>Create an API Key under <strong>SMTP &amp; API → API Keys</strong> (<code>xkeysib-...</code>) and paste it into <strong>Brevo API Key</strong> above.</li>
            <li>Set <strong>Sender Email Address</strong> to that verified Gmail, click <strong>Save Encrypted Keys</strong>, then <strong>Test Email Connection</strong>.</li>
          </ol>
        </div>

        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong>3. Gmail SMTP / IMAP (Local PC / Paid Host &amp; Reply Tracking)</strong>
            <a className="btn sm" href="https://myaccount.google.com/apppasswords" target="_blank" rel="noreferrer">
              Open Google <ExternalLink size={12} />
            </a>
          </div>
          <ol style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
            <li>Make sure <strong>2-Step Verification</strong> is turned ON in your Google Account Security settings.</li>
            <li>Open <strong>App passwords</strong>, enter an app name like <code>PingHR</code>, and click <strong>Create</strong>.</li>
            <li>Copy the 16-letter password and paste it into <strong>SMTP / Gmail App Password</strong> above.</li>
            <li>Make sure <strong>SMTP / Gmail Sender Address</strong> matches your Gmail address (Host: <code>smtp.gmail.com</code>, Port: <code>465</code>).</li>
            <li>Click <strong>Save Encrypted Keys</strong>, then <strong>Test Email Connection</strong>.</li>
          </ol>
        </div>

        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong>4. Google Gemini API Key (AI Cover Letters)</strong>
            <a className="btn sm" href="https://aistudio.google.com/apikey" target="_blank" rel="noreferrer">
              Google AI Studio <ExternalLink size={12} />
            </a>
          </div>
          <ol style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
            <li>Sign in to <strong>Google AI Studio</strong> and click <strong>Create API key</strong>.</li>
            <li>Copy the generated key (starts with <code>AIza...</code>) and paste it into <strong>Gemini API Key</strong>.</li>
            <li>Click <strong>Save Encrypted Keys</strong>. The sidebar will switch to <strong>Gemini API</strong>.</li>
            <li>Without an AI key, PingHR automatically uses the built-in <strong>Smart Resume+JD</strong> matcher at zero cost.</li>
          </ol>
        </div>

        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong>5. Anthropic Claude API Key (Optional)</strong>
            <a className="btn sm" href="https://console.anthropic.com/settings/keys" target="_blank" rel="noreferrer">
              Anthropic Console <ExternalLink size={12} />
            </a>
          </div>
          <ol style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
            <li>Open the <strong>Anthropic Console → API Keys</strong> and create a new key (starts with <code>sk-ant-...</code>).</li>
            <li>Paste it above, save, and set <strong>AI Provider</strong> to <strong>Auto</strong> or <strong>Claude Only</strong>.</li>
          </ol>
        </div>

        <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong>6. Worldwide Aggregators (Adzuna, JSearch, Jooble)</strong>
            <a className="btn sm" href="https://rapidapi.com/letscrape-6bRBa3QguO5/api/jsearch" target="_blank" rel="noreferrer">
              JSearch RapidAPI <ExternalLink size={12} />
            </a>
          </div>
          <ol style={{ margin: '6px 0 0', paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
            <li><strong>JSearch (LinkedIn, Indeed, Glassdoor, ZipRecruiter)</strong>: Subscribe to the free tier on RapidAPI and paste your <code>X-RapidAPI-Key</code> above.</li>
            <li><strong>Jooble (60+ Countries)</strong>: Request a free API key at <a href="https://jooble.org/api/about" target="_blank" rel="noreferrer" style={{ color: 'var(--accent-2)' }}>jooble.org/api/about</a>.</li>
            <li><strong>Adzuna</strong>: Register at <a href="https://developer.adzuna.com/" target="_blank" rel="noreferrer" style={{ color: 'var(--accent-2)' }}>developer.adzuna.com</a> for App ID &amp; Key.</li>
            <li><strong>MNC Career Portals &amp; Global Boards</strong> (Workday, SmartRecruiters, Greenhouse, Lever, Ashby, Remotive, RemoteOK, Arbeitnow, Jobicy, WeWorkRemotely, Himalayas, WorkingNomads, HN) work with <strong>zero API keys</strong>.</li>
          </ol>
        </div>
      </div>
    </div>
    </div>
  )
}
