import React, { useEffect, useState } from 'react'
import { Database, Download, FilePenLine, FileUp, Github, MailCheck, Plus, Save, Upload } from 'lucide-react'
import { apiFetch } from '../api'

export default function ProfileTab({ profile, onReloadProfile, onReloadJobs, onNotify, onOpenResumeEditor }) {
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
  const [authCountries, setAuthCountries] = useState('')
  const [reqSponsorship, setReqSponsorship] = useState(false)
  const [expYears, setExpYears] = useState('')
  const [noticePeriod, setNoticePeriod] = useState('')
  const [expectedSalary, setExpectedSalary] = useState('')
  const [willingRelocate, setWillingRelocate] = useState(true)
  const [declineEeo, setDeclineEeo] = useState(true)
  const [privacyConsent, setPrivacyConsent] = useState(true)
  const [busy, setBusy] = useState('')
  const [storageInfo, setStorageInfo] = useState(null)

  async function loadStorage() {
    try {
      const res = await apiFetch('/api/profile/storage')
      setStorageInfo(res)
    } catch {
      // ignore optional stats error
    }
  }

  useEffect(() => {
    loadStorage()
  }, [])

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
    const ad = profile.ats_defaults || {}
    setAuthCountries((ad.work_authorized_countries || []).join(', '))
    setReqSponsorship(ad.requires_sponsorship ?? false)
    setExpYears(String(ad.experience_years ?? ''))
    setNoticePeriod(ad.notice_period ?? '')
    setExpectedSalary(ad.expected_salary ?? '')
    setWillingRelocate(ad.willing_to_relocate ?? true)
    setDeclineEeo(ad.decline_eeo ?? true)
    setPrivacyConsent(ad.privacy_consent ?? true)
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
          ats_defaults: {
            work_authorized_countries: authCountries.split(',').map((s) => s.trim()).filter(Boolean),
            requires_sponsorship: reqSponsorship,
            experience_years: expYears,
            notice_period: noticePeriod,
            expected_salary: expectedSalary,
            willing_to_relocate: willingRelocate,
            decline_eeo: declineEeo,
            privacy_consent: privacyConsent,
          },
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
      await Promise.all([onReloadProfile(), onReloadJobs(), loadStorage()])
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

  async function handleCompactStorage() {
    setBusy('compact')
    try {
      const res = await apiFetch('/api/profile/compact-storage', { method: 'POST' })
      if (res?.storage) setStorageInfo(res.storage)
      onNotify('Compacted user storage & preserved bounced blocklist in minimal space.', 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSyncSentMail() {
    setBusy('sync-sent')
    try {
      const res = await apiFetch('/api/outreach/sync-sent-mail', { method: 'POST', body: { days: 180 } })
      onNotify(
        `Scanned ${res.scanned_sent} Sent emails (${res.mailbox}) -> synced ${res.new_sent_recipients} recipient(s), marked ${res.queue_marked_applied} queued job(s) Already Applied!`,
        'ok',
      )
      await Promise.all([onReloadJobs(), loadStorage()])
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleImportSyncFile(file) {
    if (!file) return
    setBusy('import-sync')
    try {
      const txt = await file.text()
      const bundle = JSON.parse(txt)
      const res = await apiFetch('/api/profile/import-sync', { method: 'POST', body: bundle })
      if (res?.storage) setStorageInfo(res.storage)
      onNotify(
        `Synced ${res.jobs_imported} imported + ${res.jobs_updated} updated jobs, ${res.queue_marked_applied} queued job(s) marked Applied, ${res.bounced_emails_added} bounced email(s) guarded!`,
        'ok',
      )
      await Promise.all([onReloadProfile(), onReloadJobs()])
    } catch (e) {
      onNotify(`Sync import failed: ${e.message}`, 'err')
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
              <input type="file" accept=".pdf,.docx,.tex,.txt,.md" style={{ display: 'none' }} onChange={(e) => handleUpload(e.target.files?.[0])} />
            </label>
            {onOpenResumeEditor && (
              <button type="button" className="btn" onClick={onOpenResumeEditor}>
                <FilePenLine size={14} /> Open Resume Editor
              </button>
            )}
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
          <h3 style={{ margin: 0 }}>ATS Form Auto-Fill Defaults</h3>
          <button type="button" className="btn primary" disabled={!!busy} onClick={() => handleSave(false)}>
            <Save size={14} /> Save ATS Defaults
          </button>
        </div>
        <p style={{ margin: '0 0 12px', fontSize: '0.82rem', color: 'var(--muted)' }}>
          Used by Playwright Web-Auto-Apply to answer required Greenhouse, Lever, and SmartRecruiters screening questions automatically.
        </p>
        <div className="grid-3">
          <div className="field">
            <label className="field-label">Authorized Work Countries</label>
            <input className="input" value={authCountries} onChange={(e) => setAuthCountries(e.target.value)} placeholder="e.g. United States, UK, India" />
          </div>
          <div className="field">
            <label className="field-label">Years of Experience</label>
            <input className="input" value={expYears} onChange={(e) => setExpYears(e.target.value)} placeholder="e.g. 2" />
          </div>
          <div className="field">
            <label className="field-label">Notice Period / Availability</label>
            <input className="input" value={noticePeriod} onChange={(e) => setNoticePeriod(e.target.value)} placeholder="e.g. Immediate or 2 weeks" />
          </div>
        </div>
        <div className="grid-2" style={{ alignItems: 'center' }}>
          <div className="field">
            <label className="field-label">Expected Salary (optional, leave blank to skip)</label>
            <input className="input" value={expectedSalary} onChange={(e) => setExpectedSalary(e.target.value)} placeholder="e.g. $85,000 or leave blank" />
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, paddingTop: 10, fontSize: '0.84rem' }}>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={reqSponsorship} onChange={(e) => setReqSponsorship(e.target.checked)} />
              Needs sponsorship outside authorized countries
            </label>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={willingRelocate} onChange={(e) => setWillingRelocate(e.target.checked)} />
              Willing to relocate / remote
            </label>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={declineEeo} onChange={(e) => setDeclineEeo(e.target.checked)} />
              Decline EEO disclosures
            </label>
            <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
              <input type="checkbox" checked={privacyConsent} onChange={(e) => setPrivacyConsent(e.target.checked)} />
              Accept privacy/terms consent
            </label>
          </div>
        </div>
      </div>

      <div className="card">
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 12 }}>
          <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
            <Github size={18} /> GitHub Portfolio Sync
          </h3>
          <div className="github-sync-row">
            <input
              className="input github-sync-input"
              placeholder="GitHub username or URL"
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

      <div className="card">
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 10 }}>
          <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
            <Database size={18} /> Per-User Storage, Sent Mail &amp; Local History Sync
          </h3>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button type="button" className="btn sm primary" disabled={!!busy} onClick={handleSyncSentMail}>
              <MailCheck size={14} /> {busy === 'sync-sent' ? 'Scanning Sent Mail...' : 'Sync From Sent Mail'}
            </button>
            <a className="btn sm" href="/api/profile/export-sync" style={{ textDecoration: 'none' }}>
              <Download size={14} /> Export Sync (.json)
            </a>
            <label className="btn sm" style={{ cursor: busy ? 'not-allowed' : 'pointer' }}>
              <Upload size={14} /> {busy === 'import-sync' ? 'Importing...' : 'Import Local Sync (.json)'}
              <input
                type="file"
                accept=".json"
                style={{ display: 'none' }}
                disabled={!!busy}
                onChange={(e) => {
                  const f = e.target.files?.[0]
                  e.target.value = ''
                  handleImportSyncFile(f)
                }}
              />
            </label>
            <button type="button" className="btn sm" disabled={!!busy} onClick={handleCompactStorage}>
              {busy === 'compact' ? 'Compacting...' : 'Compact Storage'}
            </button>
          </div>
        </div>
        <div style={{ fontSize: '0.82rem', color: 'var(--muted)', marginBottom: 10 }}>
          Cross-check your queued jobs against Gmail Sent Mail or import a local PingHR sync bundle so already-applied companies never receive duplicate applications. Each account stays isolated with compressed resume blobs and permanent compact bounce guards.
        </div>
        {storageInfo && (
          <div className="chip-grid">
            <span className="pill mid">
              Resume DB: {storageInfo.resume_stored_kb} KB (orig {storageInfo.resume_original_kb} KB)
            </span>
            <span className="pill">Your Jobs: {storageInfo.user_jobs_count}</span>
            <span className="pill high">
              Sent Guarded: {storageInfo.sent_recipients_kept ?? 0} contacts/roles
            </span>
            <span className="pill bounce">
              Bounced Kept: {storageInfo.bounced_jobs_kept} jobs · {storageInfo.bounced_emails_blocked} blocked emails
            </span>
            <span className="pill">Compact Skipped: {storageInfo.dismissed_compact_count}</span>
            <span className="pill">Shared Catalog: {storageInfo.shared_catalog_count}</span>
            {storageInfo.db_file_kb !== null && (
              <span className="pill high">DB File: {storageInfo.db_file_kb} KB</span>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
