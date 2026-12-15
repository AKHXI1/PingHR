import React, { useEffect, useState } from 'react'
import {
  Activity, CheckCircle2, Copy, Download, ExternalLink, FileCheck2, FilePenLine, FileUp,
  Github, Kanban, Mail, Play, Rocket, Sparkles, X, Zap,
} from 'lucide-react'
import { apiFetch } from '../api'
import { disconnectGmailOAuth, launchGmailOAuth } from '../gmailOAuth'
import { STARTER_ROLE_PRESETS } from '../setupGuides'

const STEPS = [
  { id: 1, title: '1. Resume' },
  { id: 2, title: '2. Role & Area' },
  { id: 3, title: '3. Email Setup' },
  { id: 4, title: '4. Chrome Fill' },
  { id: 5, title: '5. How It Works' },
]

export default function OnboardingModal({
  profile,
  initialStep = 1,
  isReopened = false,
  onClose,
  onComplete,
  onNavigateTab,
  onNotify,
}) {
  const [step, setStep] = useState(initialStep || 1)
  const [headline, setHeadline] = useState(profile?.headline || '')
  const [location, setLocation] = useState(profile?.location || '')
  const [githubUser, setGithubUser] = useState(profile?.github_user || '')
  const [titlesText, setTitlesText] = useState((profile?.search?.titles || []).join(', '))
  const [locationsText, setLocationsText] = useState((profile?.search?.locations || []).join(', '))
  const [resumeFile, setResumeFile] = useState('')
  const [skills, setSkills] = useState(profile?.all_skills || [])
  const [extractedInfo, setExtractedInfo] = useState(null)
  const [detectedLocs, setDetectedLocs] = useState(() => (profile?.location ? [profile.location] : []))

  const [emailChoice, setEmailChoice] = useState(() => {
    if (profile?.keys?.gmail_oauth_set) return 'gmail_oauth'
    if (profile?.keys?.brevo_key_set) return 'brevo'
    if (profile?.keys?.google_oauth_available) return 'gmail_oauth'
    return 'brevo'
  })
  const [senderEmail, setSenderEmail] = useState(profile?.apply?.smtp_user || profile?.contact_email || '')
  const [brevoKey, setBrevoKey] = useState('')
  const [extConnected, setExtConnected] = useState(
    () => typeof document !== 'undefined' && document.documentElement?.dataset?.pinghrExt === '1'
  )

  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [stepMsg, setStepMsg] = useState('')
  const [ghProjects, setGhProjects] = useState(() => profile?.github?.projects || [])

  useEffect(() => {
    setStep(initialStep || 1)
  }, [initialStep])

  useEffect(() => {
    const onReady = () => setExtConnected(true)
    window.addEventListener('pinghr:ext-ready', onReady)
    window.postMessage({ type: 'PINGHR_PING_EXT' }, '*')
    return () => window.removeEventListener('pinghr:ext-ready', onReady)
  }, [])

  const keys = profile?.keys || {}
  const googleOAuthAvailable = Boolean(keys.google_oauth_available)
  const hasAnyEmailConfigured = Boolean(
    keys.gmail_oauth_set || keys.gmail_bridge_set || keys.brevo_key_set || keys.resend_key_set || keys.smtp_password_set
  )
  const hasResume = Boolean(resumeFile || profile?.resume_filename || (profile?.resume_text || '').trim())

  async function handleUploadResume(file) {
    if (!file) return
    setBusy('upload')
    setErr('')
    setStepMsg('')
    try {
      const fd = new FormData()
      fd.append('file', file)
      const res = await apiFetch('/api/profile/resume', { method: 'POST', body: fd })
      setSkills(res.all_skills || [])
      setResumeFile(res.resume_filename || file.name)
      const ext = res.extracted || {}
      const prof = res.profile || {}
      setExtractedInfo(ext)

      if (ext.headline) setHeadline(ext.headline)
      else if (prof.headline) setHeadline((cur) => cur || prof.headline)

      if (ext.location) setLocation(ext.location)
      else if (prof.location) setLocation((cur) => cur || prof.location)

      if (ext.github_user) setGithubUser(ext.github_user)
      else if (prof.github_user) setGithubUser((cur) => cur || prof.github_user)

      const nextTitles = (ext.suggested_titles?.length ? ext.suggested_titles : prof.search?.titles) || []
      if (nextTitles.length) setTitlesText(nextTitles.join(', '))

      if (ext.contact_email || prof.contact_email) {
        setSenderEmail((cur) => cur || ext.contact_email || prof.contact_email)
      }
      if (Array.isArray(ext.suggested_locations) && ext.suggested_locations.length) {
        setDetectedLocs(ext.suggested_locations)
      } else if (ext.location || prof.location) {
        setDetectedLocs([ext.location || prof.location])
      }

      const roleCount = nextTitles.length
      const extras = [
        `${res.resume_skills.length} skills`,
        roleCount ? `${roleCount} target role${roleCount > 1 ? 's' : ''}` : '',
        ext.location || '',
        ext.github_user ? `@${ext.github_user}` : '',
      ].filter(Boolean).join(' · ')
      setStepMsg(`Resume parsed cleanly! Auto-filled: ${extras}.`)
      onNotify(`Resume parsed! Detected ${res.resume_skills.length} skills.`, 'ok')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function saveProfileFields(markDone = false) {
    await apiFetch('/api/profile', {
      method: 'PUT',
      body: {
        headline,
        location,
        github_user: githubUser,
        search: {
          titles: titlesText.split(',').map((s) => s.trim()).filter(Boolean),
          locations: locationsText.split(',').map((s) => s.trim()).filter(Boolean),
        },
        ...(markDone ? { onboarding_completed: true } : {}),
      },
    })
  }

  async function handleFetchGithubInSetup() {
    if (!githubUser.trim()) {
      setErr('Enter your GitHub username or profile URL first.')
      return
    }
    setBusy('gh_sync')
    setErr('')
    setStepMsg('')
    try {
      const res = await apiFetch('/api/profile/github-sync', {
        method: 'POST',
        body: { github_user: githubUser.trim() },
      })
      if (res.github?.username) setGithubUser(res.github.username)
      if (res.all_skills) setSkills(res.all_skills)
      const repos = res.github?.projects || []
      setGhProjects(repos)
      setStepMsg(`Fetched ${repos.length} project(s) from GitHub (@${res.github?.username || githubUser.trim()})!`)
      onNotify(`Synced @${res.github?.username || githubUser.trim()}: ${repos.length} repos found.`, 'ok')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleNextFromStep1() {
    setBusy('save1')
    setErr('')
    try {
      await saveProfileFields(false)
      if (githubUser.trim()) {
        try {
          const res = await apiFetch('/api/profile/github-sync', {
            method: 'POST',
            body: { github_user: githubUser.trim() },
          })
          if (res?.github?.projects) setGhProjects(res.github.projects)
          if (res?.all_skills) setSkills(res.all_skills)
        } catch {
          // keep step transition non-blocking if GitHub is temporarily unreachable
        }
      }
      setStep(2)
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleNextFromStep2() {
    setBusy('save2')
    setErr('')
    try {
      await saveProfileFields(false)
      setStep(3)
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleConnectGmailOAuth() {
    setBusy('gmail_oauth')
    setErr('')
    setStepMsg('')
    try {
      const res = await launchGmailOAuth()
      if (res?.redirected) return
      await onComplete?.()
      if (res?.ok) {
        setStepMsg(`Gmail connected as ${res.email || 'your Google account'}! Ready to send & track replies.`)
      } else {
        setStepMsg('Checked Gmail connection status.')
      }
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleDisconnectGmailOAuth() {
    setBusy('gmail_disconnect')
    setErr('')
    setStepMsg('')
    try {
      await disconnectGmailOAuth()
      await onComplete?.()
      setStepMsg('Disconnected Gmail account.')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleTestConnectedGmail() {
    setBusy('email')
    setErr('')
    setStepMsg('')
    try {
      const res = await apiFetch('/api/profile/test-smtp', { method: 'POST' })
      setStepMsg(`Verified! Sending & inbox sync active via ${res.host} (${res.user}).`)
      onNotify(`Gmail verified (${res.user})!`, 'ok')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleSaveAndTestEmail() {
    if (emailChoice === 'manual_only') {
      setStep(4)
      return
    }
    setBusy('email')
    setErr('')
    setStepMsg('')
    try {
      await apiFetch('/api/profile', {
        method: 'PUT',
        body: {
          apply: {
            email_provider: emailChoice,
            smtp_user: senderEmail.trim(),
          },
          ...(senderEmail.trim() && !profile?.contact_email ? { contact_email: senderEmail.trim() } : {}),
        },
      })
      const secBody = {}
      if (emailChoice === 'brevo' && brevoKey.trim()) {
        secBody.brevo_key = brevoKey.trim()
      }
      if (Object.keys(secBody).length) {
        await apiFetch('/api/profile/secrets', { method: 'PUT', body: secBody })
      }
      const res = await apiFetch('/api/profile/test-smtp', { method: 'POST' })
      setStepMsg(`Connected! Ready to send via ${res.provider || emailChoice} (${res.user || senderEmail || 'Email'}).`)
      onNotify(`Email verified for ${res.user || senderEmail || 'your account'}!`, 'ok')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleFinishAndScan() {
    setBusy('finish')
    setErr('')
    try {
      await saveProfileFields(true)
      try {
        await apiFetch('/api/jobs/fetch', { method: 'POST', body: { use_cache_only: false, demo: false } })
      } catch {
        // If live boards fail temporarily, dashboard remains usable cleanly
      }
      await onComplete?.()
      onClose?.()
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  async function handleSkipOrClose() {
    if (isReopened && onClose) {
      onClose()
      return
    }
    setBusy('skip')
    setErr('')
    try {
      await apiFetch('/api/profile', { method: 'PUT', body: { onboarding_completed: true } })
      await onComplete?.()
      onClose?.()
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy('')
    }
  }

  function applyRolePreset(preset) {
    setTitlesText(preset.titles.join(', '))
    if (!headline.trim()) {
      setHeadline(preset.headline)
    }
    setStepMsg(`Loaded preset: ${preset.label}`)
  }

  return (
    <div className="modal-backdrop">
      <div className="modal-card setup-wizard-card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10, marginBottom: 10 }}>
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 7, color: 'var(--accent-2)', fontWeight: 700, fontSize: '0.78rem' }}>
              <Sparkles size={15} /> PINGHR QUICK SETUP GUIDE ({step}/5)
            </div>
            <h2 style={{ margin: '4px 0 2px', fontSize: '1.22rem' }}>
              {step === 1 && 'Step 1: Upload Your Resume'}
              {step === 2 && 'Step 2: Pick Target Jobs & Locations'}
              {step === 3 && 'Step 3: Connect Email for Auto Apply'}
              {step === 4 && 'Step 4: Connect Chrome Extension (Optional)'}
              {step === 5 && 'Step 5: How PingHR Works & Launch'}
            </h2>
          </div>
          <button
            type="button"
            className="btn sm"
            disabled={!!busy}
            onClick={handleSkipOrClose}
            aria-label="Close setup guide"
          >
            <X size={14} /> {isReopened ? 'Close' : 'Skip'}
          </button>
        </div>

        {/* Clickable 5-step progress rail */}
        <div className="setup-stepper" style={{ marginBottom: 14 }}>
          {STEPS.map((s) => (
            <button
              key={s.id}
              type="button"
              className={`setup-step-pill ${step === s.id ? 'active' : (step > s.id ? 'done' : '')}`}
              onClick={() => { setErr(''); setStepMsg(''); setStep(s.id) }}
            >
              {step > s.id ? <CheckCircle2 size={12} /> : null}
              <span>{s.title}</span>
            </button>
          ))}
        </div>

        {err && <div className="banner err" style={{ marginBottom: 12 }}>{err}</div>}
        {stepMsg && <div className="banner ok" style={{ marginBottom: 12 }}>{stepMsg}</div>}

        {/* STEP 1: RESUME */}
        {step === 1 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div className="card" style={{ background: 'var(--input-bg)', margin: 0 }}>
              <label className="field-label">Upload Resume (.pdf, .docx, Overleaf .tex, .txt)</label>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
                <label className="btn primary" style={{ cursor: 'pointer' }}>
                  <FileUp size={15} /> {busy === 'upload' ? 'Parsing...' : (resumeFile || profile?.resume_filename || 'Choose Resume File')}
                  <input
                    type="file"
                    accept=".pdf,.docx,.tex,.txt,.md"
                    style={{ display: 'none' }}
                    onChange={(e) => handleUploadResume(e.target.files?.[0])}
                  />
                </label>
                {hasResume && (
                  <span className="pill high"><CheckCircle2 size={13} /> {skills.length} skills extracted</span>
                )}
                {hasResume && onNavigateTab && (
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() => { onClose?.(); onNavigateTab('resume_editor') }}
                  >
                    <FilePenLine size={13} /> Inspect in Resume Editor
                  </button>
                )}
              </div>
              {skills.length > 0 && (
                <div className="chip-grid" style={{ marginTop: 10 }}>
                  {skills.slice(0, 14).map((s) => <span key={s} className="pill mid">{s}</span>)}
                </div>
              )}
              {extractedInfo && (extractedInfo.headline || extractedInfo.location || extractedInfo.experience_years || extractedInfo.github_user || extractedInfo.suggested_titles?.length > 0) && (
                <div style={{ fontSize: '0.78rem', color: 'var(--text)', marginTop: 10, padding: '8px 10px', borderRadius: 8, background: 'var(--panel)', border: '1px solid var(--border)' }}>
                  <strong>Fetched from resume:</strong>{' '}
                  {[
                    extractedInfo.headline && `Role: ${extractedInfo.headline}`,
                    extractedInfo.location && `Location: ${extractedInfo.location}`,
                    extractedInfo.experience_years && `Exp: ${extractedInfo.experience_years} yrs`,
                    extractedInfo.github_user && `GitHub: @${extractedInfo.github_user}`,
                    extractedInfo.suggested_titles?.length ? `Target titles: ${extractedInfo.suggested_titles.join(', ')}` : '',
                  ].filter(Boolean).join(' · ')}
                </div>
              )}
              <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 8 }}>
                PingHR reads your resume to pre-fill your profile, suggest matching job titles, and tailor PDF cover letters.
              </div>
            </div>

            <div className="grid-2">
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label">Your Headline / Role</label>
                <input
                  className="input"
                  autoComplete="off"
                  placeholder="e.g. Full Stack Engineer or Data Analyst"
                  value={headline}
                  onChange={(e) => setHeadline(e.target.value)}
                />
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label"><Github size={13} style={{ verticalAlign: 'middle', marginRight: 4 }} />GitHub Username (optional)</label>
                <div style={{ display: 'flex', gap: 6 }}>
                  <input
                    className="input"
                    autoComplete="off"
                    placeholder="e.g. your-username or github.com/your-username"
                    value={githubUser}
                    onChange={(e) => setGithubUser(e.target.value)}
                  />
                  <button type="button" className="btn sm" disabled={!!busy || !githubUser.trim()} onClick={handleFetchGithubInSetup} style={{ whiteSpace: 'nowrap' }}>
                    {busy === 'gh_sync' ? 'Fetching...' : 'Fetch Repos'}
                  </button>
                </div>
                {ghProjects.length > 0 && (
                  <div className="chip-grid" style={{ marginTop: 6 }}>
                    {ghProjects.slice(0, 5).map((gp) => (
                      <span key={gp.name} className="pill high" title={gp.description || gp.name}>{gp.name}</span>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div className="setup-footer">
              <span style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>Step 1 of 5</span>
              <button type="button" className="btn primary" disabled={!!busy} onClick={handleNextFromStep1}>
                {busy === 'save1' ? 'Saving...' : 'Save & Continue →'}
              </button>
            </div>
          </div>
        )}

        {/* STEP 2: TARGET ROLES & LOCATIONS */}
        {step === 2 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div>
              <label className="field-label">Quick Role Presets (1-click fills your job filters)</label>
              <div className="chip-grid">
                {STARTER_ROLE_PRESETS.map((pr) => (
                  <button
                    key={pr.id}
                    type="button"
                    className="chip-btn"
                    onClick={() => applyRolePreset(pr)}
                  >
                    {pr.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="field" style={{ marginBottom: 0 }}>
              <label className="field-label">Target Job Titles (comma-separated)</label>
              <input
                className="input"
                value={titlesText}
                onChange={(e) => setTitlesText(e.target.value)}
                placeholder="e.g. software engineer, backend developer, data analyst"
              />
            </div>

            <div className="grid-2">
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label">Your Home Location</label>
                <input
                  className="input"
                  placeholder="e.g. Austin, TX or London, UK or Remote"
                  value={location}
                  onChange={(e) => setLocation(e.target.value)}
                />
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label">Preferred Job Locations</label>
                <input
                  className="input"
                  placeholder="Leave blank for ALL worldwide & local jobs"
                  value={locationsText}
                  onChange={(e) => setLocationsText(e.target.value)}
                />
              </div>
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              <button type="button" className="btn sm" onClick={() => setLocationsText('')}>All Worldwide &amp; Local</button>
              <button type="button" className="btn sm" onClick={() => setLocationsText('Remote')}>Remote Only</button>
              {detectedLocs.map((loc) => (
                <button key={loc} type="button" className="btn sm" onClick={() => setLocationsText(`${loc}, Remote`)}>
                  {loc} + Remote
                </button>
              ))}
            </div>

            <div className="setup-footer">
              <button type="button" className="btn" onClick={() => setStep(1)}>← Back</button>
              <button type="button" className="btn primary" disabled={!!busy} onClick={handleNextFromStep2}>
                {busy === 'save2' ? 'Saving...' : 'Save & Continue →'}
              </button>
            </div>
          </div>
        )}

        {/* STEP 3: EMAIL SETUP */}
        {step === 3 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div style={{ fontSize: '0.83rem', color: 'var(--muted)' }}>
              Choose <strong>one</strong> way for PingHR Auto Apply to email HR (sending your tailored Resume PDF + Cover Letter PDF).
              {hasAnyEmailConfigured && <span className="pill high" style={{ marginLeft: 8 }}>Email Configured ✓</span>}
            </div>

            <div className="setup-choice-grid">
              <button
                type="button"
                className={`setup-choice-card ${emailChoice === 'gmail_oauth' ? 'active' : ''}`}
                onClick={() => setEmailChoice('gmail_oauth')}
              >
                <strong>Connect Gmail (1-Click)</strong>
                <span>Send &amp; sync replies with Google sign-in</span>
              </button>
              <button
                type="button"
                className={`setup-choice-card ${emailChoice === 'brevo' ? 'active' : ''}`}
                onClick={() => setEmailChoice('brevo')}
              >
                <strong>Brevo Free API</strong>
                <span>300 emails/day free · Works everywhere</span>
              </button>
              <button
                type="button"
                className={`setup-choice-card ${emailChoice === 'manual_only' ? 'active' : ''}`}
                onClick={() => setEmailChoice('manual_only')}
              >
                <strong>Skip (Manual Only)</strong>
                <span>Apply using Chrome extension only</span>
              </button>
            </div>

            {emailChoice === 'gmail_oauth' && (
              <div className="card" style={{ background: 'var(--input-bg)', margin: 0, display: 'grid', gap: 10 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                  <div>
                    <strong style={{ fontSize: '0.88rem' }}>1-Click Google Account Connection</strong>
                    <div style={{ fontSize: '0.79rem', color: 'var(--muted)', marginTop: 2 }}>
                      Emails send straight from your Gmail and replies/bounces sync automatically over HTTPS — no scripts or App Passwords needed.
                    </div>
                  </div>
                  {keys.gmail_oauth_set && (
                    <span className="pill high">Connected: {keys.gmail_oauth_email || 'Gmail'}</span>
                  )}
                </div>

                {!googleOAuthAvailable && (
                  <div className="banner warn" style={{ marginBottom: 0, fontSize: '0.8rem' }}>
                    <span>
                      1-Click Google OAuth is not configured on this server yet (requires <code>GOOGLE_CLIENT_ID</code> &amp; <code>GOOGLE_CLIENT_SECRET</code>). Select <strong>Brevo Free API</strong> above or add an App Password in <strong>Settings &amp; Keys</strong>.
                    </span>
                  </div>
                )}

                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={!!busy || !googleOAuthAvailable}
                    onClick={handleConnectGmailOAuth}
                  >
                    <Mail size={13} /> {busy === 'gmail_oauth' ? 'Waiting for Google...' : (keys.gmail_oauth_set ? 'Reconnect Gmail' : 'Connect Gmail with Google')}
                  </button>
                  {keys.gmail_oauth_set && (
                    <>
                      <button type="button" className="btn sm green" disabled={!!busy} onClick={handleTestConnectedGmail}>
                        <CheckCircle2 size={13} /> {busy === 'email' ? 'Testing...' : 'Test Connection'}
                      </button>
                      <button type="button" className="btn sm" disabled={!!busy} onClick={handleDisconnectGmailOAuth}>
                        Disconnect
                      </button>
                    </>
                  )}
                </div>
              </div>
            )}

            {emailChoice === 'brevo' && (
              <div className="card" style={{ background: 'var(--input-bg)', margin: 0, display: 'grid', gap: 8 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 6 }}>
                  <strong style={{ fontSize: '0.86rem' }}>Brevo Free API Setup</strong>
                  <a className="btn sm" href="https://app.brevo.com/settings/keys/api" target="_blank" rel="noreferrer">
                    Open Brevo Keys <ExternalLink size={12} />
                  </a>
                </div>
                <ol style={{ margin: 0, paddingLeft: 18, fontSize: '0.79rem', color: 'var(--muted)', display: 'grid', gap: 3 }}>
                  <li>Sign up free at <strong>Brevo.com</strong> and verify your personal email under <strong>Senders</strong>.</li>
                  <li>Create an API Key (<code>xkeysib-...</code>) under <strong>SMTP &amp; API → API Keys</strong> and paste below.</li>
                </ol>
                <div className="grid-2">
                  <input
                    className="input"
                    placeholder="Verified Sender Email"
                    value={senderEmail}
                    onChange={(e) => setSenderEmail(e.target.value)}
                  />
                  <input
                    className="input"
                    type="password"
                    placeholder={keys.brevo_key_set ? 'Saved ✓ (paste only to replace)' : 'xkeysib-...'}
                    value={brevoKey}
                    onChange={(e) => setBrevoKey(e.target.value)}
                  />
                </div>
                <div>
                  <button type="button" className="btn sm green" disabled={!!busy} onClick={handleSaveAndTestEmail}>
                    <Mail size={13} /> {busy === 'email' ? 'Testing...' : 'Save & Test Brevo'}
                  </button>
                </div>
              </div>
            )}

            {emailChoice === 'manual_only' && (
              <div className="banner warn" style={{ marginBottom: 0 }}>
                No problem — you can still use Manual Apply + Chrome Extension, Resume Editor, and ATS Checker right away, and add email later in Settings.
              </div>
            )}

            <div className="setup-footer">
              <button type="button" className="btn" onClick={() => setStep(2)}>← Back</button>
              <button type="button" className="btn primary" onClick={() => setStep(4)}>
                Continue to Chrome Auto-Fill →
              </button>
            </div>
          </div>
        )}

        {/* STEP 4: CHROME EXTENSION */}
        {step === 4 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
              <span style={{ fontSize: '0.84rem', color: 'var(--muted)' }}>
                For LinkedIn Easy Apply, Workday, and external forms using your signed-in Chrome browser.
              </span>
              <span className={`pill ${extConnected ? 'high' : 'mid'}`}>
                {extConnected ? 'Extension Connected ✓' : 'Optional · 15s Setup'}
              </span>
            </div>

            <div className="card" style={{ background: 'var(--input-bg)', margin: 0, display: 'grid', gap: 8 }}>
              <ol style={{ margin: 0, paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 5 }}>
                <li>Download and unzip the PingHR Chrome Extension using the button below.</li>
                <li>Open <code>chrome://extensions</code> in Chrome and turn ON <strong>Developer mode</strong> (top-right).</li>
                <li>Click <strong>Load unpacked</strong> → choose the extracted folder. It stays quiet on YouTube/normal sites and activates automatically on job forms!</li>
              </ol>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 4 }}>
                <a className="btn sm primary" href="/api/jobs/extension.zip" style={{ textDecoration: 'none' }}>
                  <Download size={13} /> Download Extension (.zip)
                </a>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => {
                    navigator.clipboard?.writeText('chrome://extensions')
                    onNotify('Copied chrome://extensions — paste in Chrome address bar!', 'ok')
                  }}
                >
                  <Copy size={12} /> Copy chrome://extensions
                </button>
              </div>
            </div>

            <div className="setup-footer">
              <button type="button" className="btn" onClick={() => setStep(3)}>← Back</button>
              <button type="button" className="btn primary" onClick={() => setStep(5)}>
                Next: See How PingHR Works →
              </button>
            </div>
          </div>
        )}

        {/* STEP 5: MENU TOUR & LAUNCH */}
        {step === 5 && (
          <div style={{ display: 'grid', gap: 12 }}>
            <div style={{ fontSize: '0.84rem', color: 'var(--muted)' }}>
              Here is your quick 10-second map of the PingHR workspace:
            </div>
            <div className="grid-2" style={{ gap: 8 }}>
              <div className="card" style={{ background: 'var(--input-bg)', margin: 0, padding: 10 }}>
                <strong style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.85rem' }}>
                  <Zap size={14} color="var(--accent-2)" /> Auto Apply Jobs
                </strong>
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 3 }}>
                  Jobs with verified HR emails. Sends your Tailored Resume PDF + Cover Letter PDF in 1 click.
                </div>
              </div>
              <div className="card" style={{ background: 'var(--input-bg)', margin: 0, padding: 10 }}>
                <strong style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.85rem' }}>
                  <ExternalLink size={14} color="var(--amber)" /> Manual Apply Jobs
                </strong>
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 3 }}>
                  LinkedIn, Workday &amp; Greenhouse portals. Opens in Chrome so the extension auto-fills + attaches PDF.
                </div>
              </div>
              <div className="card" style={{ background: 'var(--input-bg)', margin: 0, padding: 10 }}>
                <strong style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.85rem' }}>
                  <Kanban size={14} color="var(--cyan)" /> Pipeline Kanban
                </strong>
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 3 }}>
                  Tracks Applied → Replies → Interviews and tells you the exact next step for each reply.
                </div>
              </div>
              <div className="card" style={{ background: 'var(--input-bg)', margin: 0, padding: 10 }}>
                <strong style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.85rem' }}>
                  <FileCheck2 size={14} color="var(--green)" /> ATS Check &amp; Resume Editor
                </strong>
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 3 }}>
                  Overleaf LaTeX (<code>.tex</code>) sync, ATS-Friendly format gate, and live PDF export.
                </div>
              </div>
            </div>
            <div className="card" style={{ background: 'var(--input-bg)', margin: 0, padding: 10 }}>
              <strong style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.85rem' }}>
                <Activity size={14} color="var(--accent-2)" /> Autopilot &amp; Radar (Optional)
              </strong>
              <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 3 }}>
                Scans boards every 5 minutes, applies automatically during target work-hours, and recovers bounced leads.
              </div>
            </div>

            <div className="setup-footer">
              <button type="button" className="btn" onClick={() => setStep(4)}>← Back</button>
              <button type="button" className="btn green" disabled={!!busy} onClick={handleFinishAndScan}>
                <Rocket size={14} /> {busy === 'finish' ? 'Scanning Matching Jobs...' : (isReopened ? 'Save & Scan Jobs Now' : 'Finish Setup & Pull My First Jobs')}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
