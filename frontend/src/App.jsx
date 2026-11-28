import React, { useEffect, useState } from 'react'
import {
  Activity, Briefcase, FileCheck2, Kanban, LayoutDashboard, LogOut, Moon, Rocket, Settings, Sun, UserCheck,
} from 'lucide-react'
import { apiFetch } from './api'
import AuthPage from './components/AuthPage'
import OnboardingModal from './components/OnboardingModal'
import DashboardTab from './components/DashboardTab'
import JobsTab from './components/JobsTab'
import PipelineTab from './components/PipelineTab'
import AutopilotTab from './components/AutopilotTab'
import AtsTab from './components/AtsTab'
import ProfileTab from './components/ProfileTab'
import SettingsTab from './components/SettingsTab'

export default function App() {
  const [user, setUser] = useState(null)
  const [authChecked, setAuthChecked] = useState(false)
  const [tab, setTab] = useState('dashboard')
  const [jobIntent, setJobIntent] = useState({ jobId: null, statusFilter: null })
  const [atsScore, setAtsScore] = useState(null)
  const [light, setLight] = useState(() => localStorage.getItem('jobpilot_theme') === 'light')
  const [banner, setBanner] = useState(null)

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
    await Promise.all([loadProfile(), loadJobs()])
  }

  useEffect(() => {
    apiFetch('/api/auth/me')
      .then((res) => {
        setUser(res.user)
        return loadAll()
      })
      .catch(() => setUser(null))
      .finally(() => setAuthChecked(true))
  }, [])

  async function handleAuthSuccess(authedUser) {
    setUser(authedUser)
    await loadAll()
  }

  async function handleLogout() {
    await apiFetch('/api/auth/logout', { method: 'POST' })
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
    return <AuthPage onAuthSuccess={handleAuthSuccess} />
  }

  const stats = jobsData.stats || {}
  const showOnboarding = profile && !profile.onboarding_completed
  const smtpReady = Boolean(
    (profile?.apply?.smtp_user || profile?.contact_email) && profile?.keys?.smtp_password_set
  ) || Boolean(stats.smtp_ready)
  const hasResume = Boolean((profile?.resume_text || '').trim()) || Boolean(stats.has_resume)
  const skillsCount = profile?.all_skills?.length ?? stats.skills_count ?? 0
  const aiMode = profile?.keys?.gemini_key_set
    ? 'Gemini API'
    : (profile?.keys?.anthropic_key_set ? 'Claude API' : (stats.ai_mode || 'Smart Resume+JD'))

  const navItems = [
    { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { id: 'jobs', label: 'Jobs & Outreach', icon: Briefcase, badge: stats.new ?? 0 },
    { id: 'pipeline', label: 'Pipeline', icon: Kanban, badge: stats.applied_total ?? 0 },
    { id: 'autopilot', label: 'Autopilot & Radar', icon: Activity, badge: stats.autopilot_running ? 'ON' : 'OFF' },
    { id: 'ats', label: 'Resume ATS Check', icon: FileCheck2, badge: atsScore !== null ? `${atsScore}%` : 'Check' },
    { id: 'profile', label: 'Profile & Resume', icon: UserCheck, badge: skillsCount },
    { id: 'settings', label: 'Settings & Keys', icon: Settings },
  ]

  function openJobFromDashboard(jobId) {
    setJobIntent({ jobId, statusFilter: null })
    setTab('jobs')
  }

  function openStatusFromDashboard(statusFilter) {
    setJobIntent({ jobId: null, statusFilter })
    setTab('jobs')
  }

  return (
    <div className="shell">
      {showOnboarding && (
        <OnboardingModal
          profile={profile}
          onNotify={notify}
          onComplete={async () => {
            await loadAll()
            notify('Workspace personalized! Click "Quick Match" or "Find Live Jobs" to begin.', 'ok')
          }}
        />
      )}

      <aside>
        <div className="logo">
          <h1><Rocket size={20} color="#818cf8" /> PingHR</h1>
          <p>Smart HR Outreach &amp; Career Suite</p>
        </div>

        <nav>
          {navItems.map((item) => {
            const Icon = item.icon
            return (
              <button
                key={item.id}
                type="button"
                className={`nav-btn ${tab === item.id ? 'active' : ''}`}
                onClick={() => setTab(item.id)}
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
            onClick={() => setTab('settings')}
            title="Configure SMTP in Settings & Keys"
          >
            <span className={`dot ${smtpReady ? 'on' : 'off'}`} />
            SMTP: {smtpReady ? 'Ready' : 'Not configured'}
          </div>
          <div
            style={{ cursor: 'pointer' }}
            onClick={() => setTab('profile')}
            title="Manage Resume & Skills"
          >
            <span className={`dot ${hasResume ? 'on' : 'off'}`} />
            Resume: {hasResume ? `${skillsCount} skills` : 'Upload needed'}
          </div>
          <div>AI Mode: <strong>{aiMode}</strong></div>

          <div className="user-chip">
            <div style={{ minWidth: 0 }}>
              <div style={{ fontWeight: 700, color: 'var(--text)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                {user.full_name}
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
        <div className="topbar">
          <div>
            <h2>{navItems.find((i) => i.id === tab)?.label}</h2>
            <div className="summary-strip">
              <span>Queue: <strong>{stats.new ?? 0}</strong></span>
              <span>Applied: <strong>{stats.applied_total ?? 0}</strong></span>
              <span>Today: <strong>{stats.applied_today ?? 0}/{profile?.apply?.max_per_day ?? stats.max_per_day ?? 25}</strong></span>
              <span>Replies: <strong>{stats.replied ?? 0}</strong></span>
              <span>Interviews: <strong>{stats.interview ?? 0}</strong></span>
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn" onClick={() => setLight((v) => !v)}>
              {light ? <Moon size={15} /> : <Sun size={15} />}
              {light ? 'Dark' : 'Light'}
            </button>
          </div>
        </div>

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
            onOpenJob={openJobFromDashboard}
            onOpenStatus={openStatusFromDashboard}
          />
        )}
        {tab === 'jobs' && (
          <JobsTab
            jobs={jobsData.jobs}
            regions={jobsData.regions}
            roles={jobsData.roles}
            onReload={loadJobs}
            onNotify={notify}
            initialJobId={jobIntent.jobId}
            initialStatusFilter={jobIntent.statusFilter}
            onConsumeIntent={() => setJobIntent({ jobId: null, statusFilter: null })}
          />
        )}
        {tab === 'pipeline' && (
          <PipelineTab jobs={jobsData.jobs} onReload={loadJobs} onNotify={notify} />
        )}
        {tab === 'autopilot' && (
          <AutopilotTab
            regions={jobsData.regions}
            roles={jobsData.roles}
            onReloadJobs={loadJobs}
            onNotify={notify}
          />
        )}
        {tab === 'ats' && (
          <AtsTab
            profile={profile}
            jobs={jobsData.jobs}
            onReloadAll={loadAll}
            onNotify={notify}
            onScoreChange={setAtsScore}
          />
        )}
        {tab === 'profile' && (
          <ProfileTab
            profile={profile}
            onReloadProfile={loadProfile}
            onReloadJobs={loadJobs}
            onNotify={notify}
          />
        )}
        {tab === 'settings' && (
          <SettingsTab
            profile={profile}
            onReloadProfile={loadProfile}
            onReloadJobs={loadJobs}
            onNotify={notify}
          />
        )}
      </main>
    </div>
  )
}
