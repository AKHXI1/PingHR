import React, { useEffect, useState } from 'react'
import { Crown, MessageSquareHeart, Send, Star } from 'lucide-react'
import { apiFetch } from '../api'

export default function FeedbackTab({ user, initialCategory = 'general', onConsumeCategory, onNotify }) {
  const [category, setCategory] = useState(initialCategory || 'general')
  const [rating, setRating] = useState(5)
  const [subject, setSubject] = useState('')
  const [message, setMessage] = useState('')
  const [items, setItems] = useState([])
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (initialCategory) {
      setCategory(initialCategory)
      if (initialCategory === 'premium_request' && !subject) {
        setSubject('Requesting PingHR Premium Access')
      }
      onConsumeCategory?.()
    }
  }, [initialCategory])

  async function loadFeedback() {
    const res = await apiFetch('/api/feedback')
    setItems(res.items || [])
  }

  useEffect(() => {
    loadFeedback().catch(() => {})
  }, [])

  async function handleSubmit(e) {
    e.preventDefault()
    setBusy(true)
    try {
      await apiFetch('/api/feedback', {
        method: 'POST',
        body: { category, rating: Number(rating), subject, message },
      })
      setSubject('')
      setMessage('')
      onNotify('Thank you! Your feedback has been sent to the PingHR team.', 'ok')
      await loadFeedback()
    } catch (err) {
      onNotify(err.message, 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid-2">
      <form className="card" onSubmit={handleSubmit}>
        <h3 style={{ margin: '0 0 6px', display: 'flex', alignItems: 'center', gap: 8 }}>
          <MessageSquareHeart size={18} /> Send Feedback or Request Premium
        </h3>
        <p style={{ margin: '0 0 14px', fontSize: '0.84rem', color: 'var(--muted)' }}>
          Share bug reports, feature ideas, or request an upgrade to <strong>PingHR Premium</strong>.
        </p>

        {!user?.is_premium && (
          <div className="banner warn" style={{ marginBottom: 14 }}>
            <span>
              <Crown size={14} style={{ verticalAlign: 'text-bottom', marginRight: 6 }} />
              <strong>Premium unlocks:</strong> 24/7 Autopilot, Gemini/Claude AI Cover Letters &amp; ATS Rewrites, Bulk Send (100/day), and Direct MNC Portals (Workday, SmartRecruiters, Greenhouse, Lever, Ashby).
            </span>
          </div>
        )}

        <div className="grid-2">
          <div className="field">
            <label className="field-label">Category</label>
            <select className="input" value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="general">General Feedback</option>
              <option value="feature">Feature Idea</option>
              <option value="bug">Bug Report</option>
              <option value="premium_request">Request Premium Access</option>
            </select>
          </div>
          <div className="field">
            <label className="field-label">Experience Rating</label>
            <div style={{ display: 'flex', gap: 6, paddingTop: 4 }}>
              {[1, 2, 3, 4, 5].map((n) => (
                <button
                  key={n}
                  type="button"
                  className={`btn sm ${rating >= n ? 'amber' : ''}`}
                  onClick={() => setRating(n)}
                >
                  <Star size={14} fill={rating >= n ? 'currentColor' : 'none'} />
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="field">
          <label className="field-label">Subject</label>
          <input
            className="input"
            required
            placeholder="Brief summary..."
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
          />
        </div>

        <div className="field">
          <label className="field-label">Message</label>
          <textarea
            className="input"
            rows={5}
            required
            placeholder="Tell us what you think or why you'd like Premium access..."
            value={message}
            onChange={(e) => setMessage(e.target.value)}
          />
        </div>

        <button type="submit" className="btn primary" disabled={busy}>
          <Send size={14} /> {busy ? 'Sending...' : 'Submit Feedback'}
        </button>
      </form>

      <div className="card">
        <h3 style={{ margin: '0 0 12px' }}>Your Feedback History ({items.length})</h3>
        {items.length === 0 ? (
          <div style={{ padding: 24, textAlign: 'center', color: 'var(--muted)' }}>
            No feedback submitted yet.
          </div>
        ) : (
          <div style={{ display: 'grid', gap: 10 }}>
            {items.map((it) => (
              <div key={it.id} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                  <strong style={{ fontSize: '0.9rem' }}>{it.subject}</strong>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <span className="pill">{it.category}</span>
                    <span className={`pill ${it.status === 'resolved' ? 'high' : it.status === 'in_review' ? 'warn' : 'mid'}`}>
                      {it.status}
                    </span>
                  </div>
                </div>
                <p style={{ margin: '4px 0', fontSize: '0.83rem', color: 'var(--muted)', whiteSpace: 'pre-wrap' }}>{it.message}</p>
                {it.admin_reply && (
                  <div className="banner ok" style={{ marginTop: 8, marginBottom: 0, fontSize: '0.82rem' }}>
                    <span><strong>Admin Reply:</strong> {it.admin_reply}</span>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
