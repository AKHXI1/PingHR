import React, { useEffect, useState } from 'react'
import {
  AlertTriangle, CheckCircle2, FileCheck2, FileText, FileUp, Sparkles, XCircle,
} from 'lucide-react'
import { apiFetch } from '../api'

export default function AtsTab({ profile, jobs, isPremium = false, onRequestPremium, onReloadAll, onNotify, onScoreChange }) {
  const [draftFile, setDraftFile] = useState(null)
  const [setAsActive, setSetAsActive] = useState(false)
  const [selectedJobId, setSelectedJobId] = useState('')
  const [jobDesc, setJobDesc] = useState('')
  const [busy, setBusy] = useState('')
  const [result, setResult] = useState(null)

  const hasAiKey = Boolean(profile?.keys?.gemini_key_set || profile?.keys?.anthropic_key_set)
  const hasSavedResume = Boolean((profile?.resume_text || '').trim())

  async function runAnalyze(includeAi = false, fileOverride = draftFile, jobIdOverride = selectedJobId) {
    if (!fileOverride && !hasSavedResume) {
      onNotify('Upload a resume file first to run the ATS check.', 'warn')
      return
    }
    setBusy(includeAi ? 'ai' : 'scan')
    try {
      const fd = new FormData()
      if (fileOverride) {
        fd.append('file', fileOverride)
        fd.append('set_as_profile_resume', setAsActive ? 'true' : 'false')
      }
      if (jobIdOverride) fd.append('user_job_id', jobIdOverride)
      if (jobDesc.trim()) fd.append('job_description', jobDesc.trim())
      fd.append('include_ai', includeAi ? 'true' : 'false')

      const res = await apiFetch('/api/ats/analyze', { method: 'POST', body: fd })
      setResult(res)
      onScoreChange?.(res.report?.overall_score ?? null)
      if (res.updated_profile_resume) {
        onNotify('ATS scan complete and uploaded file saved as your active resume!', 'ok')
        await onReloadAll()
      } else if (includeAi && !res.ai_review) {
        onNotify('ATS audit completed. Add a Gemini or Claude key in Settings to enable AI rewrites.', 'warn')
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  useEffect(() => {
    if (hasSavedResume && !result) {
      runAnalyze(false, null)
    }
  }, [hasSavedResume])

  const report = result?.report
  const aiReview = result?.ai_review
  const score = report?.overall_score ?? 0
  const scoreTier = score >= 80 ? 'high' : score >= 60 ? 'mid' : 'bounce'

  const statusIcon = (st) => {
    if (st === 'pass') return <CheckCircle2 size={16} color="var(--green)" style={{ flexShrink: 0, marginTop: 2 }} />
    if (st === 'warn') return <AlertTriangle size={16} color="var(--amber)" style={{ flexShrink: 0, marginTop: 2 }} />
    return <XCircle size={16} color="var(--red)" style={{ flexShrink: 0, marginTop: 2 }} />
  }

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      {/* Top Controls Card */}
      <div className="card">
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 10, marginBottom: 12 }}>
          <div>
            <h3 style={{ margin: '0 0 4px', display: 'flex', alignItems: 'center', gap: 8 }}>
              <FileCheck2 size={19} /> Resume ATS-Friendly Checker
            </h3>
            <div style={{ fontSize: '0.84rem', color: 'var(--muted)' }}>
              Test PDF/DOCX parseability, section structure, quantified impact, and optional Job Description keyword match.
            </div>
          </div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
            <button type="button" className="btn primary" disabled={!!busy} onClick={() => runAnalyze(false)}>
              <FileCheck2 size={14} /> {busy === 'scan' ? 'Scanning...' : 'Run ATS Check'}
            </button>
            <button
              type="button"
              className="btn"
              disabled={!!busy || (isPremium && !hasAiKey)}
              onClick={() => (isPremium ? runAnalyze(true) : onRequestPremium?.())}
              title={!isPremium ? 'Premium feature — Request Premium access' : (hasAiKey ? 'Run ATS audit + AI bullet rewrites' : 'Add Gemini or Claude key in Settings & Keys first')}
            >
              <Sparkles size={14} /> {busy === 'ai' ? 'Analyzing...' : `AI Deep Review & Rewrites${!isPremium ? ' (PRO)' : ''}`}
            </button>
          </div>
        </div>

        <div className="grid-2">
          <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12 }}>
            <label className="field-label">Resume to Check</label>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 8 }}>
              <label className="btn" style={{ cursor: 'pointer' }}>
                <FileUp size={14} /> {draftFile ? draftFile.name : 'Test Another Resume (.pdf/.docx/.txt)'}
                <input
                  type="file"
                  accept=".pdf,.docx,.txt,.md"
                  style={{ display: 'none' }}
                  onChange={(e) => setDraftFile(e.target.files?.[0] || null)}
                />
              </label>
              {draftFile && (
                <button type="button" className="btn sm" onClick={() => setDraftFile(null)}>Use Saved Resume</button>
              )}
            </div>
            <div style={{ fontSize: '0.8rem', color: 'var(--muted)' }}>
              Active file: <strong>{draftFile ? draftFile.name : (profile?.resume_filename || 'None uploaded yet')}</strong>
            </div>
            {draftFile && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, marginTop: 8, fontSize: '0.82rem' }}>
                <input type="checkbox" checked={setAsActive} onChange={(e) => setSetAsActive(e.target.checked)} />
                Save uploaded file as my active profile resume
              </label>
            )}
          </div>

          <div style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 6, flexWrap: 'wrap' }}>
              <label className="field-label" style={{ margin: 0 }}>
                Per-Job ATS Check (Compare Against Specific Job)
              </label>
              {jobs.length > 0 && (
                <button
                  type="button"
                  className="btn sm"
                  disabled={!!busy}
                  onClick={() => {
                    const topId = String(jobs[0].id)
                    setSelectedJobId(topId)
                    runAnalyze(false, draftFile, topId)
                  }}
                >
                  Check Top Job ({jobs[0].score}%)
                </button>
              )}
            </div>
            <select
              className="input"
              style={{ marginBottom: 8 }}
              value={selectedJobId}
              onChange={(e) => setSelectedJobId(e.target.value)}
            >
              <option value="">General Resume Quality Audit (No specific job selected)</option>
              {jobs.slice(0, 60).map((j) => (
                <option key={j.id} value={j.id}>
                  [{j.score}%] {j.title} — {j.company}
                </option>
              ))}
            </select>
            <textarea
              className="input"
              rows={2}
              placeholder="Or paste any custom job description here to check keyword match..."
              value={jobDesc}
              onChange={(e) => setJobDesc(e.target.value)}
            />
          </div>
        </div>
      </div>

      {report && (
        <>
          {/* Score & Category Breakdown */}
          <div className="ats-score-grid">
            <div className="card ats-gauge-card">
              <div className={`ats-ring ${scoreTier}`}>
                <span className="ats-ring-num">{report.overall_score}</span>
                <span className="ats-ring-sub">/ 100</span>
              </div>
              <span className={`pill ${scoreTier}`} style={{ marginTop: 8, fontSize: '0.82rem' }}>{report.grade}</span>
              <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginTop: 8, textAlign: 'center' }}>
                {report.stats.pages} page(s) · {report.stats.word_count} words · {report.stats.bullet_count} bullets · {report.stats.metric_count} metrics
              </div>
              {report.jd_match ? (
                <div style={{ fontSize: '0.74rem', color: 'var(--accent-2)', marginTop: 4, textAlign: 'center' }}>
                  45% Structure ({report.structure_score}%) + 55% JD Fit ({report.jd_match.score}%)
                </div>
              ) : (
                <div style={{ fontSize: '0.74rem', color: 'var(--amber)', marginTop: 6, textAlign: 'center' }}>
                  General audit only — select a job to score per-application ATS fit
                </div>
              )}
            </div>

            <div className="card" style={{ display: 'grid', gap: 10 }}>
              <h4 style={{ margin: 0 }}>ATS Category Breakdown</h4>
              {Object.entries(report.categories).map(([key, cat]) => {
                const pct = Math.round((cat.score / cat.max) * 100)
                return (
                  <div key={key} style={{ display: 'grid', gap: 4 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.84rem' }}>
                      <span>{cat.label}</span>
                      <strong>{cat.score}/{cat.max} ({pct}%)</strong>
                    </div>
                    <div className="funnel-track">
                      <div
                        className="funnel-fill"
                        style={{
                          width: `${pct}%`,
                          background: pct >= 80 ? 'var(--green)' : pct >= 60 ? 'var(--amber)' : 'var(--red)',
                        }}
                      />
                    </div>
                  </div>
                )
              })}
              {report.jd_match && (
                <div style={{ display: 'grid', gap: 4 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.84rem' }}>
                    <span>JD Keyword Alignment {result?.matched_job_title ? `(${result.matched_job_title})` : ''}</span>
                    <strong>{report.jd_match.score}% ({report.jd_match.matched_keywords.length}/{report.jd_match.total_keywords})</strong>
                  </div>
                  <div className="funnel-track">
                    <div
                      className="funnel-fill"
                      style={{
                        width: `${report.jd_match.score}%`,
                        background: report.jd_match.score >= 70 ? 'var(--green)' : report.jd_match.score >= 40 ? 'var(--amber)' : 'var(--red)',
                      }}
                    />
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* JD Keyword Match Chips */}
          {report.jd_match && (
            <div className="card">
              <h4 style={{ margin: '0 0 10px' }}>Job Description Keyword Gap</h4>
              <div className="grid-2">
                <div>
                  <div className="field-label">Matched in Your Resume ({report.jd_match.matched_keywords.length})</div>
                  <div className="chip-grid">
                    {report.jd_match.matched_keywords.length
                      ? report.jd_match.matched_keywords.map((kw) => <span key={kw} className="pill high">{kw}</span>)
                      : <span style={{ fontSize: '0.82rem', color: 'var(--muted)' }}>None matched</span>}
                  </div>
                </div>
                <div>
                  <div className="field-label">Missing from Your Resume ({report.jd_match.missing_keywords.length})</div>
                  <div className="chip-grid">
                    {report.jd_match.missing_keywords.length
                      ? report.jd_match.missing_keywords.map((kw) => <span key={kw} className="pill warn">{kw}</span>)
                      : <span className="pill high">All key JD terms covered!</span>}
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* Optional AI Review & Bullet Rewrites */}
          {aiReview && (
            <div className="card">
              <h4 style={{ margin: '0 0 8px', display: 'flex', alignItems: 'center', gap: 8 }}>
                <Sparkles size={16} color="var(--accent-2)" /> AI Recruiter Deep Review &amp; Bullet Rewrites
              </h4>
              {aiReview.executive_verdict && (
                <div className="banner ok" style={{ marginBottom: 12 }}>{aiReview.executive_verdict}</div>
              )}
              {Array.isArray(aiReview.top_improvements) && aiReview.top_improvements.length > 0 && (
                <ul style={{ margin: '0 0 14px', paddingLeft: 20, fontSize: '0.86rem', display: 'grid', gap: 4 }}>
                  {aiReview.top_improvements.map((imp, i) => <li key={i}>{imp}</li>)}
                </ul>
              )}
              {Array.isArray(aiReview.bullet_rewrites) && aiReview.bullet_rewrites.length > 0 && (
                <div style={{ display: 'grid', gap: 10 }}>
                  {aiReview.bullet_rewrites.map((bw, i) => (
                    <div key={i} style={{ background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 10, padding: 12 }}>
                      <div style={{ fontSize: '0.78rem', color: 'var(--muted)', marginBottom: 4 }}>Original: {bw.original}</div>
                      <div style={{ fontSize: '0.88rem', fontWeight: 600, color: 'var(--green)' }}>Improved: {bw.improved}</div>
                      {bw.reason && <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 4 }}>{bw.reason}</div>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Fix Checklist & Raw Extracted ATS Text */}
          <div className="grid-2">
            <div className="card">
              <h4 style={{ margin: '0 0 10px' }}>ATS Diagnostic Checklist</h4>
              <div style={{ display: 'grid', gap: 8 }}>
                {report.checks.map((chk, idx) => (
                  <div key={idx} className="ats-check-row">
                    {statusIcon(chk.status)}
                    <div>
                      <div style={{ fontWeight: 600, fontSize: '0.86rem' }}>{chk.title}</div>
                      <div style={{ fontSize: '0.8rem', color: 'var(--muted)', marginTop: 2 }}>{chk.detail}</div>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="card">
              <h4 style={{ margin: '0 0 6px', display: 'flex', alignItems: 'center', gap: 8 }}>
                <FileText size={16} /> What an ATS Sees (Raw Extracted Text)
              </h4>
              <p style={{ margin: '0 0 10px', fontSize: '0.79rem', color: 'var(--muted)' }}>
                Verify that your headings, dates, and bullet points appear in clean reading order without garbled characters.
              </p>
              <div className="ap-term" style={{ maxHeight: 420 }}>
                {report.extracted_text}
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
