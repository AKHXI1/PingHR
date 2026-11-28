import React, { useState } from 'react'
import { Briefcase, Lock, Mail, Rocket, ShieldCheck, User } from 'lucide-react'
import { apiFetch } from '../api'

export default function AuthPage({ onAuthSuccess }) {
  const [mode, setMode] = useState('login')
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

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
    <div className="auth-wrap">
      <section className="auth-hero">
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, color: 'var(--accent-2)', fontWeight: 700 }}>
          <Rocket size={22} /> JOBPILOT WORKSPACE
        </div>
        <h1>Dynamic job discovery & outreach, tailored to every candidate.</h1>
        <p>
          Upload your resume, link your GitHub, and get a personalized AI-powered job feed,
          deliverability-guarded outreach, and 24/7 autopilot in your own private workspace.
        </p>
        <div className="feature-list">
          <div className="feature-item">
            <strong><Briefcase size={15} style={{ verticalAlign: 'text-bottom', marginRight: 6 }} />Dynamic Skill & Resume Matching</strong>
            <span>Every user uploads their own PDF/DOCX/TXT resume and custom skills to score jobs dynamically.</span>
          </div>
          <div className="feature-item">
            <strong><ShieldCheck size={15} style={{ verticalAlign: 'text-bottom', marginRight: 6 }} />Encrypted Personal Credentials</strong>
            <span>Your SMTP App Password and AI keys are encrypted at rest and scoped strictly to your account.</span>
          </div>
        </div>
      </section>

      <section className="auth-card-col">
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
              ? 'Sign in to access your job pipeline, drafts, and autopilot.'
              : 'Set up your personal JobPilot account in seconds.'}
          </p>

          {error && <div className="banner err">{error}</div>}

          <form onSubmit={handleSubmit}>
            {mode === 'register' && (
              <div className="field">
                <label className="field-label">Full Name</label>
                <div style={{ position: 'relative' }}>
                  <input
                    className="input"
                    type="text"
                    required
                    placeholder="Alex Rivera"
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                  />
                </div>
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
              {loading ? 'Please wait...' : (mode === 'login' ? 'Sign In' : 'Create Account')}
            </button>
          </form>
        </div>
      </section>
    </div>
  )
}
