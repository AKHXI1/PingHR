import React, { useState } from 'react'
import {
  Activity, Briefcase, CheckCircle2, Crown, FileCheck2, Globe, Lock, Mail, Moon, ShieldCheck, Sparkles, Sun, User,
} from 'lucide-react'
import { apiFetch } from '../api'
import PingHRLogo from './PingHRLogo'

export default function AuthPage({ onAuthSuccess, light = false, onToggleTheme }) {
  const [mode, setMode] = useState('login')
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  function jumpToAuth(nextMode) {
    setMode(nextMode)
    setError('')
    const el = document.getElementById('auth-panel')
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  async function handleSubmit(e) {
    e.preventDefault()
    setError('')
    setLoading(true)
    try {
      const endpoint = mode === 'login' ? '/api/auth/login' : '/api/auth/register'
      const body = mode === 'login' ? { email, password } : { full_name: fullName, email, password }
      const data = await apiFetch(endpoint, { method: 'POST', body })
      onAuthSuccess(data.user)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="landing-page">
      <header className="site-nav">
        <div className="site-nav-inner">
          <a href="#top" style={{ textDecoration: 'none' }}>
            <PingHRLogo size={34} wordmarkSize="1.3rem" tag="CAREER SUITE" />
          </a>

          <nav className="site-nav-links">
            <a href="#features">Features</a>
            <a href="#plans">Free vs Pro</a>
            <a href="/admin">Admin</a>
          </nav>

          <div className="site-nav-actions">
            {onToggleTheme && (
              <button type="button" className="btn sm" onClick={onToggleTheme} title="Toggle Dark / Light Theme">
                {light ? <Moon size={14} /> : <Sun size={14} />}
                <span>{light ? 'Dark' : 'Light'}</span>
              </button>
            )}
            <button type="button" className="btn sm" onClick={() => jumpToAuth('login')}>Sign In</button>
            <button type="button" className="btn sm primary" onClick={() => jumpToAuth('register')}>Get Started Free</button>
          </div>
        </div>
      </header>

      <div id="top" className="auth-wrap">
        <section className="auth-hero">
          <span className="hero-badge">
            <Sparkles size={13} /> Direct HR Email Outreach · Live Reply Tracking · Smart Workweek Radar
          </span>
          <h1 className="hero-title">
            Land interviews faster with <span>MX-verified</span> direct HR outreach.
          </h1>
          <p>
            Upload your resume, sync your GitHub, score live MNC &amp; tech-park openings against your exact skills,
            and ping HR directly during local morning business hours across India, GCC, Europe, UK, US &amp; APAC.
          </p>

          <div className="chip-grid" style={{ maxWidth: 560 }}>
            <span className="pill high"><ShieldCheck size={12} /> DNS MX Guard</span>
            <span className="pill mid"><Globe size={12} /> GCC Fri–Sat &amp; 6-Day Radar</span>
            <span className="pill"><FileCheck2 size={12} /> Built-in ATS Checker</span>
            <span className="pill"><Activity size={12} /> 24/7 Per-User Autopilot</span>
          </div>

          <div className="feature-list">
            <div className="feature-item">
              <strong><Briefcase size={15} style={{ verticalAlign: 'text-bottom', marginRight: 6 }} />20+ Live Job &amp; MNC Sources</strong>
              <span>Matches Workday, Greenhouse, Lever, Ashby, SmartRecruiters, Infopark, Technopark &amp; global remote boards to your resume.</span>
            </div>
            <div className="feature-item">
              <strong><ShieldCheck size={15} style={{ verticalAlign: 'text-bottom', marginRight: 6 }} />Encrypted Personal SMTP &amp; AI Keys</strong>
              <span>Emails go out straight from your own inbox with bounce quarantine, reply detection, and per-account encrypted credentials.</span>
            </div>
          </div>
        </section>

        <section id="auth-panel" className="auth-card-col">
          <div className="auth-card">
            <div className="auth-tabs">
              <button
                type="button"
                className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
                onClick={() => { setMode('login'); setError('') }}
              >
                Sign In
              </button>
              <button
                type="button"
                className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
                onClick={() => { setMode('register'); setError('') }}
              >
                Create Account
              </button>
            </div>

            <h2 style={{ margin: '0 0 6px' }}>{mode === 'login' ? 'Welcome back' : 'Create your workspace'}</h2>
            <p style={{ margin: '0 0 18px', fontSize: '0.86rem', color: 'var(--muted)' }}>
              {mode === 'login'
                ? 'Sign in to access your job pipeline, drafts, and HR outreach radar.'
                : 'Start free in seconds — upload your resume and match live openings.'}
            </p>

            {error && <div className="banner err">{error}</div>}

            <form onSubmit={handleSubmit}>
              {mode === 'register' && (
                <div className="field">
                  <label className="field-label">Full Name</label>
                  <input
                    className="input"
                    type="text"
                    required
                    placeholder="Alex Rivera"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                  />
                </div>
              )}

              <div className="field">
                <label className="field-label"><Mail size={13} style={{ verticalAlign: 'middle', marginRight: 4 }} />Email Address</label>
                <input
                  className="input"
                  type="email"
                  required
                  placeholder="you@example.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>

              <div className="field">
                <label className="field-label"><Lock size={13} style={{ verticalAlign: 'middle', marginRight: 4 }} />Password</label>
                <input
                  className="input"
                  type="password"
                  required
                  minLength={mode === 'register' ? 6 : 1}
                  placeholder={mode === 'register' ? 'At least 6 characters' : 'Your password'}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </div>

              <button className="btn primary" style={{ width: '100%', padding: '10px 14px', marginTop: 6 }} disabled={loading}>
                <User size={16} />
                {loading ? 'Please wait...' : (mode === 'login' ? 'Sign In' : 'Create Free Account')}
              </button>
            </form>
          </div>
        </section>
      </div>

      <section id="features" className="landing-section">
        <div className="landing-section-head">
          <span className="dash-kicker">WHY CANDIDATES USE PINGHR</span>
          <h2>Everything from Resume ATS Check to Direct HR Follow-Up</h2>
        </div>
        <div className="grid-3">
          <div className="card">
            <h3 style={{ margin: '0 0 6px', fontSize: '1rem' }}>Resume ATS Checker</h3>
            <p style={{ margin: 0, fontSize: '0.86rem', color: 'var(--muted)' }}>
              Benchmark your PDF/DOCX/TXT resume against any JD for section completeness, action verbs, quantified impact, and missing keywords.
            </p>
          </div>
          <div className="card">
            <h3 style={{ margin: '0 0 6px', fontSize: '1rem' }}>GCC &amp; Global Workweek Radar</h3>
            <p style={{ margin: 0, fontSize: '0.86rem', color: 'var(--muted)' }}>
              Knows Sun–Thu in Saudi/Qatar/Kuwait/Oman vs Mon–Fri in UAE/West, holding 5-day MNCs on weekends while letting 6-day firms receive on Saturday.
            </p>
          </div>
          <div className="card">
            <h3 style={{ margin: '0 0 6px', fontSize: '1rem' }}>DNS MX &amp; Bounce Protection</h3>
            <p style={{ margin: 0, fontSize: '0.86rem', color: 'var(--muted)' }}>
              Audits recipient mail servers before dispatch, skips dead domains, deduplicates company domains, and tracks HR replies automatically.
            </p>
          </div>
        </div>
      </section>

      <section id="plans" className="landing-section" style={{ paddingTop: 10 }}>
        <div className="landing-section-head">
          <span className="dash-kicker">PLANS</span>
          <h2>Start Free, Upgrade When You Want Full Automation</h2>
        </div>
        <div className="plans-grid">
          <div className="card plan-card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h3 style={{ margin: 0 }}>Free Plan</h3>
              <span className="pill">Starter</span>
            </div>
            <p style={{ color: 'var(--muted)', fontSize: '0.86rem', margin: '8px 0 14px' }}>
              Great for focused manual outreach &amp; resume checks.
            </p>
            <ul className="plan-list">
              <li><CheckCircle2 size={14} color="var(--green)" /> Full Resume ATS Checker &amp; JD keyword match</li>
              <li><CheckCircle2 size={14} color="var(--green)" /> Global job boards &amp; local tech-park scouting</li>
              <li><CheckCircle2 size={14} color="var(--green)" /> Up to 5 direct HR applications/day (1-by-1 send)</li>
              <li><CheckCircle2 size={14} color="var(--green)" /> Kanban Pipeline, Reply &amp; Bounce Tracker</li>
            </ul>
            <button type="button" className="btn" style={{ width: '100%', marginTop: 12 }} onClick={() => jumpToAuth('register')}>
              Create Free Account
            </button>
          </div>

          <div className="card plan-card pro-highlight">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 6 }}>
                <Crown size={18} color="#fbbf24" /> Pro Plan
              </h3>
              <span className="pill pro">PRO</span>
            </div>
            <p style={{ color: 'var(--muted)', fontSize: '0.86rem', margin: '8px 0 14px' }}>
              Built for high-velocity campaigns across MNCs &amp; global hubs.
            </p>
            <ul className="plan-list">
              <li><CheckCircle2 size={14} color="var(--green)" /> 24/7 Per-User Autopilot with Weekend &amp; GCC scheduler</li>
              <li><CheckCircle2 size={14} color="var(--green)" /> Bulk multi-select email outreach (up to 100/day)</li>
              <li><CheckCircle2 size={14} color="var(--green)" /> Enterprise MNC ATS boards (Workday, Greenhouse, Lever, Ashby)</li>
              <li><CheckCircle2 size={14} color="var(--green)" /> Gemini &amp; Claude AI tailored cover letters</li>
            </ul>
            <button type="button" className="btn primary" style={{ width: '100%', marginTop: 12 }} onClick={() => jumpToAuth('register')}>
              Sign Up &amp; Request Pro Inside App
            </button>
          </div>
        </div>
      </section>
    </div>
  )
}
