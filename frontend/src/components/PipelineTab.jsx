import React, { useMemo, useState } from 'react'
import { ExternalLink, Inbox, Mail, RefreshCw, ShieldAlert } from 'lucide-react'
import { apiFetch } from '../api'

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
  if (j.status === 'interview' || j.status === 'offer') return 'replies_interviews'
  if (j.status === 'applied') {
    if (j.replied_at && (j.reply_kind || 'human') === 'human') return 'replies_interviews'
    return 'applied'
  }
  if (j.status === 'new') {
    if (j.action_bucket === 'auto_fill_ready') return 'manual_fallback'
    if (['email_ready', 'waiting_hr_hours', 'needs_probe'].includes(j.action_bucket)) return 'pending_auto'
    return 'not_applied'
  }
  return 'not_applied'
}

export default function PipelineTab({ jobs, stats = {}, onReload, onNotify, onOpenJob }) {
  const [checking, setChecking] = useState(false)
  const [analyzing, setAnalyzing] = useState(false)
  const [scope, setScope] = useState('auto') // 'auto' | 'all' | 'manual' | 'replied' | 'failures'
  const [colLimits, setColLimits] = useState({})
  const [mobileCol, setMobileCol] = useState('applied')
  const [mobileSummaryOpen, setMobileSummaryOpen] = useState(false)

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

  async function moveJob(id, status) {
    await apiFetch(`/api/jobs/${id}/mark`, { method: 'POST', body: { status } })
    await onReload()
  }

  const scopedJobs = useMemo(() => {
    return jobs.filter((j) => {
      if (scope === 'auto') {
        if (j.apply_channel === 'manual') return false
        if (j.status === 'new' && j.action_bucket === 'auto_fill_ready' && !j.moved_from_failure) return false
        return true
      }
      if (scope === 'manual') {
        return j.apply_channel === 'manual' || (j.status === 'new' && j.action_bucket === 'auto_fill_ready')
      }
      if (scope === 'replied') {
        return Boolean(j.replied_at)
      }
      if (scope === 'failures') {
        return j.status === 'bounced' || j.status === 'rejected' || j.reply_kind === 'bounce' || Boolean(j.moved_from_failure)
      }
      return true
    })
  }, [jobs, scope])

  const columns = [
    { key: 'pending_auto', title: 'Pending Auto-Apply', shortTitle: 'Pending Auto' },
    { key: 'applied', title: scope === 'manual' ? 'Manual Applied' : 'Auto-Applied (Sent)', shortTitle: scope === 'manual' ? 'Manual Sent' : 'Sent' },
    { key: 'replies_interviews', title: 'Replies, Interviews & Offers', shortTitle: 'Replies' },
    { key: 'manual_fallback', title: 'Moved to Manual Portal', shortTitle: 'Manual Portal' },
    { key: 'not_applied', title: 'Not Applied (Failed / Skipped)', shortTitle: 'Not Applied' },
  ]

  const columnBuckets = useMemo(
    () =>
      columns.map((col) => {
        const items = scopedJobs
          .filter((j) => getColumnKey(j) === col.key)
          .sort((a, b) => {
            const fa = a.moved_from_failure ? 2 : (a.replied_at ? 1 : 0)
            const fb = b.moved_from_failure ? 2 : (b.replied_at ? 1 : 0)
            if (fa !== fb) return fb - fa
            return (b.score || 0) - (a.score || 0)
          })
        return { ...col, items }
      }),
    [scopedJobs, scope],
  )

  function selectScope(nextScope, defaultCol) {
    setScope(nextScope)
    setMobileCol(defaultCol)
  }

  const nar = stats.not_applied_reasons || {}
  const repliedCount = jobs.filter((j) => j.replied_at).length
  const failureCount = jobs.filter((j) => j.status === 'bounced' || j.reply_kind === 'bounce' || j.moved_from_failure).length

  return (
    <div style={{ display: 'grid', gap: 12 }}>
      <div className="toolbar" style={{ justifyContent: 'space-between', marginBottom: 0 }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: '0.94rem' }}>
            Application &amp; Outreach Kanban ({jobs.length} total jobs)
          </div>
          <div className="kanban-desc" style={{ fontSize: '0.8rem', color: 'var(--muted)' }}>
            Tracks auto-applied emails, real HR replies vs auto-acks, bounced/failure redirects moved to Manual Portal, and exact Not-Applied reasons.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="btn" disabled={checking || analyzing} onClick={handleAnalyzeAll}>
            <RefreshCw size={14} /> {analyzing ? 'Analyzing...' : 'Check Mails & Analyze Notes'}
          </button>
          <button type="button" className="btn primary" disabled={checking || analyzing} onClick={handleCheckReplies}>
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

      {/* Applied vs Not Applied Disposition Strip */}
      <div className={`card mobile-collapsible ${mobileSummaryOpen ? 'open' : ''}`} style={{ padding: '10px 14px', display: 'grid', gap: 8 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: '0.8rem' }}>
          <strong style={{ color: 'var(--green)' }}>Applied ({stats.applied_total ?? 0}):</strong>
          <span className="pill high">Auto-Applied: {stats.applied_auto ?? 0}</span>
          <span className="pill warn">Manual Applied: {stats.applied_manual ?? 0}</span>
          <span className="pill high">Real Replies: {stats.replied ?? 0}</span>
          <span className="pill mid">Auto-Acks: {stats.auto_acks ?? 0}</span>
          <span className="pill mid">Interviews/Offers: {(stats.interview ?? 0) + (stats.offer ?? 0)}</span>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: '0.8rem' }}>
          <strong style={{ color: 'var(--amber)' }}>Not Applied / Pending ({(stats.new ?? 0) + (stats.skipped ?? 0) + (stats.bounced ?? 0)}):</strong>
          <span className="pill mid">Pending Auto: {nar.pending_auto ?? 0}</span>
          <span className="pill warn">Manual Portal: {nar.pending_manual ?? 0}</span>
          <span className="pill bounce">Bounced / Failed→Manual: {(nar.bounced ?? 0) + (nar.moved_from_failure ?? 0)}</span>
          <span className="pill">Outside Regions: {nar.outside_regions ?? 0}</span>
          <span className="pill">Exp &gt; Cap: {nar.experience_too_high ?? 0}</span>
          <span className="pill">Score &lt; Min: {nar.low_score ?? 0}</span>
          <span className="pill">No Email/Form Stub: {nar.dead_no_link_or_email ?? 0}</span>
          {(nar.closed_posting ?? 0) > 0 && <span className="pill">Closed Posting: {nar.closed_posting}</span>}
          {(nar.duplicate_cooldown ?? 0) > 0 && <span className="pill">Duplicate 15d: {nar.duplicate_cooldown}</span>}
        </div>
      </div>

      {/* Kanban Scope Filters */}
      <div className="chip-grid">
        <button type="button" className={`chip-btn ${scope === 'auto' ? 'active' : ''}`} onClick={() => selectScope('auto', 'applied')}>
          Auto-Applied &amp; Replies (Default)
        </button>
        <button type="button" className={`chip-btn ${scope === 'all' ? 'active' : ''}`} onClick={() => selectScope('all', 'applied')}>
          All Jobs ({jobs.length})
        </button>
        <button type="button" className={`chip-btn ${scope === 'replied' ? 'active' : ''}`} onClick={() => selectScope('replied', 'replies_interviews')}>
          All Replies ({repliedCount})
        </button>
        <button type="button" className={`chip-btn ${scope === 'failures' ? 'active' : ''}`} onClick={() => selectScope('failures', 'manual_fallback')}>
          Bounces &amp; Failure Redirects ({failureCount})
        </button>
        <button type="button" className={`chip-btn ${scope === 'manual' ? 'active' : ''}`} onClick={() => selectScope('manual', 'applied')}>
          Manual Portal Only
        </button>
      </div>

      {/* Mobile Stage Switcher (replaces 5-col horizontal scroll on phones) */}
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

      <div className="kanban">
        {columnBuckets.map((col) => {
          const items = col.items
          const limit = colLimits[col.key] || 50
          const visible = items.slice(0, limit)
          return (
            <div key={col.key} className={`kanban-col ${mobileCol === col.key ? 'mobile-active' : ''}`}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                <strong style={{ fontSize: '0.86rem' }}>{col.title}</strong>
                <span className="pill">{items.length}</span>
              </div>
              {items.length === 0 ? (
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', padding: '10px 4px' }}>
                  No items in {col.title}.
                </div>
              ) : (
                <>
                  {visible.map((j) => {
                    const ch = getChannelTag(j)
                    const applyLink = j.apply_url || j.url
                    const isFail = j.reply_kind === 'bounce' || j.status === 'bounced' || j.moved_from_failure
                    const isAutoAck = j.reply_kind === 'auto_ack'
                    return (
                      <div key={j.id} className="kanban-card">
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
                          {col.key === 'manual_fallback' && applyLink && (
                            <a className="btn sm primary" style={{ padding: '1px 7px', fontSize: '0.7rem', textDecoration: 'none' }} href={applyLink} target="_blank" rel="noreferrer">
                              <ExternalLink size={10} /> Apply Link
                            </a>
                          )}
                        </div>
                        {(j.reply_subject || j.reply_from || j.reply_snippet) && (
                          <div style={{
                            background: isFail ? 'rgba(239,68,68,0.12)' : (isAutoAck ? 'rgba(245,158,11,0.1)' : 'rgba(16,185,129,0.1)'),
                            border: `1px solid ${isFail ? 'rgba(239,68,68,0.4)' : (isAutoAck ? 'rgba(245,158,11,0.35)' : 'rgba(16,185,129,0.35)')}`,
                            borderRadius: 7,
                            padding: '6px 8px',
                            marginBottom: 6,
                            fontSize: '0.74rem',
                          }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 4, alignItems: 'center' }}>
                              <span style={{ fontWeight: 700, color: isFail ? '#f87171' : (isAutoAck ? 'var(--amber)' : 'var(--green)'), overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {isFail && <ShieldAlert size={11} style={{ verticalAlign: 'text-bottom', marginRight: 4 }} />}
                                {j.reply_from || 'Reply'}
                              </span>
                              <span className="pill" style={{ fontSize: '0.66rem', padding: '1px 5px' }}>
                                {isFail ? 'Failure / Bounce' : (isAutoAck ? 'Auto-Ack' : 'Real Reply')}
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
                </>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
