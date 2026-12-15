import React, { useEffect, useRef, useState } from 'react'
import {
  Activity, Crown, ExternalLink, FileCheck2, FilePenLine, HelpCircle, Kanban, LayoutDashboard, LogOut, Menu, MessageSquareHeart, Moon, Settings, Sun, UserCheck, X, Zap,
} from 'lucide-react'
import { apiFetch, wakeRenderBackend } from './api'
import AuthPage from './components/AuthPage'
import AdminPage from './components/AdminPage'
import PingHRLogo from './components/PingHRLogo'
import OnboardingModal from './components/OnboardingModal'
import DashboardTab from './components/DashboardTab'
import JobsTab from './components/JobsTab'
import PipelineTab from './components/PipelineTab'
import AutopilotTab from './components/AutopilotTab'
import AtsTab from './components/AtsTab'
import ResumeEditorTab from './components/ResumeEditorTab'
import FeedbackTab from './components/FeedbackTab'
import ProfileTab from './components/ProfileTab'
import SettingsTab from './components/SettingsTab'

export default function App() {
  if (typeof window !== 'undefined' && window.location.pathname.startsWith('/admin')) {
    return <AdminPage />
  }

  const [user, setUser] = useState(null)
  const [authChecked, setAuthChecked] = useState(false)
  const [tab, setTab] = useState('dashboard')
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const [jobIntent, setJobIntent] = useState({ jobId: null, statusFilter: null })
  const [editorFixIntent, setEditorFixIntent] = useState('')
  const [feedbackCatIntent, setFeedbackCatIntent] = useState(null)
  const [atsFileScore, setAtsFileScore] = useState(null)
  const [editorScore, setEditorScore] = useState(null)
  const seededScoresRef = useRef(false)
  const [light, setLight] = useState(() => localStorage.getItem('jobpilot_theme') === 'light')
  const [banner, setBanner] = useState(null)
  const [guideOpen, setGuideOpen] = useState(false)
  const [guideStep, setGuideStep] = useState(1)

  const [profile, setProfile] = useState(null)
  const [jobsData, setJobsData] = useState({ jobs: [], stats: {}, regions: [], roles: [] })

  useEffect(() => {
    document.body.classList.toggle('light', light)
    localStorage.setItem('jobpilot_theme', light ? 'light' : 'dark')
  }, [light])

  function notify(msg, type = 'ok') {
    setBanner({ msg, type })
    setTimeout(() => setBanner((cur) => (cur?.msg === msg ? null : cur)), 6000)
  }

  async function loadProfile() {
    const p = await apiFetch('/api/profile')
    setProfile(p)
    return p
  }

  async function loadJobs() {
    const d = await apiFetch('/api/jobs')
    setJobsData(d)
    return d
  }

  async function loadAll() {
    const [p] = await Promise.all([loadProfile(), loadJobs()])
    if (!seededScoresRef.current && (p?.resume_text || '').trim()) {
      seededScoresRef.current = true
      const fd = new FormData()
      fd.append('include_ai', 'false')
      apiFetch('/api/ats/analyze', { method: 'POST', body: fd })
        .then((res) => {
          if (res?.report?.overall_score !== undefined) setAtsFileScore(res.report.overall_score)
        })
        .catch(() => {})
      apiFetch('/api/resume/draft')
        .then((res) => {
          if (res?.ats?.overall_score !== undefined) setEditorScore(res.ats.overall_score)
        })
        .catch(() => {})
    }
  }

  const lastRefreshRef = useRef(0)

  async function refreshJobsQuiet() {
    const now = Date.now()
    if (now - lastRefreshRef.current < 1500) return
    lastRefreshRef.current = now
    try {
      await loadJobs()
    } catch {
      // ignore transient background poll errors
    }
  }

  useEffect(() => {
    wakeRenderBackend(35000)
    apiFetch('/api/auth/me')
      .then((res) => {
        setUser(res.user)
        window.postMessage({ type: 'PINGHR_SET_USER', userId: res.user?.id ?? null }, '*')
        return loadAll()
      })
      .catch(() => setUser(null))
      .finally(() => setAuthChecked(true))
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const params = new URLSearchParams(window.location.search)
    const connected = params.get('gmail_connected')
    const oauthErr = params.get('gmail_error')
    const emailParam = params.get('email')
    if (connected === '1' || oauthErr) {
      if (connected === '1') {
        notify(`Gmail connected (${emailParam || 'your Google account'})!`, 'ok')
        loadAll().catch(() => {})
      } else if (oauthErr) {
        notify(oauthErr, 'err')
      }
      params.delete('gmail_connected')
      params.delete('gmail_error')
      params.delete('email')
      const cleanQs = params.toString()
      window.history.replaceState({}, '', window.location.pathname + (cleanQs ? `?${cleanQs}` : ''))
    }

    const onOAuthMsg = (event) => {
      if (event.origin !== window.location.origin) return
      const d = event.data
      if (d && d.type === 'pinghr_gmail_oauth') {
        if (d.ok) {
          notify(`Gmail connected (${d.email || 'your Google account'})!`, 'ok')
          loadAll().catch(() => {})
        } else if (d.error) {
          notify(d.error, 'err')
        }
      }
    }
    window.addEventListener('message', onOAuthMsg)
    return () => window.removeEventListener('message', onOAuthMsg)
  }, [])

  const autopilotRunning = Boolean(jobsData?.stats?.autopilot_running)
  const imapReady = Boolean(
    profile?.keys?.gmail_oauth_set ||
    ((profile?.apply?.smtp_user || profile?.contact_email) && profile?.keys?.smtp_password_set)
  )
  const appliedTotal = Number(jobsData?.stats?.applied_total ?? 0)
  const bouncedTotal = Number(jobsData?.stats?.bounced ?? 0)
  const prevAppliedRef = useRef(0)
  const watchUnsupportedRef = useRef(false)

  async function checkInboxIncrementalQuiet() {
    if (!imapReady || watchUnsupportedRef.current || document.visibilityState !== 'visible') return
    try {
      const res = await apiFetch('/api/outreach/watch-replies', { method: 'POST' })
      if (res && !res.skipped && !res.throttled && (res.new_replies > 0 || res.bounces > 0 || res.matched > 0)) {
        await refreshJobsQuiet()
        if (res.new_replies > 0 || res.bounces > 0) {
          const first = (res.matches || [])[0]
          const summary = first?.next_action
            ? `${first.company}: ${first.next_action}`
            : `Analyzed ${res.new_replies || 0} new reply(ies), ${res.bounces || 0} bounce(s).`
          notify(summary, res.bounces > 0 && !res.new_replies ? 'warn' : 'ok')
        }
      }
    } catch (e) {
      if (e?.status === 404 || e?.status === 405) {
        watchUnsupportedRef.current = true
      }
      // ignore transient background reply watch errors
    }
  }

  useEffect(() => {
    if (!user) return
    const onVisible = () => {
      if (document.visibilityState === 'visible') refreshJobsQuiet()
    }
    window.addEventListener('focus', onVisible)
    document.addEventListener('visibilitychange', onVisible)

    let timer = null
    if (autopilotRunning) {
      timer = setInterval(() => {
        if (document.visibilityState === 'visible') refreshJobsQuiet()
      }, 8000)
    }
    return () => {
      window.removeEventListener('focus', onVisible)
      document.removeEventListener('visibilitychange', onVisible)
      if (timer) clearInterval(timer)
    }
  }, [Boolean(user), autopilotRunning])

  useEffect(() => {
    if (!user || !imapReady || (appliedTotal === 0 && bouncedTotal === 0)) return
    let postSendTimer = null
    if (appliedTotal > prevAppliedRef.current && prevAppliedRef.current > 0) {
      postSendTimer = setTimeout(() => {
        checkInboxIncrementalQuiet()
      }, 15000)
    }
    prevAppliedRef.current = appliedTotal
    const watchTimer = setInterval(() => {
      checkInboxIncrementalQuiet()
    }, 25000)
    return () => {
      if (postSendTimer) clearTimeout(postSendTimer)
      clearInterval(watchTimer)
    }
  }, [Boolean(user), imapReady, appliedTotal, bouncedTotal])

  async function handleAuthSuccess(authedUser) {
    setTab('dashboard')
    setGuideOpen(false)
    setGuideStep(1)
    setJobIntent({ jobId: null, statusFilter: null })
    setFeedbackCatIntent(null)
    setBanner(null)
    window.postMessage({ type: 'PINGHR_SET_USER', userId: authedUser?.id ?? null }, '*')
    setUser(authedUser)
    await loadAll()
  }

  async function handleLogout() {
    setMobileMenuOpen(false)
    window.postMessage({ type: 'PINGHR_CLEAR_KIT' }, '*')
    await apiFetch('/api/auth/logout', { method: 'POST' })
    seededScoresRef.current = false
    setAtsFileScore(null)
    setEditorScore(null)
    setTab('dashboard')
    setGuideOpen(false)
    setGuideStep(1)
    setJobIntent({ jobId: null, statusFilter: null })
    setFeedbackCatIntent(null)
    setBanner(null)
    setUser(null)
    setProfile(null)
    setJobsData({ jobs: [], stats: {}, regions: [], roles: [] })
  }

  if (!authChecked) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--muted)' }}>
        Loading PingHR...
      </div>
    )
  }

  if (!user) {
    return <AuthPage onAuthSuccess={handleAuthSuccess} light={light} onToggleTheme={() => setLight((v) => !v)} />
  }

  const stats = jobsData.stats || {}
  const showOnboarding = profile && !profile.onboarding_completed
  const smtpReady = Boolean(
    profile?.keys?.gmail_oauth_set ||
    profile?.keys?.gmail_bridge_set ||
    ((profile?.apply?.smtp_user || profile?.contact_email) && (
      profile?.keys?.smtp_password_set ||
      profile?.keys?.brevo_key_set ||
      profile?.keys?.resend_key_set
    ))
  ) || Boolean(stats.smtp_ready)
  const emailPref = profile?.apply?.email_provider || 'auto'
  const hasSenderAddr = Boolean(profile?.apply?.smtp_user || profile?.contact_email)
  const hasOAuth = Boolean(profile?.keys?.gmail_oauth_set)
  const hasBridge = Boolean(profile?.keys?.gmail_bridge_set)
  const hasBrevo = Boolean(hasSenderAddr && profile?.keys?.brevo_key_set)
  const hasResend = Boolean(hasSenderAddr && profile?.keys?.resend_key_set)
  const hasDirectSmtp = Boolean(hasSenderAddr && profile?.keys?.smtp_password_set)
  const isCloudHost = typeof window !== 'undefined' && (
    window.location.hostname.endsWith('.vercel.app') || window.location.hostname.endsWith('.onrender.com')
  )
  let emailStatusLabel = 'Not configured'
  let emailDotOn = smtpReady
  if (emailPref === 'gmail_oauth' || (emailPref === 'auto' && hasOAuth)) {
    emailStatusLabel = hasOAuth ? 'Gmail OAuth' : 'Connect Gmail'
    emailDotOn = hasOAuth
  } else if (emailPref === 'gmail_bridge' || (emailPref === 'auto' && hasBridge)) {
    emailStatusLabel = hasBridge ? 'Gmail HTTPS' : 'Needs Script URL'
    emailDotOn = hasBridge
  } else if (emailPref === 'brevo' || (emailPref === 'auto' && hasBrevo)) {
    emailStatusLabel = hasBrevo ? 'Brevo HTTPS' : 'Needs Brevo Key'
    emailDotOn = hasBrevo
  } else if (emailPref === 'resend' || (emailPref === 'auto' && hasResend)) {
    emailStatusLabel = hasResend ? 'Resend HTTPS' : 'Needs Resend Key'
    emailDotOn = hasResend
  } else if (emailPref === 'smtp' || hasDirectSmtp) {
    emailStatusLabel = hasDirectSmtp
      ? (isCloudHost ? 'SMTP (Add HTTPS)' : 'Direct SMTP')
      : 'Needs App Password'
    emailDotOn = hasDirectSmtp && !isCloudHost
  } else if (smtpReady) {
    emailStatusLabel = 'Ready'
  }
  const hasResume = Boolean((profile?.resume_text || '').trim()) || Boolean(stats.has_resume)
  const skillsCount = profile?.all_skills?.length ?? stats.skills_count ?? 0
  const isPremium = Boolean(user?.is_premium || stats.is_premium)
  const effectiveMaxPerDay = isPremium
    ? (profile?.apply?.max_per_day ?? stats.max_per_day ?? 25)
    : Math.min(5, profile?.apply?.max_per_day ?? stats.max_per_day ?? 5)

  const aiMode = isPremium
    ? (profile?.keys?.gemini_key_set ? 'Gemini API' : (profile?.keys?.anthropic_key_set ? 'Claude API' : (stats.ai_mode || 'Smart Resume+JD')))
    : 'Smart Resume+JD'

  const actionCounts = stats.action_counts || {}
  const autoApplyCount = actionCounts.auto_apply_queue ?? ((actionCounts.email_ready ?? 0) + (actionCounts.needs_probe ?? 0))
  const manualApplyCount = actionCounts.manual_apply_queue ?? (actionCounts.auto_fill_ready ?? 0)

  const navItems = [
    { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { id: 'auto_apply', label: 'Auto Apply Jobs', icon: Zap, badge: autoApplyCount },
    { id: 'manual_apply', label: 'Manual Apply Jobs', icon: ExternalLink, badge: manualApplyCount },
    { id: 'pipeline', label: 'Pipeline', icon: Kanban, badge: stats.applied_total ?? 0 },
    { id: 'autopilot', label: 'Autopilot & Radar', icon: Activity, badge: isPremium ? (stats.autopilot_running ? 'ON' : 'OFF') : 'PRO' },
    { id: 'ats', label: 'Resume ATS Check', icon: FileCheck2, badge: atsFileScore !== null ? `${atsFileScore}%` : 'Check' },
    { id: 'resume_editor', label: 'Resume Editor', icon: FilePenLine, badge: editorScore !== null ? `${editorScore}%` : 'Edit' },
    { id: 'feedback', label: 'Feedback', icon: MessageSquareHeart },
    { id: 'profile', label: 'Profile & Resume', icon: UserCheck, badge: skillsCount },
    { id: 'settings', label: 'Settings & Keys', icon: Settings },
  ]

  function selectTab(nextTab) {
    setTab(nextTab)
    setMobileMenuOpen(false)
    refreshJobsQuiet()
  }

  function openSetupGuide(stepNum = 1) {
    setGuideStep(stepNum)
    setGuideOpen(true)
    setMobileMenuOpen(false)
  }

  function requestPremium() {
    setFeedbackCatIntent('premium_request')
    selectTab('feedback')
  }

  function openJobFromDashboard(jobId) {
    const target = jobsData.jobs.find((j) => j.id === jobId)
    const isManual = target && target.status === 'new' && (
      target.action_bucket === 'auto_fill_ready' || target.action_bucket === 'unreachable' || target.moved_from_failure
    )
    setJobIntent({ jobId, statusFilter: null })
    selectTab(isManual ? 'manual_apply' : 'auto_apply')
  }

  function openStatusFromDashboard(statusFilter) {
    const isManualFilter = ['captcha', 'auto_fill_ready', 'manual_ready', 'manual_all_links', 'linkedin', 'external_ats', 'unreachable'].includes(statusFilter)
    setJobIntent({ jobId: null, statusFilter })
    selectTab(isManualFilter ? 'manual_apply' : 'auto_apply')
  }

  const mobileNavTabs = [
    { id: 'dashboard', label: 'Home', icon: LayoutDashboard },
    { id: 'auto_apply', label: 'Auto', icon: Zap, badge: autoApplyCount },
    { id: 'manual_apply', label: 'Manual', icon: ExternalLink, badge: manualApplyCount },
    { id: 'pipeline', label: 'Pipeline', icon: Kanban, badge: stats.applied_total ?? 0 },
  ]
  const isMoreTab = !mobileNavTabs.some((t) => t.id === tab)

  return (
    <div className="shell">
      {(showOnboarding || guideOpen) && (
        <OnboardingModal
          profile={profile}
          initialStep={guideOpen ? guideStep : 1}
          isReopened={Boolean(guideOpen && !showOnboarding)}
          onClose={() => setGuideOpen(false)}
          onNavigateTab={selectTab}
          onNotify={notify}
          onComplete={async () => {
            await loadAll()
            notify('Setup saved & workspace refreshed!', 'ok')
          }}
        />
      )}

      {mobileMenuOpen && (
        <div
          className="mobile-backdrop"
          onClick={() => setMobileMenuOpen(false)}
          aria-hidden="true"
        />
      )}

      <aside className={mobileMenuOpen ? 'open' : ''}>
        <div className="logo">
          <PingHRLogo size={36} wordmarkSize="1.3rem" subtitle="Direct HR Outreach & Career Suite" />
          <button
            type="button"
            className="btn sm mobile-close-btn"
            onClick={() => setMobileMenuOpen(false)}
            aria-label="Close menu"
          >
            <X size={16} />
          </button>
        </div>

        <nav>
          {navItems.map((item) => {
            const Icon = item.icon
            return (
              <button
                key={item.id}
                type="button"
                className={`nav-btn ${tab === item.id ? 'active' : ''}`}
                onClick={() => selectTab(item.id)}
              >
                <span className="nav-btn-left">
                  <Icon size={16} />
                  {item.label}
                </span>
                {item.badge !== undefined && <span className="nav-badge">{item.badge}</span>}
              </button>
            )
          })}
        </nav>

        <div className="side-status">
          <div
            style={{ cursor: 'pointer' }}
            onClick={() => selectTab('settings')}
            title="Configure Email Delivery (Gmail Apps Script / Brevo / SMTP) in Settings & Keys"
          >
            <span className={`dot ${emailDotOn ? 'on' : 'off'}`} />
            Email: {emailStatusLabel}
          </div>
          <div
            style={{ cursor: 'pointer' }}
            onClick={() => selectTab('profile')}
            title="Manage Resume & Skills"
          >
            <span className={`dot ${hasResume ? 'on' : 'off'}`} />
            Resume: {hasResume ? `${skillsCount} skills` : 'Upload needed'}
          </div>
          <div>AI Mode: <strong>{aiMode}</strong></div>

          <div className="user-chip">
            <div style={{ minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <span style={{ fontWeight: 700, color: 'var(--text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {user.full_name}
                </span>
                <span
                  className={`pill ${isPremium ? 'pro' : ''}`}
                  style={{ cursor: isPremium ? 'default' : 'pointer', padding: '1px 6px', fontSize: '0.68rem' }}
                  onClick={() => { if (!isPremium) requestPremium() }}
                  title={isPremium ? 'Premium Member' : 'Free Plan — Click to request Premium'}
                >
                  {isPremium ? <><Crown size={10} /> PRO</> : 'FREE'}
                </span>
              </div>
              <div style={{ fontSize: '0.72rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {user.email}
              </div>
            </div>
            <button type="button" className="btn sm" onClick={handleLogout} title="Sign Out">
              <LogOut size={13} />
            </button>
          </div>
        </div>
      </aside>

      <main>
        <header className="topbar app-header">
          <div className="app-header-left">
            <button
              type="button"
              className="btn sm mobile-menu-btn"
              onClick={() => setMobileMenuOpen(true)}
              aria-label="Open menu"
            >
              <Menu size={17} />
            </button>
            <div className="mobile-brand">
              <PingHRLogo size={26} wordmarkSize="1.05rem" />
            </div>
            <div className="app-header-title-wrap">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <h2>{navItems.find((i) => i.id === tab)?.label}</h2>
                {stats.autopilot_running && (
                  <span className="pill high"><span className="dot on" style={{ marginRight: 2 }} />Autopilot Live</span>
                )}
              </div>
              <div className="summary-strip">
                <span>Queue: <strong>{stats.new ?? 0}</strong></span>
                <span>Applied: <strong>{stats.applied_total ?? 0}</strong></span>
                <span>Today: <strong>{stats.applied_today ?? 0}/{effectiveMaxPerDay}</strong></span>
                <span>Replies: <strong>{stats.replied ?? 0}</strong></span>
                <span>Interviews: <strong>{stats.interview ?? 0}</strong></span>
              </div>
            </div>
          </div>
          <div className="app-header-actions">
            <button
              type="button"
              className="btn sm"
              onClick={() => openSetupGuide(1)}
              title="Open 5-step Guided Setup & How PingHR Works"
            >
              <HelpCircle size={15} />
              <span className="theme-label">Setup Guide</span>
            </button>
            {isPremium ? (
              <span className="pill pro" style={{ padding: '5px 10px', fontSize: '0.76rem' }}>
                <Crown size={13} /> PRO Active
              </span>
            ) : (
              <button type="button" className="btn sm amber" onClick={requestPremium}>
                <Crown size={13} /> Upgrade to Pro
              </button>
            )}
            <button type="button" className="btn sm" onClick={() => setLight((v) => !v)} aria-label="Toggle theme">
              {light ? <Moon size={15} /> : <Sun size={15} />}
              <span className="theme-label">{light ? 'Dark' : 'Light'}</span>
            </button>
          </div>
        </header>

        {banner && (
          <div className={`banner ${banner.type}`}>
            <span>{banner.msg}</span>
            <button type="button" className="btn sm" onClick={() => setBanner(null)}>×</button>
          </div>
        )}

        {tab === 'dashboard' && (
          <DashboardTab
            user={user}
            profile={profile}
            jobs={jobsData.jobs}
            stats={stats}
            onReloadAll={loadAll}
            onNotify={notify}
            onNavigateTab={setTab}
            onOpenSetupGuide={openSetupGuide}
            onOpenJob={openJobFromDashboard}
            onOpenStatus={openStatusFromDashboard}
          />
        )}
        {tab === 'auto_apply' && (
          <JobsTab
            key="auto-apply"
            mode="auto"
            jobs={jobsData.jobs}
            regions={jobsData.regions}
            roles={jobsData.roles}
            stats={stats}
            isPremium={isPremium}
            onRequestPremium={requestPremium}
            onReload={loadJobs}
            onNavigateTab={setTab}
            onNotify={notify}
            initialJobId={jobIntent.jobId}
            initialStatusFilter={jobIntent.statusFilter}
            onConsumeIntent={() => setJobIntent({ jobId: null, statusFilter: null })}
          />
        )}
        {tab === 'manual_apply' && (
          <JobsTab
            key="manual-apply"
            mode="manual"
            jobs={jobsData.jobs}
            regions={jobsData.regions}
            roles={jobsData.roles}
            stats={stats}
            isPremium={isPremium}
            onRequestPremium={requestPremium}
            onReload={loadJobs}
            onNavigateTab={setTab}
            onNotify={notify}
            initialJobId={jobIntent.jobId}
            initialStatusFilter={jobIntent.statusFilter}
            onConsumeIntent={() => setJobIntent({ jobId: null, statusFilter: null })}
          />
        )}
        {tab === 'pipeline' && (
          <PipelineTab jobs={jobsData.jobs} stats={stats} onReload={loadJobs} onNotify={notify} onOpenJob={openJobFromDashboard} />
        )}
        {tab === 'autopilot' && (
          <AutopilotTab
            regions={jobsData.regions}
            roles={jobsData.roles}
            isPremium={isPremium}
            onRequestPremium={requestPremium}
            onReloadJobs={loadJobs}
            onNotify={notify}
          />
        )}
        {tab === 'ats' && (
          <AtsTab
            profile={profile}
            jobs={jobsData.jobs}
            isPremium={isPremium}
            onRequestPremium={requestPremium}
            onReloadAll={loadAll}
            onNotify={notify}
            onScoreChange={setAtsFileScore}
            onFixInEditor={(fixId) => {
              setEditorFixIntent(fixId || 'all')
              setTab('resume_editor')
            }}
          />
        )}
        {tab === 'resume_editor' && (
          <ResumeEditorTab
            profile={profile}
            jobs={jobsData.jobs}
            onReloadAll={loadAll}
            onNotify={notify}
            onScoreChange={setEditorScore}
            onPublishedScore={(s) => {
              setEditorScore(s)
              if (s !== null && s !== undefined) setAtsFileScore(s)
            }}
            initialFixId={editorFixIntent}
            onConsumeFixIntent={() => setEditorFixIntent('')}
          />
        )}
        {tab === 'feedback' && (
          <FeedbackTab
            user={user}
            initialCategory={feedbackCatIntent}
            onConsumeCategory={() => setFeedbackCatIntent(null)}
            onNotify={notify}
          />
        )}
        {tab === 'profile' && (
          <ProfileTab
            profile={profile}
            onReloadProfile={loadProfile}
            onReloadJobs={loadJobs}
            onNotify={notify}
            onOpenResumeEditor={() => setTab('resume_editor')}
          />
        )}
        {tab === 'settings' && (
          <SettingsTab
            profile={profile}
            isPremium={isPremium}
            onRequestPremium={requestPremium}
            onReloadProfile={loadProfile}
            onReloadJobs={loadJobs}
            onNotify={notify}
          />
        )}
      </main>

      <nav className="mobile-bottom-nav" aria-label="Quick navigation">
        {mobileNavTabs.map((item) => {
          const Icon = item.icon
          const active = tab === item.id && !mobileMenuOpen
          return (
            <button
              key={item.id}
              type="button"
              className={`mobile-tab-btn ${active ? 'active' : ''}`}
              onClick={() => selectTab(item.id)}
            >
              <span className="mobile-tab-icon">
                <Icon size={18} />
                {item.badge !== undefined && Number(item.badge) > 0 && (
                  <span className="mobile-tab-badge">
                    {Number(item.badge) > 99 ? '99+' : item.badge}
                  </span>
                )}
              </span>
              <span>{item.label}</span>
            </button>
          )
        })}
        <button
          type="button"
          className={`mobile-tab-btn ${(mobileMenuOpen || isMoreTab) ? 'active' : ''}`}
          onClick={() => setMobileMenuOpen((v) => !v)}
        >
          <span className="mobile-tab-icon">
            <Menu size={18} />
          </span>
          <span>Menu</span>
        </button>
      </nav>
    </div>
  )
}
