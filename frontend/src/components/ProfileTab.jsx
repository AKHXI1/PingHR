import React, { useEffect, useState } from 'react'
import { FileUp, Github, Plus, Save } from 'lucide-react'
import { apiFetch } from '../api'

export default function ProfileTab({ profile, onReloadProfile, onReloadJobs, onNotify }) {
  const [fullName, setFullName] = useState('')
  const [contactEmail, setContactEmail] = useState('')
  const [phone, setPhone] = useState('')
  const [location, setLocation] = useState('')
  const [headline, setHeadline] = useState('')
  const [summary, setSummary] = useState('')
  const [availabilityNote, setAvailabilityNote] = useState('')
  const [githubUser, setGithubUser] = useState('')
  const [linksText, setLinksText] = useState('')
  const [customSkills, setCustomSkills] = useState([])
  const [newSkill, setNewSkill] = useState('')
  const [resumeText, setResumeText] = useState('')
  const [busy, setBusy] = useState('')

  useEffect(() => {
    if (!profile) return
    setFullName(profile.full_name || '')
    setContactEmail(profile.contact_email || '')
    setPhone(profile.phone || '')
    setLocation(profile.location || '')
    setHeadline(profile.headline || '')
    setSummary(profile.summary || '')
    setAvailabilityNote(profile.availability_note || '')
    setGithubUser(profile.github_user || '')
    setLinksText((profile.links || []).join('\n'))
    setCustomSkills(profile.custom_skills || [])
    setResumeText(profile.resume_text || '')
  }, [profile])

  async function handleSave(rescore = false) {
    setBusy('save')
    try {
      await apiFetch('/api/profile', {
        method: 'PUT',
        body: {
          full_name: fullName,
          contact_email: contactEmail,
          phone,
          location,
          headline,
          summary,
          availability_note: availabilityNote,
          github_user: githubUser,
          links: linksText.split('\n').map((s) => s.trim()).filter(Boolean),
          custom_skills: customSkills,
          resume_text_override: resumeText,
          rescore,
        },
      })
      onNotify(rescore ? 'Saved profile & re-scored queued jobs!' : 'Profile saved.', 'ok')
      await onReloadProfile()
      if (rescore) await onReloadJobs()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleUpload(file) {
    if (!file) return
    setBusy('upload')
    try {
      const fd = new FormData()
      fd.append('file', file)
      const res = await apiFetch('/api/profile/resume', { method: 'POST', body: fd })
      onNotify(`Uploaded ${res.resume_filename} (${res.resume_skills.length} skills detected).`, 'ok')
      await Promise.all([onReloadProfile(), onReloadJobs()])
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSyncGitHub() {
    setBusy('github')
    try {
      await apiFetch('/api/profile', { method: 'PUT', body: { github_user: githubUser } })
      const res = await apiFetch('/api/profile/github-sync', { method: 'POST' })
      onNotify(`Synced @${res.github.username}: ${res.github.projects.length} repos found.`, 'ok')
      await Promise.all([onReloadProfile(), onReloadJobs()])
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  function addCustomSkill() {
    const clean = newSkill.trim().toLowerCase()
    if (clean && !customSkills.includes(clean)) {
      setCustomSkills([...customSkills, clean])
    }
    setNewSkill('')
  }

  const ghProjects = profile?.github?.projects || []

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="grid-2">
        <div className="card">
          <h3 style={{ margin: '0 0 12px' }}>Candidate Identity</h3>
          <div className="grid-2">
            <div className="field">
              <label className="field-label">Full Name</label>
              <input className="input" value={fullName} onChange={(e) => setFullName(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Public Contact Email</label>
              <input className="input" value={contactEmail} onChange={(e) => setContactEmail(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Phone</label>
              <input className="input" value={phone} onChange={(e) => setPhone(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Location</label>
              <input className="input" value={location} onChange={(e) => setLocation(e.target.value)} />
            </div>
          </div>

          <div className="field">
            <label className="field-label">Headline / Role</label>
            <input className="input" placeholder="e.g. Backend Python Engineer" value={headline} onChange={(e) => setHeadline(e.target.value)} />
          </div>

          <div className="field">
            <label className="field-label">Short Bio / Summary (used in cover letters)</label>
            <textarea className="input" rows={3} value={summary} onChange={(e) => setSummary(e.target.value)} />
          </div>

          <div className="field">
            <label className="field-label">Availability Note (optional)</label>
            <input className="input" placeholder="e.g. Available immediately, open to remote or relocation." value={availabilityNote} onChange={(e) => setAvailabilityNote(e.target.value)} />
          </div>

          <div className="field">
            <label className="field-label">Portfolio / LinkedIn / GitHub URLs (one per line)</label>
            <textarea className="input" rows={3} value={linksText} onChange={(e) => setLinksText(e.target.value)} />
          </div>

          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn primary" disabled={!!busy} onClick={() => handleSave(false)}>
              <Save size={14} /> Save Profile
            </button>
            <button type="button" className="btn" disabled={!!busy} onClick={() => handleSave(true)}>
              Save & Re-score Jobs
            </button>
          </div>
        </div>

        <div className="card">
          <h3 style={{ margin: '0 0 12px' }}>Resume & Dynamic Skills</h3>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center', marginBottom: 12 }}>
            <label className="btn primary" style={{ cursor: 'pointer' }}>
              <FileUp size={14} /> {busy === 'upload' ? 'Parsing...' : 'Upload New Resume'}
              <input type="file" accept=".pdf,.docx,.txt,.md" style={{ display: 'none' }} onChange={(e) => handleUpload(e.target.files?.[0])} />
            </label>
            <span className="pill">{profile?.resume_filename || 'No file uploaded yet'}</span>
          </div>

          <div className="field">
            <label className="field-label">Detected & Custom Skills ({(profile?.all_skills || []).length})</label>
            <div className="chip-grid" style={{ marginBottom: 8 }}>
              {(profile?.all_skills || []).map((sk) => (
                <span key={sk} className="pill mid">
                  {sk}
                  {customSkills.includes(sk) && (
                    <button
                      type="button"
                      style={{ border: 'none', background: 'transparent', cursor: 'pointer', padding: '0 2px' }}
                      onClick={() => setCustomSkills(customSkills.filter((x) => x !== sk))}
                    >
                      ×
                    </button>
                  )}
                </span>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                className="input"
                placeholder="Add custom skill (e.g. supabase, prisma)..."
                value={newSkill}
                onChange={(e) => setNewSkill(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && (e.preventDefault(), addCustomSkill())}
              />
              <button type="button" className="btn" onClick={addCustomSkill}><Plus size={14} /> Add</button>
            </div>
          </div>

          <div className="field">
            <label className="field-label">Parsed Resume Text (editable)</label>
            <textarea className="input" rows={9} value={resumeText} onChange={(e) => setResumeText(e.target.value)} />
          </div>
        </div>
      </div>

      <div className="card">
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 12 }}>
          <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
            <Github size={18} /> GitHub Portfolio Sync
          </h3>
          <div style={{ display: 'flex', gap: 8 }}>
            <input
              className="input"
              style={{ width: 220 }}
              placeholder="GitHub username"
              value={githubUser}
              onChange={(e) => setGithubUser(e.target.value)}
            />
            <button type="button" className="btn primary" disabled={!!busy} onClick={handleSyncGitHub}>
              {busy === 'github' ? 'Syncing...' : 'Sync Repos'}
            </button>
          </div>
        </div>
        {ghProjects.length === 0 ? (
          <div style={{ color: 'var(--muted)', fontSize: '0.86rem' }}>No GitHub repositories synced yet.</div>
        ) : (
          <div className="grid-3">
            {ghProjects.map((p) => (
              <div key={p.name} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12 }}>
                <a href={p.url} target="_blank" rel="noreferrer" style={{ color: 'var(--accent-2)', fontWeight: 700, textDecoration: 'none' }}>
                  {p.name}
                </a>
                <p style={{ fontSize: '0.8rem', color: 'var(--muted)', margin: '6px 0' }}>{p.description || 'No description'}</p>
                <div className="chip-grid">
                  {(p.skills || []).slice(0, 6).map((s) => <span key={s} className="pill">{s}</span>)}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
