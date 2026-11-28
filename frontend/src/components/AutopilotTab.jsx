import React, { useEffect, useRef, useState } from 'react'
import { Activity, Crown, Pause, Play, ShieldAlert, ShieldCheck, Zap } from 'lucide-react'
import { apiFetch } from '../api'

export default function AutopilotTab({ regions, roles, isPremium = false, onRequestPremium, onNotify, onReloadJobs }) {
  const [data, setData] = useState(null)
  const [intervalMin, setIntervalMin] = useState(30)
  const [maxCycle, setMaxCycle] = useState(3)
  const [apRole, setApRole] = useState('')
  const [apRegions, setApRegions] = useState([])
  const [weekendPolicy, setWeekendPolicy] = useState('smart')
  const [busy, setBusy] = useState(false)

  const prevSnapRef = useRef(null)

  async function loadAutopilot() {
    const res = await apiFetch('/api/outreach/autopilot')
    setData(res)
    if (res?.autopilot) {
      setIntervalMin(res.autopilot.interval_min || 30)
      setMaxCycle(res.autopilot.max_per_cycle || 3)
      setApRole(res.autopilot.role || '')
      setApRegions(res.autopilot.regions || [])
      setWeekendPolicy(res.autopilot.weekend_policy || 'smart')
      prevSnapRef.current = `${res.autopilot.running}|${res.autopilot.sent_today}|${res.autopilot.last_cycle_at}`
    }
  }

  useEffect(() => {
    loadAutopilot().catch((e) => onNotify(e.message, 'err'))
    const timer = setInterval(() => {
      apiFetch('/api/outreach/autopilot')
        .then((res) => {
          setData(res)
          if (res?.autopilot) {
            const snap = `${res.autopilot.running}|${res.autopilot.sent_today}|${res.autopilot.last_cycle_at}`
            if (prevSnapRef.current && prevSnapRef.current !== snap) {
              onReloadJobs?.()
            }
            prevSnapRef.current = snap
          }
        })
        .catch(() => {})
    }, 6000)
    return () => clearInterval(timer)
  }, [])

  async function control(action) {
    setBusy(true)
    try {
      const res = await apiFetch('/api/outreach/autopilot', {
        method: 'POST',
        body: {
          action,
          interval_min: Number(intervalMin),
          max_per_cycle: Number(maxCycle),
          regions: apRegions,
          role: apRole,
          weekend_policy: weekendPolicy,
        },
      })
      onNotify(res.message || 'Updated autopilot.', 'ok')
      await loadAutopilot()
      await onReloadJobs()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy(false)
    }
  }

  async function auditMx() {
    setBusy(true)
    try {
      const res = await apiFetch('/api/jobs/audit-mx', { method: 'POST' })
      onNotify(`MX Audit: ${res.valid} valid, ${res.quarantined} quarantined out of ${res.checked}.`, 'ok')
      await loadAutopilot()
      await onReloadJobs()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy(false)
    }
  }

  async function unquarantine(email) {
    await apiFetch(`/api/outreach/bounced/${encodeURIComponent(email)}`, { method: 'DELETE' })
    onNotify(`Removed ${email} from quarantine.`, 'ok')
    await loadAutopilot()
  }

  const ap = data?.autopilot || {}
  const radar = data?.radar || []
  const bounced = data?.bounced || []

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="grid-2">
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
            <h3 style={{ margin: 0, display: 'flex', alignItems: 'center', gap: 8 }}>
              <Activity size={18} /> Per-User 24/7 Autopilot
            </h3>
            <span className={`pill ${ap.running ? 'high' : 'warn'}`}>
              <span className={`dot ${ap.running ? 'on' : 'off'}`} />
              {ap.running ? 'Running' : 'Paused'}
            </span>
          </div>

          <div className="grid-2">
            <div className="field">
              <label className="field-label">Cycle Interval (minutes)</label>
              <input className="input" type="number" min={5} value={intervalMin} onChange={(e) => setIntervalMin(e.target.value)} />
            </div>
            <div className="field">
              <label className="field-label">Max Emails / Cycle</label>
              <input className="input" type="number" min={1} max={20} value={maxCycle} onChange={(e) => setMaxCycle(e.target.value)} />
            </div>
          </div>

          <div className="grid-2">
            <div className="field">
              <label className="field-label">Role Focus</label>
              <select className="input" value={apRole} onChange={(e) => setApRole(e.target.value)}>
                <option value="">All Roles</option>
                {roles.map((r) => <option key={r} value={r}>{r.toUpperCase()}</option>)}
              </select>
            </div>
            <div className="field">
              <label className="field-label">Weekend & HR Hours Policy</label>
              <select className="input" value={weekendPolicy} onChange={(e) => setWeekendPolicy(e.target.value)}>
                <option value="smart">Smart (Pause 5-Day · Allow 6-Day Sat)</option>
                <option value="pause_all">Strict Workdays Only (Pause All Wknd/Night)</option>
                <option value="allow_all">24/7 Override (Send Anytime)</option>
              </select>
            </div>
          </div>

          <div className="field">
            <label className="field-label">Target Regions</label>
            <div className="chip-grid">
              {regions.map((r) => (
                <button
                  key={r.id}
                  type="button"
                  className={`chip-btn ${apRegions.includes(r.id) ? 'active' : ''}`}
                  onClick={() => setApRegions((p) => p.includes(r.id) ? p.filter((x) => x !== r.id) : [...p, r.id])}
                >
                  {r.label}
                </button>
              ))}
            </div>
          </div>

          {!isPremium && (
            <div className="banner warn" style={{ marginBottom: 12 }}>
              <span><Crown size={14} style={{ verticalAlign: 'text-bottom', marginRight: 6 }} />24/7 Autopilot is a <strong>Premium</strong> feature.</span>
              <button type="button" className="btn sm amber" onClick={() => onRequestPremium?.()}>Request Premium</button>
            </div>
          )}

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            {!ap.running ? (
              <button type="button" className="btn green" disabled={busy || !isPremium} onClick={() => control('start')}>
                <Play size={14} /> Start Autopilot {!isPremium && '(PRO)'}
              </button>
            ) : (
              <button type="button" className="btn amber" disabled={busy} onClick={() => control('stop')}>
                <Pause size={14} /> Pause Autopilot
              </button>
            )}
            <button type="button" className="btn primary" disabled={busy || !isPremium} onClick={() => control('run_once')}>
              <Zap size={14} /> Run 1 Cycle Now {!isPremium && '(PRO)'}
            </button>
            <button type="button" className="btn" disabled={busy} onClick={auditMx}>
              <ShieldCheck size={14} /> Audit Queue MX
            </button>
          </div>
          {ap.next_run && (
            <div style={{ fontSize: '0.8rem', color: 'var(--muted)', marginTop: 10 }}>
              Last run: {ap.last_run || '—'} · Next run: {ap.next_run}
            </div>
          )}
        </div>

        <div className="card">
          <h3 style={{ margin: '0 0 10px' }}>Global HR Timezone Radar</h3>
          <p style={{ margin: '0 0 12px', fontSize: '0.83rem', color: 'var(--muted)' }}>
            Respects regional workweeks (Sun–Thu in Saudi/Qatar/Kuwait/Oman vs Mon–Fri in UAE/West) and holds 5-day MNCs outside 8 AM–6 PM HR hours.
          </p>
          <div className="grid-2">
            {radar.map((hub) => (
              <div key={hub.title} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 9, padding: 10 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                  <strong style={{ fontSize: '0.85rem' }}>{hub.title}</strong>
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
      </div>

      <div className="card">
        <h3 style={{ margin: '0 0 8px' }}>Autopilot Live Logs</h3>
        <div className="ap-term">
          {(ap.logs || []).length ? ap.logs.join('\n') : 'No autopilot activity yet.'}
        </div>
      </div>

      <div className="card">
        <h3 style={{ margin: '0 0 8px', display: 'flex', alignItems: 'center', gap: 8 }}>
          <ShieldAlert size={17} /> Quarantined / Bounced Emails ({bounced.length})
        </h3>
        {bounced.length === 0 ? (
          <div style={{ color: 'var(--muted)', fontSize: '0.86rem' }}>No bounced emails quarantined for your account.</div>
        ) : (
          <div className="chip-grid">
            {bounced.map((b) => (
              <span key={b.email} className="pill bounce">
                {b.email}
                <button
                  type="button"
                  style={{ border: 'none', background: 'transparent', cursor: 'pointer', padding: '0 2px', fontWeight: 700 }}
                  onClick={() => unquarantine(b.email)}
                  title="Remove from quarantine"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
