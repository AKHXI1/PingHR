import React, { useState } from 'react'
import { CheckCircle2, FileUp, Github, Sparkles } from 'lucide-react'
import { apiFetch } from '../api'

export default function OnboardingModal({ profile, onComplete, onNotify }) {
  const [headline, setHeadline] = useState(profile?.headline || '')
  const [location, setLocation] = useState(profile?.location || '')
  const [githubUser, setGithubUser] = useState(profile?.github_user || '')
  const [titlesText, setTitlesText] = useState((profile?.search?.titles || []).join(', '))
  const [locationsText, setLocationsText] = useState((profile?.search?.locations || []).join(', '))
  const [resumeFile, setResumeFile] = useState(null)
  const [skills, setSkills] = useState(profile?.all_skills || [])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  async function handleUploadResume(file) {
    if (!file) return
    setBusy(true)
    setErr('')
    try {
      const fd = new FormData()
      fd.append('file', file)
      const res = await apiFetch('/api/profile/resume', { method: 'POST', body: fd })
      setSkills(res.all_skills || [])
      setResumeFile(file.name)
      onNotify(`Resume parsed! Detected ${res.resume_skills.length} skills.`, 'ok')
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function handleFinish(e) {
    e.preventDefault()
    setBusy(true)
    setErr('')
    try {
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
          onboarding_completed: true,
        },
      })
      if (githubUser.trim()) {
        try {
          await apiFetch('/api/profile/github-sync', { method: 'POST' })
        } catch {
          // non-blocking during onboarding
        }
      }
      await onComplete()
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  async function handleSkip() {
    setBusy(true)
    setErr('')
    try {
      await apiFetch('/api/profile', {
        method: 'PUT',
        body: { onboarding_completed: true },
      })
      await onComplete()
    } catch (e) {
      setErr(e.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="modal-backdrop">
      <div className="modal-card">
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--accent-2)', fontWeight: 700, marginBottom: 6 }}>
          <Sparkles size={18} /> WELCOME TO YOUR WORKSPACE
        </div>
        <h2 style={{ margin: '0 0 6px' }}>Personalize JobPilot for your profile</h2>
        <p style={{ margin: '0 0 18px', fontSize: '0.88rem', color: 'var(--muted)' }}>
          Upload your resume and target roles so job scoring and cover letters match your exact background.
        </p>

        {err && <div className="banner err">{err}</div>}

        <div className="card" style={{ marginBottom: 16, background: 'var(--input-bg)' }}>
          <label className="field-label">1. Upload Resume (.pdf, .docx, .txt, .md)</label>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center' }}>
            <label className="btn primary" style={{ cursor: 'pointer' }}>
              <FileUp size={15} /> {resumeFile || profile?.resume_filename || 'Choose Resume File'}
              <input
                type="file"
                accept=".pdf,.docx,.txt,.md"
                style={{ display: 'none' }}
                onChange={(e) => handleUploadResume(e.target.files?.[0])}
              />
            </label>
            {skills.length > 0 && (
              <span className="pill high"><CheckCircle2 size={13} /> {skills.length} skills detected</span>
            )}
          </div>
          {skills.length > 0 && (
            <div className="chip-grid" style={{ marginTop: 10 }}>
              {skills.slice(0, 16).map((s) => <span key={s} className="pill mid">{s}</span>)}
            </div>
          )}
        </div>

        <form onSubmit={handleFinish}>
          <div className="grid-2">
            <div className="field">
              <label className="field-label">Your Headline / Role</label>
              <input className="input" placeholder="e.g. Full-Stack Python & React Developer" value={headline} onChange={(e) => setHeadline(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Your Current Location</label>
              <input className="input" placeholder="e.g. Bengaluru, India or Remote" value={location} onChange={(e) => setLocation(e.target.value)} />
            </div>
          </div>

          <div className="field">
            <label className="field-label"><Github size={13} style={{ verticalAlign: 'middle', marginRight: 4 }} />GitHub Username (optional)</label>
            <input className="input" placeholder="octocat" value={githubUser} onChange={(e) => setGithubUser(e.target.value)} />
          </div>

          <div className="field">
            <label className="field-label">Target Job Titles (comma-separated)</label>
            <input className="input" value={titlesText} onChange={(e) => setTitlesText(e.target.value)} />
          </div>

          <div className="field">
            <label className="field-label">Preferred Job Locations (comma-separated, leave blank for all worldwide &amp; local jobs)</label>
            <input className="input" placeholder="Leave blank for all locations, or e.g. India, Remote" value={locationsText} onChange={(e) => setLocationsText(e.target.value)} />
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginTop: 14 }}>
            <button type="button" className="btn" disabled={busy} onClick={handleSkip}>
              Skip to Dashboard
            </button>
            <button type="submit" className="btn primary" disabled={busy}>
              {busy ? 'Saving...' : 'Save & Enter Dashboard'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
