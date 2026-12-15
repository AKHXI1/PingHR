import React, { useState } from 'react'
import { Lock, Mail, Moon, Sun, User } from 'lucide-react'
import { apiFetch } from '../api'
import PingHRLogo from './PingHRLogo'

export default function AuthPage({ onAuthSuccess, light = false, onToggleTheme }) {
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
    <div className="auth-minimal-page">
      {onToggleTheme && (
        <div className="auth-theme-corner">
          <button type="button" className="btn sm" onClick={onToggleTheme} title="Toggle Dark / Light Theme">
            {light ? <Moon size={14} /> : <Sun size={14} />}
            <span>{light ? 'Dark' : 'Light'}</span>
          </button>
        </div>
      )}

      <div className="auth-minimal-stack">
        <div className="auth-minimal-brand">
          <PingHRLogo size={40} wordmarkSize="1.65rem" />
          <p className="auth-minimal-summary">
            Direct HR email outreach, DNS MX verification, resume ATS scoring, and live reply tracking in your own private workspace.
          </p>
        </div>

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

          {error && <div className="banner err">{error}</div>}

          <form onSubmit={handleSubmit}>
            {mode === 'register' && (
              <div className="field">
                <label className="field-label">Full Name</label>
                <input
                  className="input"
                  type="text"
                  required
                  autoComplete="name"
                  placeholder="Alex Rivera"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                />
              </div>
            )}

            <div className="field">
              <label className="field-label"><Mail size={13} style={{ verticalAlign: 'middle', marginRight: 4 }} />Email</label>
              <input
                className="input"
                type="email"
                required
                autoComplete="email"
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
                autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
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
      </div>
    </div>
  )
}
