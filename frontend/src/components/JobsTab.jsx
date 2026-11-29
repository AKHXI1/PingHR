import React, { useEffect, useMemo, useState } from 'react'
import {
  CheckSquare, Copy, Download, ExternalLink, Mail, RefreshCw, Search, Send,
  ShieldCheck, Sparkles, Wand2,
} from 'lucide-react'
import { apiFetch } from '../api'

export default function JobsTab({
  jobs,
  regions,
  roles,
  isPremium = false,
  onRequestPremium,
  onReload,
  onNotify,
  initialJobId = null,
  initialStatusFilter = null,
  onConsumeIntent,
}) {
  const [statusFilter, setStatusFilter] = useState(initialStatusFilter || 'new')
  const [search, setSearch] = useState('')
  const [minScore, setMinScore] = useState(0)
  const [selectedRole, setSelectedRole] = useState('')
  const [selectedRegions, setSelectedRegions] = useState([])
  const [regionOpen, setRegionOpen] = useState(false)
  const [selectedIds, setSelectedIds] = useState([])
  const [activeId, setActiveId] = useState(initialJobId || null)
  const [detail, setDetail] = useState(null)
  const [applyKit, setApplyKit] = useState(null)
  const [subject, setSubject] = useState('')
  const [letter, setLetter] = useState('')
  const [emailOverride, setEmailOverride] = useState('')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState('')

  useEffect(() => {
    if (!initialJobId && !initialStatusFilter) return
    if (initialStatusFilter) setStatusFilter(initialStatusFilter)
    if (initialJobId) {
      const target = jobs.find((j) => j.id === initialJobId)
      if (target && !initialStatusFilter) {
        setStatusFilter(target.status || 'all')
      }
      setActiveId(initialJobId)
    }
    onConsumeIntent?.()
  }, [initialJobId, initialStatusFilter])

  const captchaCount = useMemo(
    () => jobs.filter((j) => j.status === 'new' && /captcha/i.test(j.notes || '')).length,
    [jobs],
  )

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return jobs.filter((j) => {
      if (statusFilter === 'captcha') {
        if (j.status !== 'new' || !/captcha/i.test(j.notes || '')) return false
      } else if (statusFilter !== 'all' && j.status !== statusFilter) {
        return false
      }
      if (Number(j.score || 0) < Number(minScore || 0)) return false
      if (q) {
        const hay = `${j.title} ${j.company} ${j.location} ${(j.matched || []).join(' ')} ${j.source}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [jobs, statusFilter, search, minScore])

  useEffect(() => {
    if (!filtered.length) {
      setActiveId(null)
      setDetail(null)
      return
    }
    if (!activeId || !filtered.some((j) => j.id === activeId)) {
      setActiveId(filtered[0].id)
    }
  }, [filtered, activeId])

  useEffect(() => {
    if (!activeId) return
    let cancelled = false
    apiFetch(`/api/jobs/${activeId}`)
      .then((d) => {
        if (cancelled) return
        setDetail(d)
        setSubject(d.email_subject || '')
        setLetter(d.cover_letter || '')
        setEmailOverride(d.email || '')
        setNotes(d.notes || '')
      })
      .catch((e) => onNotify(e.message, 'err'))
    apiFetch(`/api/jobs/${activeId}/apply-kit`)
      .then((res) => { if (!cancelled) setApplyKit(res?.kit || null) })
      .catch(() => { if (!cancelled) setApplyKit(null) })
    return () => { cancelled = true }
  }, [activeId])

  function toggleRegion(id) {
    setSelectedRegions((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  }

  function toggleSelect(id) {
    setSelectedIds((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  }

  async function runFetch(useCacheOnly = false, demo = false) {
    setBusy(demo ? 'demo' : useCacheOnly ? 'cache' : 'fetch')
    try {
      const res = await apiFetch('/api/jobs/fetch', {
        method: 'POST',
        body: { regions: selectedRegions, role: selectedRole, use_cache_only: useCacheOnly, demo },
      })
      const diag = res.diagnostics || {}
      if (res.added > 0) {
        onNotify(`Matched ${res.added} new job(s) for your profile.`, 'ok')
      } else if ((diag.catalog_checked || 0) > 0) {
        const locHint = (diag.active_location_filter || []).length
          ? ` (Location filter [${diag.active_location_filter.join(', ')}] skipped ${diag.skipped_location_or_exclude || 0}; Min Score ${diag.min_score} skipped ${diag.skipped_min_score || 0})`
          : ` (${diag.skipped_location_or_exclude || 0} excluded, ${diag.skipped_min_score || 0} below Min Score ${diag.min_score})`
        onNotify(`Checked ${diag.catalog_checked} jobs, 0 new matches${locHint}.`, 'warn')
      } else {
        onNotify('0 live jobs returned for this filter. Try clearing Regions/Role or click "Partner Leads".', 'warn')
      }
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSeedPartners() {
    setBusy('partners')
    try {
      const res = await apiFetch('/api/jobs/seed-partners', { method: 'POST', body: { regions: selectedRegions } })
      onNotify(`Added ${res.added} verified partner lead(s) (${res.skipped} skipped).`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSaveDraft() {
    if (!detail) return
    setBusy('save')
    try {
      await apiFetch(`/api/jobs/${detail.id}/letter`, {
        method: 'POST',
        body: { subject, letter, email_override: emailOverride },
      })
      onNotify('Saved draft & recipient email.', 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleRedraft(ids) {
    setBusy('redraft')
    try {
      await apiFetch('/api/jobs/redraft', { method: 'POST', body: { ids } })
      onNotify(`Re-drafted ${ids.length} cover letter(s).`, 'ok')
      if (detail && ids.includes(detail.id)) {
        const d = await apiFetch(`/api/jobs/${detail.id}`)
        setDetail(d)
        setSubject(d.email_subject || '')
        setLetter(d.cover_letter || '')
      }
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSend(ids, refreshContent = false) {
    if (!ids.length) return
    if (ids.length === 1 && detail && ids[0] === detail.id) {
      await apiFetch(`/api/jobs/${detail.id}/letter`, {
        method: 'POST',
        body: { subject, letter, email_override: emailOverride },
      })
    }
    setBusy('send')
    try {
      const res = await apiFetch('/api/outreach/apply-batch', {
        method: 'POST',
        body: { ids, refresh_content: refreshContent },
      })
      const msg = `Sent ${res.sent.length}, skipped ${res.skipped.length}, errors ${res.errors.length}.`
      onNotify(res.errors.length ? `${msg} (${res.errors[0].error})` : msg, res.errors.length ? 'warn' : 'ok')
      setSelectedIds([])
      await onReload()
      if (detail && ids.includes(detail.id)) {
        const d = await apiFetch(`/api/jobs/${detail.id}`)
        setDetail(d)
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleFindEmail() {
    if (!detail) return
    setBusy('find-email')
    try {
      const res = await apiFetch(`/api/jobs/${detail.id}/find-email`, { method: 'POST' })
      if (res.ok) {
        setEmailOverride(res.email)
        onNotify(`Found deliverable HR email: ${res.email}`, 'ok')
        await onReload()
      } else {
        onNotify(res.message || 'No HR email found.', 'warn')
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleVerifyMx() {
    if (!emailOverride.trim()) return onNotify('Enter an email address first.', 'warn')
    setBusy('mx')
    try {
      const res = await apiFetch('/api/jobs/verify-mx', { method: 'POST', body: { email: emailOverride } })
      onNotify(res.reason, res.valid ? 'ok' : 'err')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleRecoverBounced() {
    setBusy('recover')
    try {
      const res = await apiFetch('/api/jobs/recover-bounced', { method: 'POST' })
      onNotify(
        `Analyzed ${res.checked} bounced job(s): ${res.fixed_typo} typo(s) fixed, ${res.found_alt_email} alt email(s) found, ${res.converted_web_apply} moved to Web-Apply.`,
        'ok',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleAutoFill() {
    if (!detail) return
    setBusy('autofill')
    try {
      const res = await apiFetch(`/api/jobs/${detail.id}/auto-fill`, { method: 'POST' })
      onNotify(res.message || 'Auto-fill finished.', res.ok ? 'ok' : 'warn')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function copyField(label, value) {
    if (!value) return onNotify(`No ${label} set in Profile.`, 'warn')
    try {
      await navigator.clipboard.writeText(value)
      onNotify(`Copied ${label} to clipboard.`, 'ok')
    } catch {
      onNotify(`Could not copy ${label}.`, 'err')
    }
  }

  async function handleMark(id, status) {
    try {
      await apiFetch(`/api/jobs/${id}/mark`, { method: 'POST', body: { status } })
      if (detail && detail.id === id) {
        setDetail((prev) => (prev ? { ...prev, status } : prev))
      }
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  async function handleBulkSkip() {
    if (!selectedIds.length) return
    await apiFetch('/api/jobs/mark-bulk', { method: 'POST', body: { ids: selectedIds, status: 'skip' } })
    onNotify(`Marked ${selectedIds.length} job(s) as skipped.`, 'ok')
    setSelectedIds([])
    await onReload()
  }

  async function handleSaveNote() {
    if (!detail) return
    await apiFetch(`/api/jobs/${detail.id}/note`, { method: 'POST', body: { notes } })
    onNotify('Saved notes.', 'ok')
    await onReload()
  }

  async function handleWorkweekChange(val) {
    if (!detail) return
    try {
      await apiFetch(`/api/jobs/${detail.id}/workweek`, {
        method: 'POST',
        body: { workweek_override: val },
      })
      const d = await apiFetch(`/api/jobs/${detail.id}`)
      setDetail(d)
      onNotify(`Workweek schedule updated (${val === 'weekend_ok' ? 'Sat / Weekend Working' : val === 'five_day' ? 'Strict 5-Day' : 'Auto'}).`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  return (
    <div>
      <div className="toolbar">
        <div style={{ position: 'relative', flex: '1 1 220px' }}>
          <Search size={14} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--muted)' }} />
          <input
            className="input"
            style={{ paddingLeft: 30 }}
            placeholder="Filter title, company, skill, location..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <select className="input" style={{ width: 170 }} value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
          <option value="new">New Queue</option>
          <option value="captcha">CAPTCHA / Auto-Fill ({captchaCount})</option>
          <option value="applied">Applied</option>
          <option value="interview">Interview</option>
          <option value="offer">Offer</option>
          <option value="bounced">Bounced</option>
          <option value="skip">Skipped</option>
          <option value="all">All Statuses</option>
        </select>
        {captchaCount > 0 && (
          <button
            type="button"
            className={`btn ${statusFilter === 'captcha' ? 'amber' : ''}`}
            onClick={() => setStatusFilter((cur) => (cur === 'captcha' ? 'new' : 'captcha'))}
            title="Show only jobs where Autopilot pre-filled fields but stopped for CAPTCHA"
          >
            CAPTCHA Ready ({captchaCount})
          </button>
        )}

        <select className="input" style={{ width: 150 }} value={selectedRole} onChange={(e) => setSelectedRole(e.target.value)}>
          <option value="">All Roles</option>
          {roles.map((r) => <option key={r} value={r}>{r.toUpperCase()}</option>)}
        </select>

        <div className="pop-wrap">
          <button type="button" className="btn" onClick={() => setRegionOpen((v) => !v)}>
            Regions ({selectedRegions.length || 'All'})
          </button>
          {regionOpen && (
            <div className="popover">
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                <strong style={{ fontSize: '0.84rem' }}>Target Regions</strong>
                <button type="button" className="btn sm" onClick={() => setSelectedRegions([])}>Clear</button>
              </div>
              <div className="chip-grid">
                {regions.map((r) => (
                  <button
                    key={r.id}
                    type="button"
                    className={`chip-btn ${selectedRegions.includes(r.id) ? 'active' : ''}`}
                    onClick={() => toggleRegion(r.id)}
                  >
                    {r.label}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>

        <input
          className="input"
          type="number"
          min={0}
          max={100}
          style={{ width: 92 }}
          title="Minimum match score"
          value={minScore}
          onChange={(e) => setMinScore(e.target.value)}
        />

        <button type="button" className="btn primary" disabled={!!busy} onClick={() => runFetch(false, false)}>
          <RefreshCw size={14} /> {busy === 'fetch' ? 'Fetching...' : 'Find Live Jobs'}
        </button>
        <button type="button" className="btn" disabled={!!busy} onClick={() => runFetch(true, false)} title="Match cached shared jobs instantly">
          <Sparkles size={14} /> {busy === 'cache' ? 'Matching...' : 'Quick Match'}
        </button>
        <button type="button" className="btn" disabled={!!busy} onClick={handleSeedPartners}>
          Partner Leads
        </button>
        <button type="button" className="btn" disabled={!!busy} onClick={handleRecoverBounced} title="Analyze bounced jobs, fix typos/emails, or move to Web-Apply">
          <RefreshCw size={14} /> {busy === 'recover' ? 'Recovering...' : 'Recover Bounced'}
        </button>
        <a className="btn" href="/api/jobs/export.csv">
          <Download size={14} /> CSV
        </a>
      </div>

      {selectedIds.length > 0 && (
        <div className="banner warn">
          <span><strong>{selectedIds.length}</strong> job(s) selected</span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button
              type="button"
              className="btn sm green"
              disabled={!!busy}
              onClick={() => {
                if (!isPremium && selectedIds.length > 1) {
                  onNotify('Bulk send is a Premium feature (Free allows 1 email at a time).', 'warn')
                  onRequestPremium?.()
                  return
                }
                handleSend(selectedIds, false)
              }}
            >
              <Send size={13} /> Send Selected {(!isPremium && selectedIds.length > 1) ? '(PRO)' : ''}
            </button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleRedraft(selectedIds)}>
              <Wand2 size={13} /> Redraft
            </button>
            <button type="button" className="btn sm red" onClick={handleBulkSkip}>Skip</button>
          </div>
        </div>
      )}

      <div className="split-layout">
        <div className="split-left">
          <div className="list-head">
            <span>{filtered.length} matching job(s)</span>
            <button
              type="button"
              className="btn sm"
              onClick={() => setSelectedIds(selectedIds.length === filtered.length ? [] : filtered.map((j) => j.id))}
            >
              <CheckSquare size={13} /> {selectedIds.length === filtered.length && filtered.length > 0 ? 'Unselect All' : 'Select All'}
            </button>
          </div>
          <div className="job-list">
            {filtered.length === 0 ? (
              <div style={{ padding: 28, textAlign: 'center', color: 'var(--muted)' }}>
                <p>No jobs in this filter yet.</p>
                <div style={{ display: 'flex', gap: 8, justifyContent: 'center' }}>
                  <button type="button" className="btn primary" onClick={() => runFetch(false, false)}>Find Live Jobs</button>
                  <button type="button" className="btn" onClick={() => runFetch(false, true)}>Load Demo Jobs</button>
                </div>
              </div>
            ) : (
              filtered.map((j) => (
                <div
                  key={j.id}
                  className={`job-card ${activeId === j.id ? 'active' : ''}`}
                  onClick={() => setActiveId(j.id)}
                >
                  <input
                    type="checkbox"
                    checked={selectedIds.includes(j.id)}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => toggleSelect(j.id)}
                    style={{ marginTop: 4 }}
                  />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6, alignItems: 'center' }}>
                      <strong style={{ fontSize: '0.92rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{j.title}</strong>
                      <span className={`pill ${j.score >= 60 ? 'high' : 'mid'}`}>{j.score}%</span>
                    </div>
                    <div style={{ fontSize: '0.82rem', color: 'var(--muted)', marginTop: 2 }}>
                      {j.company || 'Company'} · {j.location || 'Remote'}
                    </div>
                    <div className="chip-grid" style={{ marginTop: 6 }}>
                      <span className="pill">{j.source}</span>
                      <span className={`pill ${j.tz_window === 'morning' ? 'high' : (j.tz_window === 'business' || j.tz_window === 'saturday_open') ? 'mid' : ''}`}>{j.tz_badge}</span>
                      {j.workweek_type === 'weekend_ok' && <span className="pill mid">Sat / 6-Day OK</span>}
                      {j.email ? <span className="pill high"><Mail size={11} /> Email</span> : <span className="pill warn">Web Apply</span>}
                      {/captcha/i.test(j.notes || '') && j.status === 'new' && (
                        <span className="pill mid">CAPTCHA · Auto-Fill Ready</span>
                      )}
                      {j.replied_at && <span className="pill high">Replied</span>}
                    </div>
                  </div>
                </div>
              ))
            )}
          </div>
        </div>

        <div className="split-right">
          {!detail ? (
            <div style={{ padding: 36, textAlign: 'center', color: 'var(--muted)' }}>
              Select a job on the left to review its match score, HR email, and tailored cover letter.
            </div>
          ) : (
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, marginBottom: 12 }}>
                <div>
                  <h3 style={{ margin: '0 0 4px', fontSize: '1.15rem' }}>{detail.title}</h3>
                  <div style={{ color: 'var(--muted)', fontSize: '0.88rem' }}>
                    {detail.company} · {detail.location} · <strong>{detail.tz_local_time}</strong> ({detail.tz_badge})
                  </div>
                </div>
                <select
                  className="input"
                  style={{ width: 140 }}
                  value={detail.status}
                  onChange={(e) => handleMark(detail.id, e.target.value)}
                >
                  <option value="new">New</option>
                  <option value="applied">Applied</option>
                  <option value="interview">Interview</option>
                  <option value="offer">Offer</option>
                  <option value="rejected">Rejected</option>
                  <option value="bounced">Bounced</option>
                  <option value="skip">Skipped</option>
                </select>
              </div>

              <div className="chip-grid" style={{ marginBottom: 12, alignItems: 'center' }}>
                <span className="pill high">Match {detail.score}%</span>
                <span className={`pill ${detail.workweek_type === 'weekend_ok' ? 'mid' : ''}`}>
                  {detail.workweek_type === 'weekend_ok' ? '6-Day / Sat Open' : 'Strict 5-Day'}
                </span>
                {detail.exp_label && <span className="pill">{detail.exp_label}</span>}
                {(detail.matched || []).map((sk) => <span key={sk} className="pill mid">{sk}</span>)}
                <select
                  className="input"
                  style={{ width: 190, marginLeft: 'auto', padding: '5px 8px', fontSize: '0.8rem' }}
                  title="Override company workweek for Autopilot"
                  value={detail.workweek_override || 'auto'}
                  onChange={(e) => handleWorkweekChange(e.target.value)}
                >
                  <option value="auto">Workweek: Auto ({detail.workweek_type === 'weekend_ok' ? '6-Day/Sat' : '5-Day'})</option>
                  <option value="weekend_ok">Works Saturdays / Weekends</option>
                  <option value="five_day">Strict 5-Day (Pause Wknd)</option>
                </select>
              </div>

              {detail.fit_reason && (
                <div className="banner" style={{ marginBottom: 12, fontSize: '0.82rem' }}>
                  <span><strong>Fit Summary:</strong> {detail.fit_reason}</span>
                </div>
              )}

              <div className="grid-2" style={{ marginBottom: 12 }}>
                <div>
                  <label className="field-label">Recipient HR Email</label>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <input
                      className="input"
                      placeholder="hr@company.com"
                      value={emailOverride}
                      onChange={(e) => setEmailOverride(e.target.value)}
                    />
                    <button type="button" className="btn sm" disabled={!!busy} onClick={handleFindEmail} title="Scan company site for HR email">
                      Find
                    </button>
                    <button type="button" className="btn sm" disabled={!!busy} onClick={handleVerifyMx} title="Verify DNS MX deliverability">
                      <ShieldCheck size={14} /> MX
                    </button>
                  </div>
                </div>
                <div>
                  <label className="field-label">External Application Page</label>
                  <div style={{ display: 'flex', gap: 6 }}>
                    {detail.url ? (
                      <>
                        <a className="btn" style={{ flex: 1 }} href={detail.url} target="_blank" rel="noreferrer">
                          <ExternalLink size={14} /> Open Job Posting
                        </a>
                        <button
                          type="button"
                          className="btn amber"
                          disabled={!!busy}
                          onClick={handleAutoFill}
                          title="Open in local Chrome & auto-fill form fields (Playwright)"
                        >
                          <Wand2 size={14} /> {busy === 'autofill' ? 'Filling...' : 'Auto-Fill'}
                        </button>
                      </>
                    ) : <span className="pill">No external URL</span>}
                  </div>
                </div>
              </div>

              {detail.url && applyKit && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 12, alignItems: 'center' }}>
                  <span style={{ fontSize: '0.76rem', color: 'var(--muted)', fontWeight: 600 }}>1-Click Copy Kit:</span>
                  <button type="button" className="btn sm" onClick={() => copyField('Full Name', applyKit.full_name)}>
                    <Copy size={12} /> Name
                  </button>
                  <button type="button" className="btn sm" onClick={() => copyField('Email', applyKit.email)}>
                    <Copy size={12} /> Email
                  </button>
                  <button type="button" className="btn sm" onClick={() => copyField('Phone', applyKit.phone)}>
                    <Copy size={12} /> Phone
                  </button>
                  {applyKit.linkedin && (
                    <button type="button" className="btn sm" onClick={() => copyField('LinkedIn', applyKit.linkedin)}>
                      <Copy size={12} /> LinkedIn
                    </button>
                  )}
                  {applyKit.github && (
                    <button type="button" className="btn sm" onClick={() => copyField('GitHub', applyKit.github)}>
                      <Copy size={12} /> GitHub
                    </button>
                  )}
                  <button type="button" className="btn sm" onClick={() => copyField('Cover Letter', letter || applyKit.cover_letter)}>
                    <Copy size={12} /> Cover Letter
                  </button>
                </div>
              )}

              <div className="field">
                <label className="field-label">Email Subject</label>
                <input className="input" value={subject} onChange={(e) => setSubject(e.target.value)} />
              </div>

              <div className="field">
                <label className="field-label">Tailored Cover Letter</label>
                <textarea className="input" rows={11} value={letter} onChange={(e) => setLetter(e.target.value)} />
              </div>

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 14 }}>
                <button type="button" className="btn green" disabled={!!busy || !emailOverride.trim()} onClick={() => handleSend([detail.id], false)}>
                  <Send size={14} /> {busy === 'send' ? 'Sending...' : 'Send Email + Resume'}
                </button>
                <button type="button" className="btn primary" disabled={!!busy} onClick={handleSaveDraft}>Save Draft</button>
                <button type="button" className="btn" disabled={!!busy} onClick={() => handleRedraft([detail.id])}>
                  <Wand2 size={14} /> Redraft
                </button>
              </div>

              <div className="field">
                <label className="field-label">Personal Notes</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input className="input" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Interview notes, follow-up dates..." />
                  <button type="button" className="btn" onClick={handleSaveNote}>Save Note</button>
                </div>
              </div>

              <details style={{ marginTop: 10 }}>
                <summary style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: '0.85rem', fontWeight: 600 }}>
                  Full Job Description
                </summary>
                <pre style={{ whiteSpace: 'pre-wrap', fontSize: '0.82rem', color: 'var(--muted)', background: 'var(--input-bg)', padding: 12, borderRadius: 8, marginTop: 8 }}>
                  {detail.description}
                </pre>
              </details>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
