import React, { useState } from 'react'
import { Inbox, RefreshCw } from 'lucide-react'
import { apiFetch } from '../api'

const COLUMNS = [
  { key: 'new', title: 'New Queue' },
  { key: 'applied', title: 'Applied' },
  { key: 'interview', title: 'Interview' },
  { key: 'offer', title: 'Offer' },
  { key: 'bounced', title: 'Bounced / Rejected', match: ['bounced', 'rejected'] },
]

export default function PipelineTab({ jobs, onReload, onNotify }) {
  const [checking, setChecking] = useState(false)

  async function handleCheckReplies() {
    setChecking(true)
    try {
      const res = await apiFetch('/api/outreach/check-replies', { method: 'POST' })
      onNotify(`Checked ${res.checked} inbox messages -> ${res.new_replies} new replies, ${res.bounces} bounce(s).`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setChecking(false)
    }
  }

  async function moveJob(id, status) {
    await apiFetch(`/api/jobs/${id}/mark`, { method: 'POST', body: { status } })
    await onReload()
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'space-between' }}>
        <div style={{ fontSize: '0.88rem', color: 'var(--muted)' }}>
          Track your applications across stages and sync recruiter replies directly from your IMAP inbox.
        </div>
        <button type="button" className="btn primary" disabled={checking} onClick={handleCheckReplies}>
          {checking ? <RefreshCw size={14} /> : <Inbox size={14} />} {checking ? 'Checking Inbox...' : 'Check Inbox Replies'}
        </button>
      </div>

      <div className="kanban">
        {COLUMNS.map((col) => {
          const items = jobs.filter((j) => col.match ? col.match.includes(j.status) : j.status === col.key)
          return (
            <div key={col.key} className="kanban-col">
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                <strong style={{ fontSize: '0.88rem' }}>{col.title}</strong>
                <span className="pill">{items.length}</span>
              </div>
              {items.slice(0, 40).map((j) => (
                <div key={j.id} className="kanban-card">
                  <div style={{ fontWeight: 600, fontSize: '0.86rem' }}>{j.title}</div>
                  <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginBottom: 6 }}>
                    {j.company} · {j.score}%
                  </div>
                  {j.reply_subject && (
                    <div className="pill high" style={{ marginBottom: 6, maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                      Reply: {j.reply_subject}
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
              ))}
            </div>
          )
        })}
      </div>
    </div>
  )
}
