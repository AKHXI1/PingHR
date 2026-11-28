import React, { useEffect, useMemo, useState } from 'react'
import {
  ArrowLeft, Crown, LogOut, MessageSquare, Search, Shield, Star, UserPlus, Users,
} from 'lucide-react'
import { apiFetch } from '../api'

export default function AdminPage() {
  const [adminUser, setAdminUser] = useState(null)
  const [checked, setChecked] = useState(false)
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [loginErr, setLoginErr] = useState('')
  const [tab, setTab] = useState('users')
  const [banner, setBanner] = useState(null)

  const [overview, setOverview] = useState({})
  const [users, setUsers] = useState([])
  const [feedbacks, setFeedbacks] = useState([])
  const [userSearch, setUserSearch] = useState('')
  const [userFilter, setUserFilter] = useState('all')
  const [fbStatusFilter, setFbStatusFilter] = useState('')
  const [fbCatFilter, setFbCatFilter] = useState('')

  // New user form
  const [newName, setNewName] = useState('')
  const [newEmail, setNewEmail] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [newPlan, setNewPlan] = useState('premium')
  const [newExpiry, setNewExpiry] = useState('')
  const [newNote, setNewNote] = useState('')
  const [busy, setBusy] = useState(false)

  // Local edits for user expiry/notes and feedback replies
  const [userEdits, setUserEdits] = useState({})
  const [fbEdits, setFbEdits] = useState({})

  function notify(msg, type = 'ok') {
    setBanner({ msg, type })
    setTimeout(() => setBanner((c) => (c?.msg === msg ? null : c)), 5000)
  }

  async function loadAdminData() {
    const [ov, us, fb] = await Promise.all([
      apiFetch('/api/admin/overview'),
      apiFetch('/api/admin/users'),
      apiFetch('/api/admin/feedback'),
    ])
    setOverview(ov)
    setUsers(us.users || [])
    setFeedbacks(fb.items || [])
  }

  useEffect(() => {
    apiFetch('/api/admin/me')
      .then((res) => {
        setAdminUser(res.username)
        return loadAdminData()
      })
      .catch(() => setAdminUser(null))
      .finally(() => setChecked(true))
  }, [])

  async function handleLogin(e) {
    e.preventDefault()
    setLoginErr('')
    setBusy(true)
    try {
      const res = await apiFetch('/api/admin/login', {
        method: 'POST',
        body: { username, password },
      })
      setAdminUser(res.username)
      setPassword('')
      await loadAdminData()
    } catch (err) {
      setLoginErr(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function handleLogout() {
    await apiFetch('/api/admin/logout', { method: 'POST' })
    setAdminUser(null)
  }

  async function handleCreateUser(e) {
    e.preventDefault()
    setBusy(true)
    try {
      await apiFetch('/api/admin/users', {
        method: 'POST',
        body: {
          full_name: newName,
          email: newEmail,
          password: newPassword,
          plan: newPlan,
          premium_expires_at: newExpiry || null,
          admin_note: newNote,
        },
      })
      setNewName('')
      setNewEmail('')
      setNewPassword('')
      setNewExpiry('')
      setNewNote('')
      notify('User created successfully.', 'ok')
      await loadAdminData()
    } catch (err) {
      notify(err.message, 'err')
    } finally {
      setBusy(false)
    }
  }

  async function updateUser(u, patch) {
    setBusy(true)
    try {
      await apiFetch(`/api/admin/users/${u.id}`, { method: 'PUT', body: patch })
      notify(`Updated ${u.email}.`, 'ok')
      await loadAdminData()
    } catch (err) {
      notify(err.message, 'err')
    } finally {
      setBusy(false)
    }
  }

  async function updateFeedback(fb, patch) {
    setBusy(true)
    try {
      await apiFetch(`/api/admin/feedback/${fb.id}`, { method: 'PUT', body: patch })
      notify('Feedback updated.', 'ok')
      await loadAdminData()
    } catch (err) {
      notify(err.message, 'err')
    } finally {
      setBusy(false)
    }
  }

  const filteredUsers = useMemo(() => {
    const q = userSearch.trim().toLowerCase()
    return users.filter((u) => {
      if (userFilter === 'premium' && !u.is_premium) return false
      if (userFilter === 'free' && u.is_premium) return false
      if (userFilter === 'suspended' && u.is_active) return false
      if (q && !`${u.full_name} ${u.email} ${u.admin_note}`.toLowerCase().includes(q)) return false
      return true
    })
  }, [users, userSearch, userFilter])

  const filteredFeedbacks = useMemo(() => {
    return feedbacks.filter((fb) => {
      if (fbStatusFilter && fb.status !== fbStatusFilter) return false
      if (fbCatFilter && fb.category !== fbCatFilter) return false
      return true
    })
  }, [feedbacks, fbStatusFilter, fbCatFilter])

  if (!checked) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--muted)' }}>
        Loading PingHR Admin...
      </div>
    )
  }

  if (!adminUser) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24, background: 'var(--bg)' }}>
        <div className="auth-card" style={{ maxWidth: 420 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--accent-2)', fontWeight: 700, marginBottom: 8 }}>
            <Shield size={20} /> PINGHR ADMIN CONSOLE
          </div>
          <h2 style={{ margin: '0 0 6px' }}>Administrator Sign In</h2>
          <p style={{ margin: '0 0 18px', fontSize: '0.84rem', color: 'var(--muted)' }}>
            Separate control plane for managing Premium members and reviewing customer feedback.
          </p>
          {loginErr && <div className="banner err">{loginErr}</div>}
          <form onSubmit={handleLogin}>
            <div className="field">
              <label className="field-label">Admin Username</label>
              <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} required />
            </div>
            <div className="field">
              <label className="field-label">Admin Password</label>
              <input className="input" type="password" placeholder="ADMIN_PASSWORD or data/.admin_password" value={password} onChange={(e) => setPassword(e.target.value)} required />
            </div>
            <button type="submit" className="btn primary" style={{ width: '100%' }} disabled={busy}>
              <Shield size={15} /> {busy ? 'Verifying...' : 'Sign In to Admin Panel'}
            </button>
          </form>
          <div style={{ marginTop: 14, textAlign: 'center' }}>
            <a href="/" style={{ fontSize: '0.82rem', color: 'var(--muted)', textDecoration: 'none' }}>
              ← Back to PingHR User App
            </a>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div style={{ minHeight: '100vh', background: 'var(--bg)', padding: '20px 26px 40px', maxWidth: 1480, margin: '0 auto' }}>
      <header className="topbar" style={{ marginBottom: 16 }}>
        <div>
          <h2 style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <Shield size={22} color="#818cf8" /> PingHR Admin Console
          </h2>
          <div style={{ fontSize: '0.83rem', color: 'var(--muted)' }}>
            Signed in as <strong>{adminUser}</strong> · Manage Premium memberships &amp; customer feedback
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <a href="/" className="btn"><ArrowLeft size={14} /> User App</a>
          <button type="button" className="btn red" onClick={handleLogout}><LogOut size={14} /> Sign Out</button>
        </div>
      </header>

      {banner && (
        <div className={`banner ${banner.type}`}>
          <span>{banner.msg}</span>
          <button type="button" className="btn sm" onClick={() => setBanner(null)}>×</button>
        </div>
      )}

      {/* Overview KPIs */}
      <section className="kpi-grid" style={{ marginBottom: 14 }}>
        <div className="card">
          <div className="kpi-label">Total Users</div>
          <div className="kpi-val">{overview.total_users ?? 0}</div>
          <div className="kpi-sub">{overview.suspended_users ?? 0} suspended</div>
        </div>
        <div className="card">
          <div className="kpi-label">Premium Members</div>
          <div className="kpi-val" style={{ color: 'var(--amber)' }}>{overview.premium_users ?? 0}</div>
          <div className="kpi-sub">{overview.free_users ?? 0} on Free tier</div>
        </div>
        <div className="card">
          <div className="kpi-label">Platform Activity</div>
          <div className="kpi-val">{overview.total_applications ?? 0}</div>
          <div className="kpi-sub">{overview.total_listings ?? 0} catalog jobs</div>
        </div>
        <div className="card">
          <div className="kpi-label">Open Feedback</div>
          <div className="kpi-val">{overview.open_feedback ?? 0}</div>
          <div className="kpi-sub">{overview.premium_requests ?? 0} premium upgrade requests</div>
        </div>
      </section>

      <div className="toolbar" style={{ marginBottom: 14 }}>
        <button type="button" className={`btn ${tab === 'users' ? 'primary' : ''}`} onClick={() => setTab('users')}>
          <Users size={15} /> Users &amp; Premium Members ({users.length})
        </button>
        <button type="button" className={`btn ${tab === 'feedback' ? 'primary' : ''}`} onClick={() => setTab('feedback')}>
          <MessageSquare size={15} /> Customer Feedback ({feedbacks.length})
        </button>
      </div>

      {tab === 'users' && (
        <div style={{ display: 'grid', gap: 14 }}>
          {/* Add Premium Member / User */}
          <form className="card" onSubmit={handleCreateUser}>
            <h3 style={{ margin: '0 0 10px', display: 'flex', alignItems: 'center', gap: 8 }}>
              <UserPlus size={17} /> Add New Member (Free or Premium)
            </h3>
            <div className="grid-3">
              <div className="field">
                <label className="field-label">Full Name</label>
                <input className="input" required placeholder="Jane Doe" value={newName} onChange={(e) => setNewName(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Email</label>
                <input className="input" type="email" required placeholder="jane@example.com" value={newEmail} onChange={(e) => setNewEmail(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Initial Password</label>
                <input className="input" type="password" required minLength={6} placeholder="Min 6 characters" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Plan Tier</label>
                <select className="input" value={newPlan} onChange={(e) => setNewPlan(e.target.value)}>
                  <option value="premium">Premium (PRO)</option>
                  <option value="free">Free</option>
                </select>
              </div>
              <div className="field">
                <label className="field-label">Premium Expiry (optional YYYY-MM-DD)</label>
                <input className="input" type="date" value={newExpiry} onChange={(e) => setNewExpiry(e.target.value)} />
              </div>
              <div className="field">
                <label className="field-label">Admin Note</label>
                <input className="input" placeholder="e.g. Paid annual / Beta VIP" value={newNote} onChange={(e) => setNewNote(e.target.value)} />
              </div>
            </div>
            <button type="submit" className="btn primary" disabled={busy}>
              <UserPlus size={14} /> Create Member
            </button>
          </form>

          {/* Users Management Table */}
          <div className="card">
            <div className="toolbar" style={{ padding: 0, border: 'none', marginBottom: 12 }}>
              <div style={{ position: 'relative', flex: '1 1 260px' }}>
                <Search size={14} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--muted)' }} />
                <input
                  className="input"
                  style={{ paddingLeft: 30 }}
                  placeholder="Search name, email, note..."
                  value={userSearch}
                  onChange={(e) => setUserSearch(e.target.value)}
                />
              </div>
              <select className="input" style={{ width: 170 }} value={userFilter} onChange={(e) => setUserFilter(e.target.value)}>
                <option value="all">All Users</option>
                <option value="premium">Premium Only</option>
                <option value="free">Free Only</option>
                <option value="suspended">Suspended</option>
              </select>
            </div>

            <div style={{ display: 'grid', gap: 10 }}>
              {filteredUsers.map((u) => {
                const ed = userEdits[u.id] || {}
                const expVal = ed.premium_expires_at ?? u.premium_expires_at
                const noteVal = ed.admin_note ?? u.admin_note
                return (
                  <div key={u.id} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12 }}>
                    <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
                      <div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <strong>{u.full_name}</strong>
                          <span style={{ color: 'var(--muted)', fontSize: '0.84rem' }}>{u.email}</span>
                          {u.is_premium
                            ? <span className="pill pro"><Crown size={11} /> PREMIUM</span>
                            : <span className="pill">FREE</span>}
                          {!u.is_active && <span className="pill bounce">SUSPENDED</span>}
                        </div>
                        <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 3 }}>
                          Jobs: {u.jobs_matched} · Sent: {u.applications_sent} (Today: {u.applied_today}) · Resume: {u.has_resume ? 'Yes' : 'No'} · Joined: {u.created_at?.slice(0, 10)}
                        </div>
                      </div>

                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                        <input
                          type="date"
                          className="input"
                          style={{ width: 145, padding: '5px 8px', fontSize: '0.78rem' }}
                          value={expVal}
                          onChange={(e) => setUserEdits((p) => ({ ...p, [u.id]: { ...p[u.id], premium_expires_at: e.target.value } }))}
                          title="Premium expiry date"
                        />
                        <input
                          className="input"
                          style={{ width: 170, padding: '5px 8px', fontSize: '0.78rem' }}
                          placeholder="Admin note..."
                          value={noteVal}
                          onChange={(e) => setUserEdits((p) => ({ ...p, [u.id]: { ...p[u.id], admin_note: e.target.value } }))}
                        />
                        <button
                          type="button"
                          className="btn sm"
                          disabled={busy}
                          onClick={() => updateUser(u, { premium_expires_at: expVal, admin_note: noteVal })}
                        >
                          Save Note/Expiry
                        </button>
                        {u.is_premium ? (
                          <button type="button" className="btn sm" disabled={busy} onClick={() => updateUser(u, { plan: 'free' })}>
                            Set Free
                          </button>
                        ) : (
                          <button type="button" className="btn sm amber" disabled={busy} onClick={() => updateUser(u, { plan: 'premium', premium_expires_at: expVal })}>
                            <Crown size={12} /> Grant Premium
                          </button>
                        )}
                        <button
                          type="button"
                          className={`btn sm ${u.is_active ? 'red' : 'green'}`}
                          disabled={busy}
                          onClick={() => updateUser(u, { is_active: !u.is_active })}
                        >
                          {u.is_active ? 'Suspend' : 'Activate'}
                        </button>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      )}

      {tab === 'feedback' && (
        <div className="card">
          <div className="toolbar" style={{ padding: 0, border: 'none', marginBottom: 12 }}>
            <select className="input" style={{ width: 180 }} value={fbStatusFilter} onChange={(e) => setFbStatusFilter(e.target.value)}>
              <option value="">All Statuses</option>
              <option value="new">New</option>
              <option value="in_review">In Review</option>
              <option value="resolved">Resolved</option>
            </select>
            <select className="input" style={{ width: 200 }} value={fbCatFilter} onChange={(e) => setFbCatFilter(e.target.value)}>
              <option value="">All Categories</option>
              <option value="premium_request">Premium Requests</option>
              <option value="feature">Feature Ideas</option>
              <option value="bug">Bug Reports</option>
              <option value="general">General</option>
            </select>
          </div>

          {filteredFeedbacks.length === 0 ? (
            <div style={{ padding: 28, textAlign: 'center', color: 'var(--muted)' }}>No feedback entries match the current filters.</div>
          ) : (
            <div style={{ display: 'grid', gap: 12 }}>
              {filteredFeedbacks.map((fb) => {
                const ed = fbEdits[fb.id] || {}
                const stVal = ed.status ?? fb.status
                const repVal = ed.admin_reply ?? fb.admin_reply
                return (
                  <div key={fb.id} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 14 }}>
                    <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', gap: 8, marginBottom: 6 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                        <strong>{fb.subject}</strong>
                        <span className={`pill ${fb.category === 'premium_request' ? 'pro' : 'mid'}`}>{fb.category}</span>
                        <span className={`pill ${fb.status === 'resolved' ? 'high' : fb.status === 'in_review' ? 'warn' : ''}`}>{fb.status}</span>
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 2, color: 'var(--amber)', fontSize: '0.8rem' }}>
                          {Array.from({ length: fb.rating }).map((_, i) => <Star key={i} size={12} fill="currentColor" />)}
                        </span>
                      </div>
                      <span style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
                        {fb.user_name} ({fb.user_email}) · {fb.user_plan.toUpperCase()} · {fb.created_at}
                      </span>
                    </div>

                    <p style={{ margin: '6px 0 10px', fontSize: '0.88rem', whiteSpace: 'pre-wrap' }}>{fb.message}</p>

                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
                      <select
                        className="input"
                        style={{ width: 140 }}
                        value={stVal}
                        onChange={(e) => setFbEdits((p) => ({ ...p, [fb.id]: { ...p[fb.id], status: e.target.value } }))}
                      >
                        <option value="new">New</option>
                        <option value="in_review">In Review</option>
                        <option value="resolved">Resolved</option>
                      </select>
                      <input
                        className="input"
                        style={{ flex: 1, minWidth: 220 }}
                        placeholder="Write an admin reply visible to the user..."
                        value={repVal}
                        onChange={(e) => setFbEdits((p) => ({ ...p, [fb.id]: { ...p[fb.id], admin_reply: e.target.value } }))}
                      />
                      <button type="button" className="btn primary sm" disabled={busy} onClick={() => updateFeedback(fb, { status: stVal, admin_reply: repVal })}>
                        Save Reply
                      </button>
                      {fb.user_plan !== 'premium' && (
                        <button
                          type="button"
                          className="btn amber sm"
                          disabled={busy}
                          onClick={async () => {
                            await updateUser({ id: fb.user_id, email: fb.user_email }, { plan: 'premium' })
                            await updateFeedback(fb, { status: 'resolved', admin_reply: repVal || 'Your Premium membership is now active!' })
                          }}
                        >
                          <Crown size={12} /> Approve &amp; Grant Premium
                        </button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
