import React, { useMemo, useState } from 'react'
import { ArrowRight, ExternalLink, Inbox, Mail, RefreshCw, RotateCcw, Search, ShieldAlert } from 'lucide-react'
import { apiFetch } from '../api'

const COLUMNS = [
  { key: 'pending_auto', title: 'Pending Auto-Apply', shortTitle: 'Pending', dropStatus: 'new', accent: '#6366f1' },
  { key: 'manual_fallback', title: 'Manual Portal', shortTitle: 'Manual', dropStatus: 'new', accent: '#f59e0b' },
  { key: 'applied', title: 'Applied (Waiting)', shortTitle: 'Applied', dropStatus: 'applied', accent: '#3b82f6' },
  { key: 'replies', title: 'HR Replies', shortTitle: 'Replies', dropStatus: 'applied', accent: '#06b6d4' },
  { key: 'interview', title: 'Interviews', shortTitle: 'Interview', dropStatus: 'interview', accent: '#8b5cf6' },
  { key: 'offer', title: 'Offers', shortTitle: 'Offers', dropStatus: 'offer', accent: '#10b981' },
  { key: 'rejected', title: 'Rejected', shortTitle: 'Rejected', dropStatus: 'rejected', accent: '#f43f5e' },
  { key: 'bounced', title: 'Bounced / Failed', shortTitle: 'Bounced', dropStatus: 'bounced', accent: '#ef4444' },
  { key: 'skipped', title: 'Skipped', shortTitle: 'Skipped', dropStatus: 'skip', accent: '#64748b' },
]

function getChannelTag(j) {
  if (j.apply_channel === 'auto_email') return { label: 'Auto Email', cls: 'high' }
  if (j.apply_channel === 'auto_web') return { label: 'Auto Web-Form', cls: 'mid' }
  if (j.apply_channel === 'manual') return { label: 'Manual Applied', cls: 'warn' }
  if (j.moved_from_failure) return { label: 'Email Failed → Manual', cls: 'bounce' }
  if (j.action_bucket === 'email_ready') return { label: 'Email Ready', cls: 'high' }
  if (j.action_bucket === 'needs_probe') return { label: 'Auto Discovering HR', cls: '' }
  if (j.action_bucket === 'auto_fill_ready') return { label: 'Manual Portal', cls: 'warn' }
  if (j.status === 'bounced') return { label: 'Bounced / Failed', cls: 'bounce' }
  return null
}

function getColumnKey(j) {
  if (j.status === 'interview') return 'interview'
  if (j.status === 'offer') return 'offer'
  if (j.status === 'rejected') return 'rejected'
  if (j.status === 'bounced') return 'bounced'
  if (j.status === 'skip') return 'skipped'
  if (j.status === 'applied') {
    if (j.replied_at && (j.reply_kind || 'human') === 'human') return 'replies'
    return 'applied'
  }
  if (j.status === 'new') {
    if (j.action_bucket === 'auto_fill_ready') return 'manual_fallback'
    if (['email_ready', 'waiting_hr_hours', 'needs_probe'].includes(j.action_bucket)) return 'pending_auto'
    return 'skipped'
  }
  return 'skipped'
}

function activityTimeMs(j) {
  const candidates = [j.replied_at, j.applied_at, j.follow_up_at]
  for (const val of candidates) {
    if (val) {
      const ts = Date.parse(val)
      if (!Number.isNaN(ts)) return ts
    }
  }
  return 0
}

export default function PipelineTab({ jobs, stats = {}, onReload, onNotify, onOpenJob }) {
  const [checking, setChecking] = useState(false)
  const [analyzing, setAnalyzing] = useState(false)
  const [recovering, setRecovering] = useState(false)
  const [scope, setScope] = useState('all') // 'all' | 'auto' | 'manual' | 'replied' | 'failures'
  const [focusStage, setFocusStage] = useState('') // '' | column key
  const [searchText, setSearchText] = useState('')
  const [sortBy, setSortBy] = useState('activity') // 'activity' | 'score' | 'company'
  const [skipReasonFilter, setSkipReasonFilter] = useState('all')
  const [colLimits, setColLimits] = useState({})
  const [mobileCol, setMobileCol] = useState('applied')
  const [mobileSummaryOpen, setMobileSummaryOpen] = useState(false)
  const [dragJobId, setDragJobId] = useState(null)
  const [dragOverCol, setDragOverCol] = useState('')

  async function handleCheckReplies() {
    setChecking(true)
    try {
      const res = await apiFetch('/api/outreach/check-replies', { method: 'POST' })
      const rec = res.recovered || {}
      const extra = rec.converted_web_apply || rec.found_alt_email || rec.fixed_typo
        ? ` -> ${rec.converted_web_apply || 0} moved to Manual Portal, ${(rec.found_alt_email || 0) + (rec.fixed_typo || 0)} alt email(s)`
        : ''
      const noteInfo = res.analyzed ? ` · updated notes on ${res.analyzed} job(s)` : ''
      onNotify(`Checked ${res.checked} inbox msgs -> ${res.new_replies} real replies, ${res.bounces} bounce/failure(s)${extra}${noteInfo}.`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setChecking(false)
    }
  }

  async function handleAnalyzeAll() {
    setAnalyzing(true)
    try {
      const res = await apiFetch('/api/outreach/analyze-jobs', { method: 'POST' })
      const imapMsg = res.imap_error ? ` (IMAP note: ${res.imap_error})` : ` · checked ${res.checked || 0} mail(s)`
      onNotify(`Analyzed pipeline & updated Next-Action notes on ${res.updated_notes ?? 0} job(s)${imapMsg}.`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setAnalyzing(false)
    }
  }

  async function handleRecoverBounced() {
    setRecovering(true)
    try {
      const res = await apiFetch('/api/jobs/recover-bounced', { method: 'POST' })
      onNotify(
        `Checked ${res.checked || 0} bounced job(s): ${res.fixed_typo || 0} typo(s) fixed, ${res.found_alt_email || 0} alt email(s), ${res.converted_web_apply || 0} moved to Manual Portal.`,
        'ok',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setRecovering(false)
    }
  }

  async function moveJob(id, status, label = '') {
    try {
      await apiFetch(`/api/jobs/${id}/mark`, { method: 'POST', body: { status } })
      if (label) onNotify(`Moved job to ${label}.`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  const scopedJobs = useMemo(() => {
    const q = searchText.trim().toLowerCase()
    return jobs.filter((j) => {
      if (scope === 'auto') {
        if (j.apply_channel === 'manual') return false
        if (j.status === 'new' && j.action_bucket === 'auto_fill_ready' && !j.moved_from_failure) return false
      } else if (scope === 'manual') {
        if (!(j.apply_channel === 'manual' || (j.status === 'new' && j.action_bucket === 'auto_fill_ready'))) return false
      } else if (scope === 'replied') {
        if (!(j.replied_at || j.status === 'interview' || j.status === 'offer')) return false
      } else if (scope === 'failures') {
        if (!(j.status === 'bounced' || j.status === 'rejected' || j.reply_kind === 'bounce' || Boolean(j.moved_from_failure))) return false
      }

      if (q) {
        const hay = `${j.title || ''} ${j.company || ''} ${j.email || ''} ${j.reply_from || ''} ${j.reply_subject || ''} ${j.notes || ''}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [jobs, scope, searchText])

  const columnBuckets = useMemo(() => {
    return COLUMNS.map((col) => {
      let items = scopedJobs.filter((j) => getColumnKey(j) === col.key)
      if (col.key === 'skipped' && skipReasonFilter !== 'all') {
        items = items.filter((j) => (j.skip_reason_key || 'manual_skip') === skipReasonFilter)
      }
      items = [...items].sort((a, b) => {
        if (sortBy === 'score') {
          return (b.score || 0) - (a.score || 0)
        }
        if (sortBy === 'company') {
          const cCmp = (a.company || '').localeCompare(b.company || '')
          return cCmp !== 0 ? cCmp : (b.score || 0) - (a.score || 0)
        }
        // 'activity': prioritize failure redirects & recent replies/applies, then score
        const ta = activityTimeMs(a)
        const tb = activityTimeMs(b)
        if (ta !== tb) return tb - ta
        const fa = a.moved_from_failure ? 2 : (a.replied_at ? 1 : 0)
        const fb = b.moved_from_failure ? 2 : (b.replied_at ? 1 : 0)
        if (fa !== fb) return fb - fa
        return (b.score || 0) - (a.score || 0)
      })
      return { ...col, items }
    })
  }, [scopedJobs, sortBy, skipReasonFilter])

  const visibleColumns = useMemo(() => {
    if (!focusStage) return columnBuckets
    return columnBuckets.filter((c) => c.key === focusStage)
  }, [columnBuckets, focusStage])

  function selectScope(nextScope, defaultCol) {
    setScope(nextScope)
    setFocusStage('')
    setMobileCol(defaultCol)
  }

  function handleStagePillClick(colKey) {
    setMobileCol(colKey)
    setFocusStage((prev) => (prev === colKey ? '' : colKey))
  }

  function handleDropOnColumn(e, col) {
    e.preventDefault()
    setDragOverCol('')
    const rawId = e.dataTransfer?.getData('text/plain') || dragJobId
    setDragJobId(null)
    const idNum = Number(rawId)
    if (!idNum) return
    const targetJob = jobs.find((x) => x.id === idNum)
    if (!targetJob) return
    const currentCol = getColumnKey(targetJob)
    if (currentCol === col.key) return
    moveJob(idNum, col.dropStatus, col.title)
  }

  const nar = stats.not_applied_reasons || {}
  const autoCount = jobs.filter(
    (j) => j.apply_channel !== 'manual' && !(j.status === 'new' && j.action_bucket === 'auto_fill_ready' && !j.moved_from_failure),
  ).length
  const activeReplyStageCount = jobs.filter((j) => j.replied_at || j.status === 'interview' || j.status === 'offer').length
  const failRejectCount = jobs.filter(
    (j) => j.status === 'bounced' || j.status === 'rejected' || j.reply_kind === 'bounce' || j.moved_from_failure,
  ).length

  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <div className="toolbar" style={{ justifyContent: 'space-between', marginBottom: 0 }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: '0.94rem' }}>
            Application &amp; Outreach Kanban ({jobs.length} total jobs)
          </div>
          <div className="kanban-desc" style={{ fontSize: '0.8rem', color: 'var(--muted)' }}>
            Separate stages for HR Replies, Interviews, Offers, Rejected, Bounced, and Skipped — drag cards between columns or use 1-click actions.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="btn" disabled={checking || analyzing || recovering} onClick={handleAnalyzeAll}>
            <RefreshCw size={14} /> {analyzing ? 'Analyzing...' : 'Check Mails & Analyze'}
          </button>
          <button type="button" className="btn primary" disabled={checking || analyzing || recovering} onClick={handleCheckReplies}>
            {checking ? <RefreshCw size={14} /> : <Inbox size={14} />} {checking ? 'Checking Inbox...' : 'Check Inbox Replies'}
          </button>
          <button
            type="button"
            className="btn sm mobile-only-inline"
            onClick={() => setMobileSummaryOpen((v) => !v)}
          >
            {mobileSummaryOpen ? 'Hide Stats ▴' : 'Summary Counters ▾'}
          </button>
        </div>
      </div>

      {/* Pipeline Summary Strip */}
      <div className={`card mobile-collapsible ${mobileSummaryOpen ? 'open' : ''}`} style={{ padding: '10px 14px', display: 'grid', gap: 8 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: '0.8rem' }}>
          <strong style={{ color: 'var(--green)' }}>Outreach &amp; Outcomes ({stats.applied_total ?? 0}):</strong>
          <span className="pill high">Applied: {stats.applied_total ?? 0}</span>
          <span className="pill mid">HR Replies: {stats.replies_waiting ?? 0}</span>
          <span className="pill mid">Interviews: {stats.interview ?? 0}</span>
          <span className="pill high">Offers: {stats.offer ?? 0}</span>
          <span className="pill bounce">Rejected: {stats.rejected ?? 0}</span>
          <span className="pill bounce">Bounced: {stats.bounced ?? 0}</span>
          <span className="pill">Auto-Acks: {stats.auto_acks ?? 0}</span>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: '0.8rem' }}>
          <strong style={{ color: 'var(--amber)' }}>Queue &amp; Skipped ({(stats.new ?? 0) + (stats.skipped ?? 0)}):</strong>
          <span className="pill mid">Pending Auto: {nar.pending_auto ?? 0}</span>
          <span className="pill warn">Manual Portal: {nar.pending_manual ?? 0}</span>
          <span className="pill">Outside Regions: {nar.outside_regions ?? 0}</span>
          <span className="pill">Exp &gt; Cap: {nar.experience_too_high ?? 0}</span>
          <span className="pill">Score &lt; Min: {nar.low_score ?? 0}</span>
          <span className="pill">No Email/Form: {nar.dead_no_link_or_email ?? 0}</span>
          {(nar.closed_posting ?? 0) > 0 && <span className="pill">Closed: {nar.closed_posting}</span>}
          {(nar.duplicate_cooldown ?? 0) > 0 && <span className="pill">Duplicate: {nar.duplicate_cooldown}</span>}
        </div>
      </div>

      {/* Scope, Search & Sort Controls */}
      <div className="toolbar" style={{ justifyContent: 'space-between', gap: 10, marginBottom: 0 }}>
        <div className="chip-grid">
          <button type="button" className={`chip-btn ${scope === 'all' ? 'active' : ''}`} onClick={() => selectScope('all', 'applied')}>
            All Jobs ({jobs.length})
          </button>
          <button type="button" className={`chip-btn ${scope === 'auto' ? 'active' : ''}`} onClick={() => selectScope('auto', 'applied')}>
            Auto-Applied ({autoCount})
          </button>
          <button type="button" className={`chip-btn ${scope === 'replied' ? 'active' : ''}`} onClick={() => selectScope('replied', 'replies')}>
            Replies, Interviews &amp; Offers ({activeReplyStageCount})
          </button>
          <button type="button" className={`chip-btn ${scope === 'failures' ? 'active' : ''}`} onClick={() => selectScope('failures', 'bounced')}>
            Bounces &amp; Rejected ({failRejectCount})
          </button>
          <button type="button" className={`chip-btn ${scope === 'manual' ? 'active' : ''}`} onClick={() => selectScope('manual', 'manual_fallback')}>
            Manual Portal Only
          </button>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <div style={{ position: 'relative', minWidth: 210 }}>
            <Search size={13} style={{ position: 'absolute', left: 9, top: '50%', transform: 'translateY(-50%)', color: 'var(--muted)' }} />
            <input
              className="input"
              style={{ paddingLeft: 28, fontSize: '0.8rem', minWidth: 210 }}
              placeholder="Search role, company, email..."
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
            />
          </div>
          <select
            className="input"
            style={{ width: 'auto', fontSize: '0.8rem', padding: '6px 10px' }}
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value)}
            aria-label="Sort Kanban cards"
          >
            <option value="activity">Sort: Latest Activity / Reply</option>
            <option value="score">Sort: Match Score</option>
            <option value="company">Sort: Company (A–Z)</option>
          </select>
        </div>
      </div>

      {/* Stage Focus / Jump Pills (Desktop + Tablet) */}
      <div className="chip-grid desktop-stage-pills" style={{ alignItems: 'center' }}>
        <button
          type="button"
          className={`chip-btn ${focusStage === '' ? 'active' : ''}`}
          onClick={() => setFocusStage('')}
        >
          All 9 Columns
        </button>
        {columnBuckets.map((col) => (
          <button
            key={col.key}
            type="button"
            className={`chip-btn ${focusStage === col.key ? 'active' : ''}`}
            style={{
              borderColor: focusStage === col.key ? col.accent : undefined,
              background: focusStage === col.key ? col.accent : undefined,
            }}
            onClick={() => handleStagePillClick(col.key)}
          >
            {col.shortTitle} ({col.items.length})
          </button>
        ))}
      </div>

      {/* Mobile Stage Switcher */}
      <div className="mobile-kanban-tabs" role="tablist" aria-label="Pipeline stages">
        {columnBuckets.map((col) => (
          <button
            key={col.key}
            type="button"
            role="tab"
            aria-selected={mobileCol === col.key}
            className={`chip-btn ${mobileCol === col.key ? 'active' : ''}`}
            style={{ whiteSpace: 'nowrap' }}
            onClick={() => setMobileCol(col.key)}
          >
            {col.shortTitle} ({col.items.length})
          </button>
        ))}
      </div>

      <div className={`kanban ${focusStage ? 'kanban-focused' : ''}`}>
        {visibleColumns.map((col) => {
          const items = col.items
          const limit = colLimits[col.key] || 50
          const visible = items.slice(0, limit)
          const isFocused = focusStage === col.key
          return (
            <div
              key={col.key}
              className={`kanban-col ${mobileCol === col.key ? 'mobile-active' : ''} ${dragOverCol === col.key ? 'drag-over' : ''}`}
              style={{ borderTop: `3px solid ${col.accent}` }}
              onDragOver={(e) => {
                e.preventDefault()
                if (dragOverCol !== col.key) setDragOverCol(col.key)
              }}
              onDragLeave={() => {
                if (dragOverCol === col.key) setDragOverCol('')
              }}
              onDrop={(e) => handleDropOnColumn(e, col)}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 10 }}>
                <strong style={{ fontSize: '0.86rem' }}>{col.title}</strong>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  {col.key === 'bounced' && items.length > 0 && (
                    <button
                      type="button"
                      className="btn sm"
                      style={{ padding: '2px 7px', fontSize: '0.7rem' }}
                      disabled={recovering}
                      onClick={handleRecoverBounced}
                      title="Try fixing typos, finding alt HR emails, or converting to Manual Portal"
                    >
                      <RotateCcw size={11} /> {recovering ? 'Fixing...' : 'Recover'}
                    </button>
                  )}
                  <span className="pill" style={{ borderColor: col.accent }}>{items.length}</span>
                </div>
              </div>

              {col.key === 'skipped' && (
                <div style={{ marginBottom: 8 }}>
                  <select
                    className="input"
                    style={{ fontSize: '0.74rem', padding: '4px 8px' }}
                    value={skipReasonFilter}
                    onChange={(e) => setSkipReasonFilter(e.target.value)}
                    aria-label="Filter skipped reason"
                  >
                    <option value="all">Filter: All Skipped Reasons</option>
                    <option value="outside_regions">Outside Target Regions</option>
                    <option value="low_score">Score Below Minimum</option>
                    <option value="experience_too_high">Experience &gt; Cap</option>
                    <option value="duplicate_cooldown">Duplicate / Already Applied</option>
                    <option value="dead_no_link_or_email">No Email / Dead Form</option>
                    <option value="closed_posting">Closed Posting</option>
                    <option value="manual_skip">Manual Skip</option>
                  </select>
                </div>
              )}

              {items.length === 0 ? (
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', padding: '10px 4px' }}>
                  No items in {col.title}.
                </div>
              ) : (
                <div className={isFocused ? 'kanban-cards-grid' : ''}>
                  {visible.map((j) => {
                    const ch = getChannelTag(j)
                    const applyLink = j.apply_url || j.url
                    const isFail = j.reply_kind === 'bounce' || j.status === 'bounced' || j.moved_from_failure
                    const isAutoAck = j.reply_kind === 'auto_ack'
                    return (
                      <div
                        key={j.id}
                        className="kanban-card"
                        draggable
                        onDragStart={(e) => {
                          setDragJobId(j.id)
                          e.dataTransfer?.setData('text/plain', String(j.id))
                        }}
                        onDragEnd={() => {
                          setDragJobId(null)
                          setDragOverCol('')
                        }}
                      >
                        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6, alignItems: 'flex-start' }}>
                          <div style={{ fontWeight: 600, fontSize: '0.85rem' }}>{j.title}</div>
                          {onOpenJob && (
                            <button
                              type="button"
                              className="btn sm"
                              style={{ padding: '2px 5px', flexShrink: 0 }}
                              onClick={() => onOpenJob(j.id)}
                              title="Open full job & reply details"
                            >
                              <ExternalLink size={11} />
                            </button>
                          )}
                        </div>
                        <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginBottom: 5 }}>
                          {j.company} · {j.score}% · {j.source}
                        </div>
                        <div className="chip-grid" style={{ marginBottom: 6 }}>
                          {ch && <span className={`pill ${ch.cls}`}>{ch.label}</span>}
                          {j.email && <span className="pill mid"><Mail size={10} /> {j.email}</span>}
                          {j.status === 'skip' && (j.skip_reason || j.blocker_reason) && (
                            <span className="pill warn">{j.skip_reason || j.blocker_reason}</span>
                          )}
                          {(col.key === 'manual_fallback' || col.key === 'bounced') && applyLink && (
                            <a className="btn sm primary" style={{ padding: '1px 7px', fontSize: '0.7rem', textDecoration: 'none' }} href={applyLink} target="_blank" rel="noreferrer">
                              <ExternalLink size={10} /> Open Link
                            </a>
                          )}
                        </div>
                        {(j.reply_subject || j.reply_from || j.reply_snippet) && (
                          <div style={{
                            background: isFail || j.status === 'rejected' ? 'rgba(239,68,68,0.12)' : (isAutoAck ? 'rgba(245,158,11,0.1)' : 'rgba(16,185,129,0.1)'),
                            border: `1px solid ${isFail || j.status === 'rejected' ? 'rgba(239,68,68,0.4)' : (isAutoAck ? 'rgba(245,158,11,0.35)' : 'rgba(16,185,129,0.35)')}`,
                            borderRadius: 7,
                            padding: '6px 8px',
                            marginBottom: 6,
                            fontSize: '0.74rem',
                          }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 4, alignItems: 'center' }}>
                              <span style={{ fontWeight: 700, color: isFail || j.status === 'rejected' ? '#f87171' : (isAutoAck ? 'var(--amber)' : 'var(--green)'), overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {(isFail || j.status === 'rejected') && <ShieldAlert size={11} style={{ verticalAlign: 'text-bottom', marginRight: 4 }} />}
                                {j.reply_from || 'Reply'}
                              </span>
                              <span className="pill" style={{ fontSize: '0.66rem', padding: '1px 5px' }}>
                                {isFail ? 'Failure / Bounce' : (j.status === 'rejected' ? 'Rejected' : (j.status === 'offer' ? 'Offer' : (j.status === 'interview' ? 'Interview' : (isAutoAck ? 'Auto-Ack' : 'Real Reply'))))}
                              </span>
                            </div>
                            {j.reply_subject && (
                              <div style={{ fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {j.reply_subject}
                              </div>
                            )}
                            {j.reply_snippet && (
                              <div style={{ color: 'var(--muted)', marginTop: 2, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
                                {j.reply_snippet}
                              </div>
                            )}
                          </div>
                        )}
                        {j.next_action && (
                          <div style={{
                            background: 'rgba(99,102,241,0.09)',
                            border: '1px solid rgba(99,102,241,0.28)',
                            borderRadius: 6,
                            padding: '5px 7px',
                            marginBottom: 6,
                            fontSize: '0.73rem',
                            color: 'var(--text)',
                          }}>
                            <strong style={{ color: 'var(--accent-2)' }}>Next:</strong> {j.next_action}
                          </div>
                        )}

                        {/* 1-Click Quick Stage Actions */}
                        <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap', marginBottom: 6 }}>
                          {(col.key === 'applied' || col.key === 'replies') && (
                            <>
                              <button type="button" className="btn sm" style={{ padding: '2px 7px', fontSize: '0.71rem' }} onClick={() => moveJob(j.id, 'interview', 'Interviews')}>
                                <ArrowRight size={10} /> Interview
                              </button>
                              <button type="button" className="btn sm green" style={{ padding: '2px 7px', fontSize: '0.71rem' }} onClick={() => moveJob(j.id, 'offer', 'Offers')}>
                                Offer
                              </button>
                              <button type="button" className="btn sm red" style={{ padding: '2px 7px', fontSize: '0.71rem' }} onClick={() => moveJob(j.id, 'rejected', 'Rejected')}>
                                Rejected
                              </button>
                            </>
                          )}
                          {col.key === 'interview' && (
                            <>
                              <button type="button" className="btn sm green" style={{ padding: '2px 7px', fontSize: '0.71rem' }} onClick={() => moveJob(j.id, 'offer', 'Offers')}>
                                Offer
                              </button>
                              <button type="button" className="btn sm red" style={{ padding: '2px 7px', fontSize: '0.71rem' }} onClick={() => moveJob(j.id, 'rejected', 'Rejected')}>
                                Rejected
                              </button>
                            </>
                          )}
                          {(col.key === 'bounced' || col.key === 'skipped') && (
                            <button type="button" className="btn sm" style={{ padding: '2px 7px', fontSize: '0.71rem' }} onClick={() => moveJob(j.id, 'new', 'Queue')}>
                              <RotateCcw size={10} /> Move to Queue
                            </button>
                          )}
                        </div>

                        <select
                          className="input"
                          style={{ padding: '4px 8px', fontSize: '0.77rem' }}
                          value={j.status}
                          onChange={(e) => moveJob(j.id, e.target.value)}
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
                    )
                  })}
                  {items.length > visible.length && (
                    <button
                      type="button"
                      className="btn sm"
                      style={{ width: '100%' }}
                      onClick={() => setColLimits((p) => ({ ...p, [col.key]: (p[col.key] || 50) + 50 }))}
                    >
                      Show 50 More ({items.length - visible.length} left)
                    </button>
                  )}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
