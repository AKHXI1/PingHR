import React, { useMemo, useState } from 'react'
import {
  Activity, ArrowRight, Briefcase, CheckCircle2, Circle, Clock, Inbox,
  Mail, Pause, Play, RefreshCw, Send, Sparkles, TrendingUp, Zap,
} from 'lucide-react'
import { apiFetch } from '../api'

export default function DashboardTab({
  user,
  profile,
  jobs,
  stats,
  onReloadAll,
  onNotify,
  onNavigateTab,
  onOpenSetupGuide,
  onOpenJob,
  onOpenStatus,
}) {
  const [busy, setBusy] = useState('')

  const smtpReady = Boolean(
    profile?.keys?.gmail_oauth_set ||
    profile?.keys?.gmail_bridge_set ||
    ((profile?.apply?.smtp_user || profile?.contact_email) && (
      profile?.keys?.smtp_password_set ||
      profile?.keys?.brevo_key_set ||
      profile?.keys?.resend_key_set
    )) ||
    stats?.smtp_ready
  )
  const isCloudHost = typeof window !== 'undefined' && (
    window.location.hostname.endsWith('.vercel.app') || window.location.hostname.endsWith('.onrender.com')
  )
  const hasHttpsEmail = Boolean(
    profile?.keys?.gmail_oauth_set ||
    profile?.keys?.gmail_bridge_set ||
    ((profile?.apply?.smtp_user || profile?.contact_email) && (
      profile?.keys?.brevo_key_set || profile?.keys?.resend_key_set
    ))
  )
  const smtpOnlyOnCloud = Boolean(
    isCloudHost && smtpReady && (!hasHttpsEmail || profile?.apply?.email_provider === 'smtp')
  )
  const hasResume = Boolean((profile?.resume_text || '').trim()) || Boolean(stats?.has_resume)
  const hasGithub = Boolean((profile?.github?.projects || []).length > 0)
  const hasAiKey = Boolean(profile?.keys?.gemini_key_set || profile?.keys?.anthropic_key_set)
  const hasJobs = Number(stats?.total || 0) > 0

  const checklist = [
    {
      id: 'resume',
      done: hasResume,
      label: 'Upload Resume & Extract Skills',
      detail: hasResume ? `${profile?.all_skills?.length || stats?.skills_count || 0} skills detected` : 'Required for scoring & cover letters',
      actionLabel: hasResume ? 'Edit Profile' : 'Upload Resume (Step 1)',
      onClick: () => (hasResume || !onOpenSetupGuide ? onNavigateTab('profile') : onOpenSetupGuide(1)),
    },
    {
      id: 'github',
      done: hasGithub,
      label: 'Sync GitHub Portfolio (Optional)',
      detail: hasGithub ? `${profile.github.projects.length} repos linked` : 'Enriches outreach with real projects',
      actionLabel: 'Sync GitHub',
      onClick: () => onNavigateTab('profile'),
    },
    {
      id: 'smtp',
      done: smtpReady && !smtpOnlyOnCloud,
      label: 'Connect Email for Auto Apply',
      detail: smtpOnlyOnCloud
        ? 'Direct SMTP is blocked on Render Free — connect Gmail (1-click) or add Brevo for HTTPS'
        : (smtpReady ? 'Ready to send & check replies' : 'Needed for 1-click email & Autopilot sending'),
      actionLabel: (smtpReady && !smtpOnlyOnCloud) ? 'Settings' : 'Configure Email (Step 3)',
      onClick: () => ((smtpReady && !smtpOnlyOnCloud) || !onOpenSetupGuide ? onNavigateTab('settings') : onOpenSetupGuide(3)),
    },
    {
      id: 'ai',
      done: hasAiKey,
      label: 'Add Gemini / Claude API Key (Optional)',
      detail: hasAiKey ? `Active: ${stats?.ai_mode || 'AI API'}` : 'Using built-in Smart Resume+JD matcher',
      actionLabel: 'API Keys',
      onClick: () => onNavigateTab('settings'),
    },
    {
      id: 'jobs',
      done: hasJobs,
      label: 'Pull Your First Job Matches',
      detail: hasJobs ? `${stats.total} matched jobs in workspace` : 'Scan global boards & MNC portals',
      actionLabel: 'Find Live Jobs',
      onClick: () => handleQuickFetch(false),
    },
  ]

  const completedCount = checklist.filter((c) => c.done).length

  const topRecommended = useMemo(() => {
    const tzBonus = { morning: 25, business: 12, saturday_open: 10, night: 4, weekend: 0 }
    return jobs
      .filter((j) => j.status === 'new')
      .map((j) => ({
        ...j,
        _rank: Number(j.score || 0) + (tzBonus[j.tz_window] || 0) + (j.email ? 8 : 0),
      }))
      .sort((a, b) => b._rank - a._rank)
      .slice(0, 6)
  }, [jobs])

  const funnelStages = [
    { key: 'new', label: 'New Queue', count: stats?.new ?? 0, color: 'var(--accent)' },
    { key: 'applied', label: 'Applied', count: stats?.applied_total ?? 0, color: 'var(--cyan)' },
    { key: 'interview', label: 'Interview', count: stats?.interview ?? 0, color: 'var(--amber)' },
    { key: 'offer', label: 'Offer', count: stats?.offer ?? 0, color: 'var(--green)' },
    { key: 'bounced', label: 'Bounced', count: stats?.bounced ?? 0, color: 'var(--red)' },
  ]
  const maxFunnel = Math.max(1, ...funnelStages.map((s) => s.count))

  const sourceBreakdown = stats?.source_breakdown || []
  const maxSourceCount = Math.max(1, ...sourceBreakdown.map((s) => s.count))
  const dailyTrend = stats?.daily_trend || []
  const maxDaily = Math.max(1, ...dailyTrend.map((d) => d.count))
  const recentReplies = stats?.recent_replies || []
  const ap = stats?.autopilot_summary || {}
  const radar = stats?.radar || []
  const ac = stats?.action_counts || {}
  const nar = stats?.not_applied_reasons || {}

  const dailyPct = Math.min(100, Math.round(((stats?.applied_today || 0) / Math.max(1, stats?.max_per_day || 25)) * 100))

  async function handleQuickFetch(cacheOnly = false, demo = false) {
    setBusy(demo ? 'demo' : cacheOnly ? 'cache' : 'fetch')
    try {
      const res = await apiFetch('/api/jobs/fetch', {
        method: 'POST',
        body: { use_cache_only: cacheOnly, demo },
      })
      const diag = res.diagnostics || {}
      if (res.added > 0) {
        onNotify(`Matched ${res.added} new job(s) for your profile.`, 'ok')
      } else if ((diag.catalog_checked || 0) > 0) {
        const locHint = (diag.active_location_filter || []).length
          ? ` (Location filter [${diag.active_location_filter.join(', ')}] skipped ${diag.skipped_location_or_exclude || 0}; Min Score ${diag.min_score} skipped ${diag.skipped_min_score || 0})`
          : ` (${diag.skipped_location_or_exclude || 0} excluded, ${diag.skipped_min_score || 0} below Min Score ${diag.min_score})`
        onNotify(`Scanned ${diag.catalog_checked} jobs, 0 new matches${locHint}.`, 'warn')
      } else {
        onNotify('No new live jobs returned from boards right now. Try "Partner Leads" in Jobs or "Load Demo Jobs".', 'warn')
      }
      await onReloadAll()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleCheckReplies() {
    setBusy('replies')
    try {
      const res = await apiFetch('/api/outreach/check-replies', { method: 'POST' })
      onNotify(`Checked ${res.checked} inbox messages -> ${res.new_replies} new replies, ${res.bounces} bounce(s).`, 'ok')
      await onReloadAll()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleAutopilot(action) {
    setBusy(`ap-${action}`)
    try {
      const res = await apiFetch('/api/outreach/autopilot', { method: 'POST', body: { action } })
      onNotify(res.message || 'Autopilot updated.', 'ok')
      await onReloadAll()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleQuickSend(job) {
    setBusy(`send-${job.id}`)
    try {
      const res = await apiFetch('/api/outreach/apply-batch', {
        method: 'POST',
        body: { ids: [job.id], refresh_content: false },
      })
      if (res.sent?.length) {
        onNotify(`Sent application to ${job.company} (${job.email}).`, 'ok')
      } else if (res.skipped?.length) {
        onNotify(`Skipped: ${res.skipped[0].reason}`, 'warn')
      } else if (res.errors?.length) {
        onNotify(res.errors[0].error, 'err')
      }
      await onReloadAll()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSendFollowUps() {
    setBusy('followup')
    try {
      const res = await apiFetch('/api/outreach/follow-up-due', { method: 'POST', body: { limit: 5 } })
      onNotify(
        res.sent?.length
          ? `Sent ${res.sent.length} polite 5-day follow-up(s)!`
          : (res.errors?.length ? res.errors[0].error : 'No eligible follow-ups due right now.'),
        res.sent?.length ? 'ok' : 'warn',
      )
      await onReloadAll()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleArchiveDead() {
    setBusy('archive')
    try {
      const res = await apiFetch('/api/jobs/archive-unreachable', { method: 'POST' })
      onNotify(`Archived ${res.archived} unreachable URL stub(s) out of your queue.`, 'ok')
      await onReloadAll()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  return (
    <div className="dash-stack">
      {/* Hero Action Bar */}
      <section className="card dash-hero">
        <div>
          <div className="dash-kicker">
            <Sparkles size={14} /> PERSONAL CAREER COMMAND CENTER
          </div>
          <h3 style={{ margin: '4px 0 4px', fontSize: '1.25rem' }}>
            Welcome back, {user?.full_name || 'Applicant'}
          </h3>
          <div style={{ fontSize: '0.85rem', color: 'var(--muted)' }}>
            {profile?.headline || 'Set your headline in Profile & Resume'} · AI Writer: <strong>{stats?.ai_mode || 'Smart Resume+JD'}</strong> · Autopilot: <strong>{ap.running ? 'Running 24/7' : 'Paused'}</strong>
          </div>
        </div>
        <div className="dash-hero-actions">
          <button type="button" className="btn primary" disabled={!!busy} onClick={() => handleQuickFetch(false)}>
            <RefreshCw size={14} /> {busy === 'fetch' ? 'Scanning Boards...' : 'Find Live Jobs'}
          </button>
          <button type="button" className="btn" disabled={!!busy} onClick={() => handleQuickFetch(true)}>
            <Sparkles size={14} /> {busy === 'cache' ? 'Matching...' : 'Quick Match'}
          </button>
          <button type="button" className="btn" disabled={!!busy} onClick={handleCheckReplies}>
            <Inbox size={14} /> {busy === 'replies' ? 'Checking...' : 'Check Replies'}
          </button>
          <button type="button" className="btn" disabled={!!busy} onClick={() => handleAutopilot('run_once')}>
            <Zap size={14} /> {busy === 'ap-run_once' ? 'Running...' : 'Run 1 Cycle'}
          </button>
          {ap.running ? (
            <button type="button" className="btn amber" disabled={!!busy} onClick={() => handleAutopilot('stop')}>
              <Pause size={14} /> Pause Autopilot
            </button>
          ) : (
            <button type="button" className="btn green" disabled={!!busy} onClick={() => handleAutopilot('start')}>
              <Play size={14} /> Start Autopilot
            </button>
          )}
        </div>
      </section>

      {/* Top KPI Strip */}
      <section className="kpi-grid">
        <div className="card kpi-card" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('new')}>
          <div className="kpi-label">Queued Matches</div>
          <div className="kpi-val">{stats?.new ?? 0}</div>
          <div className="kpi-sub">{stats?.total ?? 0} total matched jobs</div>
        </div>

        <div className="card kpi-card" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('applied')}>
          <div className="kpi-label">Applied Today</div>
          <div className="kpi-val">{stats?.applied_today ?? 0}<span className="kpi-denom">/{stats?.max_per_day ?? 25}</span></div>
          <div className="kpi-bar-track"><div className="kpi-bar-fill" style={{ width: `${dailyPct}%` }} /></div>
          <div className="kpi-sub">{stats?.applied_total ?? 0} lifetime applications</div>
        </div>

        <div className="card kpi-card" style={{ cursor: 'pointer' }} onClick={() => onNavigateTab('pipeline')}>
          <div className="kpi-label">Real Recruiter Replies</div>
          <div className="kpi-val">{stats?.reply_rate ?? 0}%</div>
          <div className="kpi-sub">
            {stats?.replied ?? 0} real · {stats?.auto_acks ?? 0} auto-acks · {stats?.waiting ?? 0} waiting
          </div>
        </div>

        <div className="card kpi-card" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('interview')}>
          <div className="kpi-label">Interviews &amp; Offers</div>
          <div className="kpi-val">{(stats?.interview ?? 0) + (stats?.offer ?? 0)}</div>
          <div className="kpi-sub">{stats?.interview ?? 0} interviews · {stats?.offer ?? 0} offers · {stats?.bounced ?? 0} bounced</div>
        </div>
      </section>

      {/* Smart Action Center: Clear Plain-English Queue Breakdown */}
      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
          <div>
            <h3 style={{ margin: 0, fontSize: '1rem' }}>What Needs Your Attention Right Now</h3>
            <div style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
              Clear breakdown of your {stats?.new ?? 0} queued jobs ({stats?.skipped ?? 0} archived/filtered out of {stats?.total ?? 0} matched)
            </div>
          </div>
          <button type="button" className="btn sm" onClick={() => onOpenStatus('new')}>
            Open Queue <ArrowRight size={13} />
          </button>
        </div>
        <div className="checklist-grid">
            <div className="check-tile">
            <div>
              <div style={{ fontWeight: 700, fontSize: '0.9rem' }}>Auto Apply Ready: {ac.email_ready ?? 0}</div>
              <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 2 }}>
                {ac.email_ready_now ?? 0} send now · {ac.needs_probe ?? 0} discovering HR email
              </div>
            </div>
            <button type="button" className="btn sm green" onClick={() => onOpenStatus('email_ready')}>
              Open Auto Apply
            </button>
          </div>
          <div className="check-tile">
            <div>
              <div style={{ fontWeight: 700, fontSize: '0.9rem' }}>Manual Apply Queue: {ac.auto_fill_ready ?? 0}</div>
              <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 2 }}>
                LinkedIn, Workday, CAPTCHA, or external sites
              </div>
            </div>
            <button type="button" className="btn sm amber" onClick={() => onOpenStatus('captcha')}>
              Open Manual Apply
            </button>
          </div>
          <div className="check-tile">
            <div>
              <div style={{ fontWeight: 700, fontSize: '0.9rem' }}>5d+ Follow-Ups Due: {ac.followup_due ?? 0}</div>
              <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 2 }}>
                Unanswered direct HR emails ready for 1 polite bump
              </div>
            </div>
            <button type="button" className="btn sm primary" disabled={!!busy || !(ac.followup_due)} onClick={handleSendFollowUps}>
              {busy === 'followup' ? 'Sending...' : 'Send Follow-Ups'}
            </button>
          </div>
          <div className="check-tile">
            <div>
              <div style={{ fontWeight: 700, fontSize: '0.9rem' }}>Unreachable Links: {ac.unreachable ?? 0}</div>
              <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 2 }}>
                {ac.needs_probe ?? 0} pending discovery · dead stubs can be archived
              </div>
            </div>
            <button type="button" className="btn sm" disabled={!!busy || !(ac.unreachable)} onClick={handleArchiveDead}>
              {busy === 'archive' ? 'Archiving...' : 'Archive Dead'}
            </button>
          </div>
        </div>
      </section>

      {/* Complete Job Disposition Breakdown */}
      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
          <div>
            <h3 style={{ margin: 0, fontSize: '1rem' }}>
              All {stats?.total ?? 0} Matched Jobs — Applied vs Why Not Applied
            </h3>
            <div style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
              Applied: <strong>{stats?.applied_total ?? 0}</strong> ({stats?.applied_auto ?? 0} Auto · {stats?.applied_manual ?? 0} Manual) ·
              Pending: <strong>{stats?.new ?? 0}</strong> ({nar.pending_auto ?? 0} Auto · {nar.pending_manual ?? 0} Manual Portal) ·
              Skipped / Filtered: <strong>{stats?.skipped ?? 0}</strong>
            </div>
          </div>
          <button type="button" className="btn sm primary" onClick={() => onNavigateTab('pipeline')}>
            Open Kanban Board <ArrowRight size={13} />
          </button>
        </div>
        <div className="chip-grid">
          <span className="pill high" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('applied')}>
            Applied Auto: {stats?.applied_auto ?? 0}
          </span>
          <span className="pill warn" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('applied')}>
            Applied Manual: {stats?.applied_manual ?? 0}
          </span>
          <span className="pill mid" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('email_ready')}>
            Pending Auto-Apply: {nar.pending_auto ?? 0}
          </span>
          <span className="pill warn" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('captcha')}>
            Manual Portal Queue: {nar.pending_manual ?? 0}
          </span>
          {((nar.bounced ?? 0) + (nar.moved_from_failure ?? 0)) > 0 && (
            <span className="pill bounce" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('captcha')}>
              Email Failures / Bounced→Manual: {(nar.bounced ?? 0) + (nar.moved_from_failure ?? 0)}
            </span>
          )}
          <span className="pill" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('skip')}>
            Outside Regions (US/EU/LatAm): {nar.outside_regions ?? 0}
          </span>
          <span className="pill" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('skip')}>
            Experience &gt; Cap: {nar.experience_too_high ?? 0}
          </span>
          <span className="pill" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('skip')}>
            Low Match Score (&lt;Min): {nar.low_score ?? 0}
          </span>
          <span className="pill" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('skip')}>
            Dead Aggregator (No Link/Email): {nar.dead_no_link_or_email ?? 0}
          </span>
          {(nar.closed_posting ?? 0) > 0 && (
            <span className="pill" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('skip')}>
              Closed Postings: {nar.closed_posting}
            </span>
          )}
          {(nar.duplicate_cooldown ?? 0) > 0 && (
            <span className="pill" style={{ cursor: 'pointer' }} onClick={() => onOpenStatus('skip')}>
              Duplicate Cooldown (15d): {nar.duplicate_cooldown}
            </span>
          )}
          {(nar.auto_cleaned ?? 0) > 0 && (
            <span className="pill" title="Unapply-able skipped/failed jobs removed by 24h recheck (can still return if new HR email or ATS link appears)">
              Auto-Cleaned (24h Recheck): {nar.auto_cleaned}
            </span>
          )}
        </div>
      </section>

      {/* Setup Checklist */}
      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, flexWrap: 'wrap', gap: 8 }}>
          <h3 style={{ margin: 0, fontSize: '1rem' }}>
            Account Readiness Checklist ({completedCount}/{checklist.length})
          </h3>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            {onOpenSetupGuide && (
              <button type="button" className="btn sm primary" onClick={() => onOpenSetupGuide(1)}>
                <Sparkles size={13} /> Step-by-Step Setup Guide
              </button>
            )}
            <span className={`pill ${completedCount === checklist.length ? 'high' : 'mid'}`}>
              {completedCount === checklist.length ? 'All Systems Ready' : `${checklist.length - completedCount} step(s) left`}
            </span>
          </div>
        </div>
        <div className="checklist-grid">
          {checklist.map((item) => (
            <div key={item.id} className={`check-tile ${item.done ? 'done' : ''}`}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                {item.done
                  ? <CheckCircle2 size={17} color="var(--green)" style={{ flexShrink: 0, marginTop: 2 }} />
                  : <Circle size={17} color="var(--amber)" style={{ flexShrink: 0, marginTop: 2 }} />}
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 600, fontSize: '0.85rem' }}>{item.label}</div>
                  <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 2 }}>{item.detail}</div>
                </div>
              </div>
              <button type="button" className="btn sm" onClick={item.onClick}>
                {item.actionLabel}
              </button>
            </div>
          ))}
        </div>
      </section>

      {/* Middle Row: Top Recommended Jobs + Pipeline & Source Analytics */}
      <section className="dash-split">
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
            <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
              <Briefcase size={17} /> Top Recommended Jobs Right Now
            </h3>
            <button type="button" className="btn sm" onClick={() => onOpenStatus('new')}>
              View All <ArrowRight size={13} />
            </button>
          </div>
          {topRecommended.length === 0 ? (
            <div style={{ padding: '24px 12px', textAlign: 'center', color: 'var(--muted)' }}>
              <p style={{ marginTop: 0 }}>No queued matches yet. Scan global &amp; MNC job boards to populate your feed.</p>
              <div style={{ display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
                <button type="button" className="btn primary" disabled={!!busy} onClick={() => handleQuickFetch(false, false)}>
                  <RefreshCw size={14} /> {busy === 'fetch' ? 'Scanning...' : 'Find Live Jobs'}
                </button>
                <button type="button" className="btn" disabled={!!busy} onClick={() => onNavigateTab('auto_apply')}>
                  Go to Auto Apply &amp; Partner Leads
                </button>
                <button type="button" className="btn" disabled={!!busy} onClick={() => handleQuickFetch(false, true)}>
                  Load Demo Jobs
                </button>
              </div>
            </div>
          ) : (
            <div className="rec-list">
              {topRecommended.map((j) => (
                <div key={j.id} className="rec-row">
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <strong
                        style={{ fontSize: '0.92rem', cursor: 'pointer', color: 'var(--text)' }}
                        onClick={() => onOpenJob(j.id)}
                      >
                        {j.title}
                      </strong>
                      <span className={`pill ${j.score >= 60 ? 'high' : 'mid'}`}>{j.score}%</span>
                      <span className={`pill ${j.tz_window === 'morning' ? 'high' : ''}`}>{j.tz_badge}</span>
                    </div>
                    <div style={{ fontSize: '0.8rem', color: 'var(--muted)', marginTop: 3 }}>
                      {j.company || 'Company'} · {j.location || 'Remote'} · <span style={{ textTransform: 'uppercase' }}>{j.source}</span>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
                    {j.email && smtpReady && (
                      <button
                        type="button"
                        className="btn sm green"
                        disabled={!!busy}
                        onClick={() => handleQuickSend(j)}
                        title={`Send email + resume to ${j.email}`}
                      >
                        <Send size={12} /> Send
                      </button>
                    )}
                    <button type="button" className="btn sm" onClick={() => onOpenJob(j.id)}>
                      Review
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="card" style={{ display: 'grid', gap: 16 }}>
          <div>
            <h3 style={{ margin: '0 0 10px', display: 'flex', alignItems: 'center', gap: 8 }}>
              <TrendingUp size={17} /> Pipeline Funnel (Click to Filter)
            </h3>
            <div style={{ display: 'grid', gap: 8 }}>
              {funnelStages.map((st) => (
                <div
                  key={st.key}
                  className="funnel-row"
                  onClick={() => onOpenStatus(st.key)}
                  title={`Open ${st.label} in Jobs & Outreach`}
                >
                  <span style={{ fontSize: '0.82rem', width: 92, color: 'var(--muted)' }}>{st.label}</span>
                  <div className="funnel-track">
                    <div
                      className="funnel-fill"
                      style={{
                        width: `${Math.max(st.count > 0 ? 6 : 0, Math.round((st.count / maxFunnel) * 100))}%`,
                        background: st.color,
                      }}
                    />
                  </div>
                  <strong style={{ fontSize: '0.84rem', width: 34, textAlign: 'right' }}>{st.count}</strong>
                </div>
              ))}
            </div>
          </div>

          <div>
            <h4 style={{ margin: '0 0 8px', fontSize: '0.9rem' }}>7-Day Outreach Activity</h4>
            <div className="trend-bars">
              {dailyTrend.map((d) => (
                <div key={d.date} className="trend-col" title={`${d.date}: ${d.count} sent`}>
                  <span className="trend-num">{d.count || ''}</span>
                  <div className="trend-bar-wrap">
                    <div
                      className="trend-bar"
                      style={{ height: `${Math.max(d.count > 0 ? 14 : 4, Math.round((d.count / maxDaily) * 100))}%` }}
                    />
                  </div>
                  <span className="trend-lbl">{d.label}</span>
                </div>
              ))}
            </div>
          </div>

          <div>
            <h4 style={{ margin: '0 0 8px', fontSize: '0.9rem' }}>Top Job Sources &amp; MNC Portals</h4>
            {sourceBreakdown.length === 0 ? (
              <div style={{ fontSize: '0.82rem', color: 'var(--muted)' }}>Fetch jobs to see source breakdown.</div>
            ) : (
              <div style={{ display: 'grid', gap: 6 }}>
                {sourceBreakdown.map((sb) => (
                  <div key={sb.source} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.8rem' }}>
                    <span style={{ width: 108, color: 'var(--muted)', overflow: 'hidden', textOverflow: 'ellipsis' }}>{sb.source}</span>
                    <div className="funnel-track">
                      <div
                        className="funnel-fill"
                        style={{ width: `${Math.round((sb.count / maxSourceCount) * 100)}%`, background: 'var(--accent-2)' }}
                      />
                    </div>
                    <span style={{ width: 58, textAlign: 'right', color: 'var(--muted)' }}>
                      <strong style={{ color: 'var(--text)' }}>{sb.count}</strong> ({sb.email_count}<Mail size={10} style={{ verticalAlign: 'middle', marginLeft: 2 }} />)
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Bottom Row: Recent Replies + Autopilot & HR Timezone Radar */}
      <section className="dash-split">
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
              <Activity size={17} /> Recent Replies &amp; Autopilot Activity
            </h3>
            <button type="button" className="btn sm" onClick={() => onNavigateTab('autopilot')}>
              Open Autopilot <ArrowRight size={13} />
            </button>
          </div>

          <h4 style={{ margin: '0 0 8px', fontSize: '0.85rem', color: 'var(--muted)' }}>Latest Recruiter Replies</h4>
          {recentReplies.length === 0 ? (
            <div style={{ fontSize: '0.83rem', color: 'var(--muted)', marginBottom: 14 }}>
              No matched replies yet. Click <strong>Check Replies</strong> to scan your inbox.
            </div>
          ) : (
            <div style={{ display: 'grid', gap: 8, marginBottom: 14 }}>
              {recentReplies.map((r) => (
                <div key={r.id} className="rec-row" style={{ cursor: 'pointer' }} onClick={() => onOpenJob(r.id)}>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 600, fontSize: '0.85rem' }}>{r.company} — {r.reply_subject || r.title}</div>
                    <div style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>{r.reply_from} · {r.replied_at}</div>
                  </div>
                  <span className={`pill ${r.status === 'bounced' ? 'bounce' : 'high'}`}>{r.status}</span>
                </div>
              ))}
            </div>
          )}

          <h4 style={{ margin: '0 0 6px', fontSize: '0.85rem', color: 'var(--muted)' }}>
            Autopilot Log Tail {ap.next_run ? `(Next run: ${ap.next_run})` : ''}
          </h4>
          <div className="ap-term" style={{ maxHeight: 150 }}>
            {(ap.recent_logs || []).length ? ap.recent_logs.join('\n') : 'Autopilot idle — click Start Autopilot or Run 1 Cycle above.'}
          </div>
        </div>

        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
              <Clock size={17} /> Global HR Timezone Radar
            </h3>
            <span className="pill">{radar.filter((h) => h.is_morning).length} Morning Prime</span>
          </div>
          <p style={{ margin: '0 0 12px', fontSize: '0.82rem', color: 'var(--muted)' }}>
            Live HR hours & regional workweeks (Sun–Thu in Saudi/Qatar/Kuwait/Oman · 6-Day Sat firms tracked separately from 5-day MNCs).
          </p>
          <div className="grid-2">
            {radar.map((hub) => (
              <div key={hub.title} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 9, padding: 10 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                  <strong style={{ fontSize: '0.84rem' }}>{hub.title}</strong>
                  <span className={`pill ${hub.window === 'morning' ? 'high' : (hub.window === 'business' || hub.window === 'saturday_open') ? 'mid' : ''}`}>
                    {hub.badge}
                  </span>
                </div>
                <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 4 }}>
                  {hub.local_time} · {hub.workweek_rule || 'Sat–Sun Wknd'}
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>
    </div>
  )
}
