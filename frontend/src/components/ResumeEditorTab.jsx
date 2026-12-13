import React, { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Check,
  CheckCircle2,
  Code2,
  Copy,
  Download,
  FileCheck2,
  FilePenLine,
  FileText,
  FileUp,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Sparkles,
  Trash2,
  Wand2,
  XCircle,
} from 'lucide-react'
import { apiFetch } from '../api'

const TEMPLATES = [
  { id: 'modern', label: 'Modern Clean' },
  { id: 'classic', label: 'Classic ATS' },
  { id: 'minimal', label: 'Executive Minimal' },
  { id: 'latex', label: 'Overleaf LaTeX' },
]

const ACCENTS = [
  { hex: '#1e3a8a', label: 'Navy' },
  { hex: '#0f766e', label: 'Teal' },
  { hex: '#4338ca', label: 'Indigo' },
  { hex: '#1e293b', label: 'Slate' },
  { hex: '#7c2d12', label: 'Burgundy' },
  { hex: '#000000', label: 'Classic Black' },
]

const EMPTY_DRAFT = {
  template: 'modern',
  accent_color: '#1e3a8a',
  personal: { full_name: '', headline: '', email: '', phone: '', location: '', links: [] },
  summary: '',
  skills: [],
  experience: [],
  projects: [],
  education: [],
  certifications: [],
}

function moveItem(arr, idx, dir) {
  const target = idx + dir
  if (target < 0 || target >= arr.length) return arr
  const next = [...arr]
  const tmp = next[idx]
  next[idx] = next[target]
  next[target] = tmp
  return next
}

export default function ResumeEditorTab({
  profile,
  jobs = [],
  onReloadAll,
  onNotify,
  onScoreChange,
}) {
  const [draft, setDraft] = useState(null)
  const [section, setSection] = useState('personal')
  const [ats, setAts] = useState(null)
  const [showChecks, setShowChecks] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [activeFile, setActiveFile] = useState('')
  const [busy, setBusy] = useState('')

  // AI Tailor state
  const [selectedJobId, setSelectedJobId] = useState('')
  const [jobDesc, setJobDesc] = useState('')
  const [tailorResult, setTailorResult] = useState(null)
  const [appliedBullets, setAppliedBullets] = useState({})
  const [syncProfile, setSyncProfile] = useState(true)
  const [latexCode, setLatexCode] = useState('')
  const [latexDirty, setLatexDirty] = useState(false)

  const debounceRef = useRef(null)

  useEffect(() => {
    loadDraft()
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current)
    }
  }, [])

  async function loadDraft() {
    setBusy('load')
    try {
      const res = await apiFetch('/api/resume/draft')
      setDraft(res.draft || EMPTY_DRAFT)
      setAts(res.ats || null)
      setActiveFile(res.active_resume_filename || profile?.resume_filename || '')
      setDirty(false)
      if (res.ats?.overall_score !== undefined) {
        onScoreChange?.(res.ats.overall_score)
      }
    } catch (e) {
      onNotify(e.message, 'err')
      setDraft(EMPTY_DRAFT)
    } finally {
      setBusy('')
    }
  }

  function updateDraft(updater) {
    setDraft((prev) => {
      const base = prev || EMPTY_DRAFT
      const next = typeof updater === 'function' ? updater(base) : updater
      scheduleAtsRefresh(next)
      return next
    })
    setDirty(true)
  }

  function scheduleAtsRefresh(nextDraft) {
    if (debounceRef.current) clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => {
      runAtsPreview(nextDraft, true)
    }, 1100)
  }

  async function runAtsPreview(draftArg = draft, quiet = false) {
    if (!draftArg) return
    if (!quiet) setBusy('ats')
    try {
      const res = await apiFetch('/api/resume/ats-preview', {
        method: 'POST',
        body: {
          draft: draftArg,
          user_job_id: selectedJobId ? Number(selectedJobId) : null,
          job_description: jobDesc.trim(),
        },
      })
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
      }
    } catch (e) {
      if (!quiet) onNotify(e.message, 'err')
    } finally {
      if (!quiet) setBusy('')
    }
  }

  async function handleSaveDraft() {
    if (!draft) return
    setBusy('save')
    try {
      const res = await apiFetch('/api/resume/draft', {
        method: 'PUT',
        body: {
          draft,
          user_job_id: selectedJobId ? Number(selectedJobId) : null,
          job_description: jobDesc.trim(),
        },
      })
      setDraft(res.draft)
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
      }
      setDirty(false)
      onNotify('Resume draft saved.', 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handlePublish(format = 'pdf') {
    if (!draft) return
    setBusy('publish')
    try {
      const res = await apiFetch('/api/resume/publish', {
        method: 'POST',
        body: {
          draft,
          format,
          sync_profile: syncProfile,
          rescore: true,
        },
      })
      setDraft(res.draft)
      setActiveFile(res.resume_filename)
      setDirty(false)
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
      }
      const rescored = res.rescore?.updated ?? res.rescore?.rescored
      onNotify(
        `Saved & activated ${res.resume_filename} (ATS ${res.ats?.overall_score ?? '--'}%). Autopilot & emails will now use this resume${rescored ? ` and ${rescored} jobs were re-scored` : ''}.`,
        'ok'
      )
      await onReloadAll?.()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleExport(format = 'pdf') {
    if (!draft) return
    setBusy(`export_${format}`)
    try {
      const resp = await fetch('/api/resume/export', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ draft, format }),
      })
      if (!resp.ok) {
        const txt = await resp.text()
        throw new Error(txt || `Export failed (${resp.status})`)
      }
      const blob = await resp.blob()
      const cd = resp.headers.get('content-disposition') || ''
      const m = cd.match(/filename="([^"]+)"/)
      const fname = m ? m[1] : `Resume.${format}`
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = fname
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      onNotify(`Downloaded ${fname}`, 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleReimport() {
    setBusy('reimport')
    try {
      const res = await apiFetch('/api/resume/reimport', { method: 'POST' })
      setDraft(res.draft)
      setAts(res.ats || null)
      setDirty(true)
      if (res.ats?.overall_score !== undefined) onScoreChange?.(res.ats.overall_score)
      onNotify('Re-imported sections from your current uploaded resume & profile. Review and click Save Draft or Save & Activate PDF.', 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleAiTailor(mode = 'tailor') {
    if (!draft) return
    setBusy('ai')
    setAppliedBullets({})
    try {
      const res = await apiFetch('/api/resume/ai-tailor', {
        method: 'POST',
        body: {
          draft,
          user_job_id: selectedJobId ? Number(selectedJobId) : null,
          job_description: jobDesc.trim(),
          mode,
        },
      })
      setTailorResult(res.suggestions)
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
      }
      const engineLbl =
        res.suggestions?.engine === 'gemini'
          ? 'Gemini AI'
          : res.suggestions?.engine === 'claude'
          ? 'Claude AI'
          : 'Smart ATS Optimizer'
      onNotify(`${engineLbl} review ready — click Apply on any suggestion below.`, 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function syncDraftToLatex(draftArg = draft, quiet = false) {
    if (!draftArg) return
    if (!quiet) setBusy('latex_gen')
    try {
      const res = await apiFetch('/api/resume/latex/from-draft', {
        method: 'POST',
        body: { draft: draftArg },
      })
      setLatexCode(res.latex || '')
      setLatexDirty(false)
      if (!quiet) onNotify('Generated Overleaf LaTeX (.tex) from your resume draft.', 'ok')
    } catch (e) {
      if (!quiet) onNotify(e.message, 'err')
    } finally {
      if (!quiet) setBusy('')
    }
  }

  async function applyLatexToDraft(texArg = latexCode) {
    if (!(texArg || '').trim()) {
      onNotify('Paste or upload Overleaf .tex code first.', 'warn')
      return
    }
    setBusy('latex_parse')
    try {
      const res = await apiFetch('/api/resume/latex/to-draft', {
        method: 'POST',
        body: {
          latex: texArg,
          user_job_id: selectedJobId ? Number(selectedJobId) : null,
          job_description: jobDesc.trim(),
        },
      })
      if (res.draft) setDraft(res.draft)
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
      }
      setDirty(true)
      setLatexDirty(false)
      const gateMsg = res.ats?.ats_friendly === false ? 'Fix ATS format blockers highlighted in ATS badge' : 'ATS-Friendly Gate Passed'
      onNotify(`Parsed Overleaf .tex into Resume Editor (${gateMsg} · ATS ${res.ats?.overall_score ?? '--'}%).`, 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleUploadTexFile(file) {
    if (!file) return
    try {
      const txt = await file.text()
      setLatexCode(txt)
      setLatexDirty(true)
      setSection('latex')
      await applyLatexToDraft(txt)
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  async function copyLatexCode() {
    const code = latexCode || ''
    if (!code.trim()) return
    try {
      await navigator.clipboard.writeText(code)
      onNotify('Copied Overleaf .tex code — paste directly into Overleaf main.tex!', 'ok')
    } catch {
      onNotify('Copy failed — use Download .TEX instead.', 'warn')
    }
  }

  function addSkillKeyword(kw) {
    const clean = (kw || '').trim()
    if (!clean) return
    updateDraft((cur) => {
      const skills = [...(cur.skills || [])]
      const already = skills.some((g) => (g.items || []).some((x) => x.toLowerCase() === clean.toLowerCase()))
      if (already) return cur
      if (skills.length === 0) {
        skills.push({ category: 'Technical Skills', items: [clean] })
      } else {
        skills[0] = { ...skills[0], items: [...(skills[0].items || []), clean] }
      }
      return { ...cur, skills }
    })
    onNotify(`Added "${clean}" to Skills.`, 'ok')
  }

  function cleanNoCompanyExperiences() {
    let mergedFrags = 0
    let movedProjects = 0
    updateDraft((cur) => {
      const cleanExps = []
      const newProjects = [...(cur.projects || [])]
      const existingProjNames = new Set(newProjects.map((p) => (p.name || '').trim().toLowerCase()))

      for (const exp of cur.experience || []) {
        const comp = (exp.company || '').trim()
        const role = (exp.role || '').trim()
        const bullets = (exp.bullets || []).map((b) => String(b || '').trim()).filter(Boolean)
        if (comp) {
          cleanExps.push({ ...exp, bullets: [...bullets] })
          continue
        }
        const prev = cleanExps[cleanExps.length - 1]
        const prevLast = prev && prev.bullets.length ? prev.bullets[prev.bullets.length - 1] : ''
        const isFrag =
          Boolean(prev) &&
          role &&
          (
            /^[a-z]/.test(role) ||
            /[A-Za-z]-$/.test(prevLast) ||
            (prevLast && !/[.!?]$/.test(prevLast)) ||
            (/\.$/.test(role) && bullets.length === 0)
          )
        if (isFrag) {
          if (prevLast) {
            if (/[A-Za-z]-$/.test(prevLast) && /^[a-z]/.test(role)) {
              prev.bullets[prev.bullets.length - 1] = prevLast.slice(0, -1) + role
            } else {
              prev.bullets[prev.bullets.length - 1] = `${prevLast} ${role}`
            }
          } else {
            prev.bullets.push(role)
          }
          prev.bullets.push(...bullets)
          mergedFrags += 1
        } else if (role || bullets.length) {
          if (!existingProjNames.has(role.toLowerCase())) {
            existingProjNames.add(role.toLowerCase())
            newProjects.push({
              name: role || 'Project',
              tech: '',
              link: [exp.start, exp.end].filter(Boolean).join(' - '),
              bullets,
            })
            movedProjects += 1
          }
        }
      }
      return { ...cur, experience: cleanExps, projects: newProjects }
    })
    onNotify(
      `Cleaned Experience: kept company roles only (${mergedFrags} line wrap(s) merged, ${movedProjects} moved to Projects).`,
      'ok',
    )
  }

  function applyBulletSuggestion(upd, key) {
    updateDraft((cur) => {
      const list = [...(cur[upd.section] || [])]
      const entry = list[upd.entry_index]
      if (!entry) return cur
      const bullets = [...(entry.bullets || [])]
      if (upd.bullet_index < 0 || upd.bullet_index >= bullets.length) return cur
      bullets[upd.bullet_index] = upd.improved
      list[upd.entry_index] = { ...entry, bullets }
      return { ...cur, [upd.section]: list }
    })
    setAppliedBullets((prev) => ({ ...prev, [key]: true }))
  }

  function applyAllSuggestions() {
    if (!tailorResult) return
    updateDraft((cur) => {
      let next = { ...cur }
      if (tailorResult.suggested_summary) {
        next.summary = tailorResult.suggested_summary
      }
      if (tailorResult.suggested_skills?.length) {
        const skills = [...(next.skills || [])]
        if (skills.length === 0) skills.push({ category: 'Technical Skills', items: [] })
        const existingLower = new Set(skills.flatMap((g) => (g.items || []).map((x) => x.toLowerCase())))
        const toAdd = tailorResult.suggested_skills.filter((s) => !existingLower.has(s.toLowerCase()))
        if (toAdd.length) {
          skills[0] = { ...skills[0], items: [...(skills[0].items || []), ...toAdd] }
        }
        next.skills = skills
      }
      for (const upd of tailorResult.bullet_updates || []) {
        const list = [...(next[upd.section] || [])]
        const entry = list[upd.entry_index]
        if (entry && upd.bullet_index >= 0 && upd.bullet_index < (entry.bullets || []).length) {
          const bullets = [...entry.bullets]
          bullets[upd.bullet_index] = upd.improved
          list[upd.entry_index] = { ...entry, bullets }
          next[upd.section] = list
        }
      }
      return next
    })
    const allKeys = {}
    ;(tailorResult.bullet_updates || []).forEach((_, i) => { allKeys[i] = true })
    setAppliedBullets(allKeys)
    onNotify('Applied all AI suggestions to your resume draft!', 'ok')
  }

  if (!draft) {
    return (
      <div className="card" style={{ padding: 28, textAlign: 'center', color: 'var(--muted)' }}>
        Loading Resume Editor...
      </div>
    )
  }

  const p = draft.personal || {}
  const score = ats?.overall_score ?? null
  const scoreTier = score === null ? '' : score >= 80 ? 'high' : score >= 60 ? 'mid' : 'bounce'
  const hasAiKey = Boolean(profile?.keys?.gemini_key_set || profile?.keys?.anthropic_key_set)

  const sectionTabs = [
    { id: 'personal', label: 'Header' },
    { id: 'summary', label: 'Summary' },
    { id: 'skills', label: `Skills (${(draft.skills || []).reduce((a, g) => a + (g.items?.length || 0), 0)})` },
    { id: 'experience', label: `Experience (${(draft.experience || []).length})` },
    { id: 'projects', label: `Projects (${(draft.projects || []).length})` },
    { id: 'education', label: `Education (${(draft.education || []).length})` },
    { id: 'certifications', label: `Certs (${(draft.certifications || []).length})` },
    { id: 'latex', label: 'Overleaf LaTeX (.tex)', icon: Code2 },
    { id: 'tailor', label: 'AI Tailor & JD', icon: Sparkles },
  ]

  const statusIcon = (st) => {
    if (st === 'pass') return <CheckCircle2 size={14} color="var(--green)" style={{ flexShrink: 0, marginTop: 2 }} />
    if (st === 'warn') return <AlertTriangle size={14} color="var(--amber)" style={{ flexShrink: 0, marginTop: 2 }} />
    return <XCircle size={14} color="var(--red)" style={{ flexShrink: 0, marginTop: 2 }} />
  }

  const contactLine = [p.email, p.phone, p.location, ...(p.links || [])].filter(Boolean)

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      {/* Top Action Bar */}
      <div className="card">
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
          <div>
            <h3 style={{ margin: '0 0 4px', display: 'flex', alignItems: 'center', gap: 8 }}>
              <FilePenLine size={19} /> Resume Editor & ATS Builder
              {dirty && <span className="pill mid" style={{ fontSize: '0.72rem' }}>Unsaved edits</span>}
            </h3>
            <div style={{ fontSize: '0.82rem', color: 'var(--muted)' }}>
              Active resume used by Autopilot & emails: <strong>{activeFile || 'Not set yet'}</strong>
            </div>
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
            <button type="button" className="btn sm" disabled={!!busy} onClick={handleReimport} title="Re-parse your currently uploaded resume & profile">
              <RotateCcw size={13} /> {busy === 'reimport' ? 'Importing...' : 'Re-import'}
            </button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={handleSaveDraft}>
              <Save size={13} /> {busy === 'save' ? 'Saving...' : 'Save Draft'}
            </button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleExport('pdf')}>
              <Download size={13} /> {busy === 'export_pdf' ? 'Exporting...' : 'PDF'}
            </button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleExport('docx')}>
              <FileText size={13} /> {busy === 'export_docx' ? 'Exporting...' : 'DOCX'}
            </button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleExport('tex')} title="Download compilable Overleaf .tex source">
              <Code2 size={13} /> {busy === 'export_tex' ? 'Exporting...' : '.TEX'}
            </button>
            <button
              type="button"
              className="btn green"
              disabled={!!busy}
              onClick={() => handlePublish('pdf')}
              title="Generates a fresh ATS-friendly PDF and sets it as your active PingHR resume"
            >
              <Check size={14} /> {busy === 'publish' ? 'Activating...' : 'Save & Activate PDF'}
            </button>
          </div>
        </div>

        {/* Template & Accent Row */}
        <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 12, marginTop: 12, paddingTop: 12, borderTop: '1px solid var(--border)' }}>
          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: '0.8rem', color: 'var(--muted)', fontWeight: 600 }}>Template:</span>
            {TEMPLATES.map((t) => (
              <button
                key={t.id}
                type="button"
                className={`btn sm ${draft.template === t.id ? 'primary' : ''}`}
                onClick={() => updateDraft((cur) => ({ ...cur, template: t.id }))}
              >
                {t.label}
              </button>
            ))}
          </div>

          <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ fontSize: '0.8rem', color: 'var(--muted)', fontWeight: 600 }}>Accent:</span>
              {ACCENTS.map((c) => (
                <button
                  key={c.hex}
                  type="button"
                  title={c.label}
                  onClick={() => updateDraft((cur) => ({ ...cur, accent_color: c.hex }))}
                  style={{
                    width: 20,
                    height: 20,
                    borderRadius: '50%',
                    background: c.hex,
                    border: draft.accent_color === c.hex ? '2px solid var(--text)' : '2px solid transparent',
                    boxShadow: draft.accent_color === c.hex ? '0 0 0 2px var(--accent)' : 'none',
                    cursor: 'pointer',
                    padding: 0,
                  }}
                />
              ))}
            </div>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.78rem', color: 'var(--muted)', cursor: 'pointer' }}>
              <input type="checkbox" checked={syncProfile} onChange={(e) => setSyncProfile(e.target.checked)} />
              Sync header & summary to Profile on Activate
            </label>
          </div>
        </div>
      </div>

      {/* Main Split-Pane Editor + Live Preview */}
      <div className="resume-split">
        {/* Left Pane: Structured Editor */}
        <div className="card resume-editor-pane">
          <div className="resume-sec-tabs">
            {sectionTabs.map((t) => {
              const Icon = t.icon
              return (
                <button
                  key={t.id}
                  type="button"
                  className={`resume-sec-pill ${section === t.id ? 'active' : ''}`}
                  onClick={() => {
                    setSection(t.id)
                    if (t.id === 'latex' && (!latexCode || !latexDirty)) {
                      syncDraftToLatex(draft, true)
                    }
                  }}
                >
                  {Icon && <Icon size={13} />}
                  {t.label}
                </button>
              )
            })}
          </div>

          {/* 1. HEADER / PERSONAL */}
          {section === 'personal' && (
            <div style={{ display: 'grid', gap: 10 }}>
              <div className="grid-2">
                <div className="field" style={{ marginBottom: 0 }}>
                  <label className="field-label">Full Name</label>
                  <input
                    className="input"
                    value={p.full_name || ''}
                    onChange={(e) => updateDraft((c) => ({ ...c, personal: { ...c.personal, full_name: e.target.value } }))}
                    placeholder="Alex Morgan"
                  />
                </div>
                <div className="field" style={{ marginBottom: 0 }}>
                  <label className="field-label">Headline / Target Role</label>
                  <input
                    className="input"
                    value={p.headline || ''}
                    onChange={(e) => updateDraft((c) => ({ ...c, personal: { ...c.personal, headline: e.target.value } }))}
                    placeholder="Full Stack Software Engineer"
                  />
                </div>
                <div className="field" style={{ marginBottom: 0 }}>
                  <label className="field-label">Email</label>
                  <input
                    className="input"
                    value={p.email || ''}
                    onChange={(e) => updateDraft((c) => ({ ...c, personal: { ...c.personal, email: e.target.value } }))}
                    placeholder="you@example.com"
                  />
                </div>
                <div className="field" style={{ marginBottom: 0 }}>
                  <label className="field-label">Phone</label>
                  <input
                    className="input"
                    value={p.phone || ''}
                    onChange={(e) => updateDraft((c) => ({ ...c, personal: { ...c.personal, phone: e.target.value } }))}
                    placeholder="+91 98765 43210"
                  />
                </div>
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label">Location</label>
                <input
                  className="input"
                  value={p.location || ''}
                  onChange={(e) => updateDraft((c) => ({ ...c, personal: { ...c.personal, location: e.target.value } }))}
                  placeholder="Kochi, India (Open to Remote)"
                />
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label">Links (GitHub, LinkedIn, Portfolio — one per line)</label>
                <textarea
                  className="input"
                  rows={3}
                  value={(p.links || []).join('\n')}
                  onChange={(e) =>
                    updateDraft((c) => ({
                      ...c,
                      personal: { ...c.personal, links: e.target.value.split('\n').map((x) => x.trim()).filter(Boolean) },
                    }))
                  }
                  placeholder={'https://github.com/username\nhttps://linkedin.com/in/username'}
                />
              </div>
            </div>
          )}

          {/* 2. SUMMARY */}
          {section === 'summary' && (
            <div>
              <label className="field-label">Professional Summary (2–4 concise lines, avoid "I / my")</label>
              <textarea
                className="input"
                rows={6}
                value={draft.summary || ''}
                onChange={(e) => updateDraft((c) => ({ ...c, summary: e.target.value }))}
                placeholder="Results-driven Software Engineer experienced in Python, FastAPI, and React..."
              />
              <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 8, fontSize: '0.78rem', color: 'var(--muted)' }}>
                <span>{(draft.summary || '').trim().split(/\s+/).filter(Boolean).length} words</span>
                <button type="button" className="btn sm" onClick={() => setSection('tailor')}>
                  <Sparkles size={12} /> Polish with AI Tailor
                </button>
              </div>
            </div>
          )}

          {/* 3. SKILLS */}
          {section === 'skills' && (
            <div style={{ display: 'grid', gap: 10 }}>
              {(draft.skills || []).map((grp, idx) => (
                <div key={idx} className="resume-item-box">
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8 }}>
                    <input
                      className="input"
                      style={{ fontWeight: 600 }}
                      placeholder="Category (e.g. Languages, Frameworks, Cloud)"
                      value={grp.category || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const skills = [...c.skills]
                          skills[idx] = { ...skills[idx], category: e.target.value }
                          return { ...c, skills }
                        })
                      }
                    />
                    <button
                      type="button"
                      className="btn sm red"
                      onClick={() => updateDraft((c) => ({ ...c, skills: c.skills.filter((_, i) => i !== idx) }))}
                      title="Delete group"
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                  <label className="field-label">Skills (comma-separated)</label>
                  <input
                    className="input"
                    value={(grp.items || []).join(', ')}
                    onChange={(e) =>
                      updateDraft((c) => {
                        const skills = [...c.skills]
                        skills[idx] = {
                          ...skills[idx],
                          items: e.target.value.split(',').map((x) => x.trim()).filter(Boolean),
                        }
                        return { ...c, skills }
                      })
                    }
                    placeholder="Python, FastAPI, React, PostgreSQL, Docker"
                  />
                </div>
              ))}

              <button
                type="button"
                className="btn"
                onClick={() =>
                  updateDraft((c) => ({
                    ...c,
                    skills: [...(c.skills || []), { category: 'Tools & Platforms', items: [] }],
                  }))
                }
              >
                <Plus size={14} /> Add Skill Group
              </button>
            </div>
          )}

          {/* 4. EXPERIENCE */}
          {section === 'experience' && (
            <div style={{ display: 'grid', gap: 12 }}>
              {(draft.experience || []).some((e) => !(e.company || '').trim()) && (
                <div className="banner warn" style={{ display: 'grid', gap: 8, marginBottom: 2 }}>
                  <div style={{ fontSize: '0.82rem' }}>
                    <strong>
                      {(draft.experience || []).filter((e) => !(e.company || '').trim()).length} Experience item(s) have no Company Name.
                    </strong>{' '}
                    Real experiences have a company name; broken wrapped lines or projects below can be fixed automatically.
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                    <button type="button" className="btn sm primary" onClick={cleanNoCompanyExperiences}>
                      <Wand2 size={12} /> Keep Company Experiences Only → Move Rest to Projects
                    </button>
                    <button type="button" className="btn sm" disabled={!!busy} onClick={handleReimport}>
                      <RotateCcw size={12} /> Re-import Cleanly from Uploaded PDF
                    </button>
                  </div>
                </div>
              )}
              {(draft.experience || []).map((exp, idx) => (
                <div key={idx} className="resume-item-box">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <strong style={{ fontSize: '0.86rem' }}>
                      {exp.role || exp.company ? `${exp.role || 'Role'}${exp.company ? ` @ ${exp.company}` : ''}` : `Experience #${idx + 1}`}
                    </strong>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <button type="button" className="btn sm" disabled={idx === 0} onClick={() => updateDraft((c) => ({ ...c, experience: moveItem(c.experience, idx, -1) }))}>
                        <ArrowUp size={12} />
                      </button>
                      <button type="button" className="btn sm" disabled={idx === draft.experience.length - 1} onClick={() => updateDraft((c) => ({ ...c, experience: moveItem(c.experience, idx, 1) }))}>
                        <ArrowDown size={12} />
                      </button>
                      <button type="button" className="btn sm red" onClick={() => updateDraft((c) => ({ ...c, experience: c.experience.filter((_, i) => i !== idx) }))}>
                        <Trash2 size={12} />
                      </button>
                    </div>
                  </div>

                  <div className="grid-2" style={{ marginBottom: 8 }}>
                    <input
                      className="input"
                      placeholder="Job Title / Role"
                      value={exp.role || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.experience]
                          list[idx] = { ...list[idx], role: e.target.value }
                          return { ...c, experience: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Company Name"
                      value={exp.company || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.experience]
                          list[idx] = { ...list[idx], company: e.target.value }
                          return { ...c, experience: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Location (e.g. Remote / Bengaluru)"
                      value={exp.location || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.experience]
                          list[idx] = { ...list[idx], location: e.target.value }
                          return { ...c, experience: list }
                        })
                      }
                    />
                    <div className="resume-two-col">
                      <input
                        className="input"
                        placeholder="Start (Jan 2024)"
                        value={exp.start || ''}
                        onChange={(e) =>
                          updateDraft((c) => {
                            const list = [...c.experience]
                            list[idx] = { ...list[idx], start: e.target.value }
                            return { ...c, experience: list }
                          })
                        }
                      />
                      <input
                        className="input"
                        placeholder="End (Present)"
                        value={exp.end || ''}
                        onChange={(e) =>
                          updateDraft((c) => {
                            const list = [...c.experience]
                            list[idx] = { ...list[idx], end: e.target.value }
                            return { ...c, experience: list }
                          })
                        }
                      />
                    </div>
                  </div>

                  <label className="field-label">Achievement Bullets (start with action verbs + metrics)</label>
                  <div style={{ display: 'grid', gap: 6 }}>
                    {(exp.bullets || []).map((b, bIdx) => (
                      <div key={bIdx} style={{ display: 'flex', gap: 6 }}>
                        <textarea
                          className="input"
                          rows={2}
                          value={b}
                          onChange={(e) =>
                            updateDraft((c) => {
                              const list = [...c.experience]
                              const bullets = [...(list[idx].bullets || [])]
                              bullets[bIdx] = e.target.value
                              list[idx] = { ...list[idx], bullets }
                              return { ...c, experience: list }
                            })
                          }
                          placeholder="Built REST API endpoints reducing latency by 35%..."
                        />
                        <button
                          type="button"
                          className="btn sm red"
                          style={{ alignSelf: 'flex-start' }}
                          onClick={() =>
                            updateDraft((c) => {
                              const list = [...c.experience]
                              list[idx] = { ...list[idx], bullets: list[idx].bullets.filter((_, j) => j !== bIdx) }
                              return { ...c, experience: list }
                            })
                          }
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    ))}
                    <button
                      type="button"
                      className="btn sm"
                      style={{ justifySelf: 'start' }}
                      onClick={() =>
                        updateDraft((c) => {
                          const list = [...c.experience]
                          list[idx] = { ...list[idx], bullets: [...(list[idx].bullets || []), ''] }
                          return { ...c, experience: list }
                        })
                      }
                    >
                      <Plus size={12} /> Add Bullet
                    </button>
                  </div>
                </div>
              ))}

              <button
                type="button"
                className="btn"
                onClick={() =>
                  updateDraft((c) => ({
                    ...c,
                    experience: [
                      ...(c.experience || []),
                      { role: '', company: '', location: '', start: '', end: 'Present', bullets: [''] },
                    ],
                  }))
                }
              >
                <Plus size={14} /> Add Experience
              </button>
            </div>
          )}

          {/* 5. PROJECTS */}
          {section === 'projects' && (
            <div style={{ display: 'grid', gap: 12 }}>
              {(draft.projects || []).map((pr, idx) => (
                <div key={idx} className="resume-item-box">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <strong style={{ fontSize: '0.86rem' }}>{pr.name || `Project #${idx + 1}`}</strong>
                    <div style={{ display: 'flex', gap: 4 }}>
                      <button type="button" className="btn sm" disabled={idx === 0} onClick={() => updateDraft((c) => ({ ...c, projects: moveItem(c.projects, idx, -1) }))}>
                        <ArrowUp size={12} />
                      </button>
                      <button type="button" className="btn sm" disabled={idx === draft.projects.length - 1} onClick={() => updateDraft((c) => ({ ...c, projects: moveItem(c.projects, idx, 1) }))}>
                        <ArrowDown size={12} />
                      </button>
                      <button type="button" className="btn sm red" onClick={() => updateDraft((c) => ({ ...c, projects: c.projects.filter((_, i) => i !== idx) }))}>
                        <Trash2 size={12} />
                      </button>
                    </div>
                  </div>
                  <div className="grid-2" style={{ marginBottom: 8 }}>
                    <input
                      className="input"
                      placeholder="Project Name"
                      value={pr.name || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.projects]
                          list[idx] = { ...list[idx], name: e.target.value }
                          return { ...c, projects: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Tech Stack (Python, React, PostgreSQL)"
                      value={pr.tech || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.projects]
                          list[idx] = { ...list[idx], tech: e.target.value }
                          return { ...c, projects: list }
                        })
                      }
                    />
                  </div>
                  <input
                    className="input"
                    style={{ marginBottom: 8 }}
                    placeholder="GitHub / Live URL (optional)"
                    value={pr.link || ''}
                    onChange={(e) =>
                      updateDraft((c) => {
                        const list = [...c.projects]
                        list[idx] = { ...list[idx], link: e.target.value }
                        return { ...c, projects: list }
                      })
                    }
                  />
                  <label className="field-label">Highlights / Bullets</label>
                  <div style={{ display: 'grid', gap: 6 }}>
                    {(pr.bullets || []).map((b, bIdx) => (
                      <div key={bIdx} style={{ display: 'flex', gap: 6 }}>
                        <textarea
                          className="input"
                          rows={2}
                          value={b}
                          onChange={(e) =>
                            updateDraft((c) => {
                              const list = [...c.projects]
                              const bullets = [...(list[idx].bullets || [])]
                              bullets[bIdx] = e.target.value
                              list[idx] = { ...list[idx], bullets }
                              return { ...c, projects: list }
                            })
                          }
                          placeholder="Engineered automated pipeline processing 500+ records/min..."
                        />
                        <button
                          type="button"
                          className="btn sm red"
                          style={{ alignSelf: 'flex-start' }}
                          onClick={() =>
                            updateDraft((c) => {
                              const list = [...c.projects]
                              list[idx] = { ...list[idx], bullets: list[idx].bullets.filter((_, j) => j !== bIdx) }
                              return { ...c, projects: list }
                            })
                          }
                        >
                          <Trash2 size={12} />
                        </button>
                      </div>
                    ))}
                    <button
                      type="button"
                      className="btn sm"
                      style={{ justifySelf: 'start' }}
                      onClick={() =>
                        updateDraft((c) => {
                          const list = [...c.projects]
                          list[idx] = { ...list[idx], bullets: [...(list[idx].bullets || []), ''] }
                          return { ...c, projects: list }
                        })
                      }
                    >
                      <Plus size={12} /> Add Bullet
                    </button>
                  </div>
                </div>
              ))}

              <button
                type="button"
                className="btn"
                onClick={() =>
                  updateDraft((c) => ({
                    ...c,
                    projects: [...(c.projects || []), { name: '', tech: '', link: '', bullets: [''] }],
                  }))
                }
              >
                <Plus size={14} /> Add Project
              </button>
            </div>
          )}

          {/* 6. EDUCATION */}
          {section === 'education' && (
            <div style={{ display: 'grid', gap: 12 }}>
              {(draft.education || []).map((ed, idx) => (
                <div key={idx} className="resume-item-box">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <strong style={{ fontSize: '0.86rem' }}>{ed.degree || ed.school || `Education #${idx + 1}`}</strong>
                    <button type="button" className="btn sm red" onClick={() => updateDraft((c) => ({ ...c, education: c.education.filter((_, i) => i !== idx) }))}>
                      <Trash2 size={12} />
                    </button>
                  </div>
                  <div className="grid-2" style={{ marginBottom: 8 }}>
                    <input
                      className="input"
                      placeholder="Degree (e.g. B.Tech in Computer Science)"
                      value={ed.degree || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.education]
                          list[idx] = { ...list[idx], degree: e.target.value }
                          return { ...c, education: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="University / College"
                      value={ed.school || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.education]
                          list[idx] = { ...list[idx], school: e.target.value }
                          return { ...c, education: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Location"
                      value={ed.location || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.education]
                          list[idx] = { ...list[idx], location: e.target.value }
                          return { ...c, education: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Dates (e.g. 2020 - 2024)"
                      value={ed.dates || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.education]
                          list[idx] = { ...list[idx], dates: e.target.value }
                          return { ...c, education: list }
                        })
                      }
                    />
                  </div>
                  <input
                    className="input"
                    placeholder="GPA / Honors / Relevant Coursework (optional)"
                    value={ed.details || ''}
                    onChange={(e) =>
                      updateDraft((c) => {
                        const list = [...c.education]
                        list[idx] = { ...list[idx], details: e.target.value }
                        return { ...c, education: list }
                      })
                    }
                  />
                </div>
              ))}

              <button
                type="button"
                className="btn"
                onClick={() =>
                  updateDraft((c) => ({
                    ...c,
                    education: [...(c.education || []), { degree: '', school: '', location: '', dates: '', details: '' }],
                  }))
                }
              >
                <Plus size={14} /> Add Education
              </button>
            </div>
          )}

          {/* 7. CERTIFICATIONS */}
          {section === 'certifications' && (
            <div style={{ display: 'grid', gap: 10 }}>
              {(draft.certifications || []).map((cert, idx) => (
                <div key={idx} className="resume-item-box">
                  <div className="resume-cert-row">
                    <input
                      className="input"
                      placeholder="Certification / Award Name"
                      value={cert.name || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.certifications]
                          list[idx] = { ...list[idx], name: e.target.value }
                          return { ...c, certifications: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Issuer (AWS, Coursera...)"
                      value={cert.issuer || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.certifications]
                          list[idx] = { ...list[idx], issuer: e.target.value }
                          return { ...c, certifications: list }
                        })
                      }
                    />
                    <input
                      className="input"
                      placeholder="Year"
                      value={cert.date || ''}
                      onChange={(e) =>
                        updateDraft((c) => {
                          const list = [...c.certifications]
                          list[idx] = { ...list[idx], date: e.target.value }
                          return { ...c, certifications: list }
                        })
                      }
                    />
                    <button type="button" className="btn sm red" onClick={() => updateDraft((c) => ({ ...c, certifications: c.certifications.filter((_, i) => i !== idx) }))}>
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
              ))}
              <button
                type="button"
                className="btn"
                onClick={() =>
                  updateDraft((c) => ({
                    ...c,
                    certifications: [...(c.certifications || []), { name: '', issuer: '', date: '' }],
                  }))
                }
              >
                <Plus size={14} /> Add Certification
              </button>
            </div>
          )}

          {/* 8. OVERLEAF LATEX (.TEX) TWO-WAY CODE EDITOR */}
          {section === 'latex' && (
            <div style={{ display: 'grid', gap: 12 }}>
              <div className="banner ok" style={{ fontSize: '0.8rem', lineHeight: 1.45 }}>
                <strong>Overleaf LaTeX Two-Way Sync:</strong> Supports Jake&apos;s Resume macros (
                <code>\section</code>, <code>\resumeSubheading</code>, <code>\resumeProjectHeading</code>, <code>\resumeItem</code>
                ) with <code>hyphenat</code> disabled for clean 1-page ATS parsing.
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                <label className="btn sm" style={{ cursor: 'pointer' }}>
                  <FileUp size={13} /> Import .tex
                  <input
                    type="file"
                    accept=".tex,.txt"
                    style={{ display: 'none' }}
                    onChange={(e) => handleUploadTexFile(e.target.files?.[0])}
                  />
                </label>
                <button type="button" className="btn sm" disabled={!!busy} onClick={() => syncDraftToLatex(draft, false)}>
                  <RefreshCw size={13} /> {busy === 'latex_gen' ? 'Syncing...' : 'Generate from Draft'}
                </button>
                <button type="button" className="btn sm primary" disabled={!!busy} onClick={() => applyLatexToDraft()}>
                  <Check size={13} /> {busy === 'latex_parse' ? 'Parsing...' : 'Apply .tex → Draft & Check ATS'}
                </button>
                <button type="button" className="btn sm" disabled={!latexCode} onClick={copyLatexCode}>
                  <Copy size={13} /> Copy .tex
                </button>
                <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleExport('tex')}>
                  <Download size={13} /> Download .tex
                </button>
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label className="field-label">
                  Overleaf <code>main.tex</code> Source {latexDirty && <span className="pill mid" style={{ marginLeft: 6 }}>Edited</span>}
                </label>
                <textarea
                  className="input"
                  rows={18}
                  spellCheck={false}
                  value={latexCode}
                  onChange={(e) => {
                    setLatexCode(e.target.value)
                    setLatexDirty(true)
                  }}
                  placeholder="Paste your Overleaf LaTeX resume (.tex) here and click Apply .tex -> Draft & Check ATS..."
                  style={{
                    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
                    fontSize: '0.78rem',
                    lineHeight: 1.42,
                    width: '100%',
                    maxWidth: '100%',
                    boxSizing: 'border-box',
                  }}
                />
              </div>
            </div>
          )}

          {/* 9. AI TAILOR & JD MATCH */}
          {section === 'tailor' && (
            <div style={{ display: 'grid', gap: 12 }}>
              <div className="resume-item-box">
                <label className="field-label">Target Job (optional — pick from your PingHR queue or paste any JD)</label>
                <select
                  className="input"
                  style={{ marginBottom: 8 }}
                  value={selectedJobId}
                  onChange={(e) => setSelectedJobId(e.target.value)}
                >
                  <option value="">General ATS Polish (no specific job)</option>
                  {jobs.slice(0, 60).map((j) => (
                    <option key={j.id} value={j.id}>
                      [{j.score}%] {j.title} — {j.company}
                    </option>
                  ))}
                </select>
                <textarea
                  className="input"
                  rows={3}
                  placeholder="Or paste a custom Job Description here to match missing keywords and tailor bullets..."
                  value={jobDesc}
                  onChange={(e) => setJobDesc(e.target.value)}
                />

                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 10 }}>
                  <button type="button" className="btn primary" disabled={!!busy} onClick={() => handleAiTailor('tailor')}>
                    <Wand2 size={14} /> {busy === 'ai' ? 'Tailoring...' : (hasAiKey ? 'AI Polish & Tailor' : 'Smart ATS Polish & Tailor')}
                  </button>
                  <button type="button" className="btn" disabled={!!busy} onClick={() => runAtsPreview(draft, false)}>
                    <FileCheck2 size={14} /> {busy === 'ats' ? 'Checking...' : 'Check JD Match'}
                  </button>
                </div>
                {!hasAiKey && (
                  <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginTop: 6 }}>
                    Tip: Runs Smart ATS Optimizer locally for free. Add a Gemini or Claude key in Settings & Keys for deeper AI bullet rewrites.
                  </div>
                )}
              </div>

              {ats?.jd_match && (
                <div className="resume-item-box">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                    <strong style={{ fontSize: '0.88rem' }}>JD Keyword Match</strong>
                    <span className={`pill ${ats.jd_match.score >= 70 ? 'high' : ats.jd_match.score >= 40 ? 'mid' : 'bounce'}`}>
                      {ats.jd_match.score}% ({ats.jd_match.matched_keywords.length}/{ats.jd_match.total_keywords})
                    </span>
                  </div>
                  {ats.jd_match.missing_keywords?.length > 0 && (
                    <div style={{ marginBottom: 8 }}>
                      <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginBottom: 5 }}>
                        Missing keywords — click any skill you genuinely know to add it to your Skills:
                      </div>
                      <div className="chip-grid">
                        {ats.jd_match.missing_keywords.map((kw) => (
                          <button key={kw} type="button" className="pill bounce" style={{ cursor: 'pointer' }} onClick={() => addSkillKeyword(kw)}>
                            <Plus size={11} /> {kw}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                  {ats.jd_match.matched_keywords?.length > 0 && (
                    <div className="chip-grid">
                      {ats.jd_match.matched_keywords.slice(0, 14).map((kw) => (
                        <span key={kw} className="pill high">{kw}</span>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {tailorResult && (
                <div className="resume-item-box" style={{ display: 'grid', gap: 10 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                    <strong style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <Sparkles size={15} color="var(--accent-2)" />
                      Suggestions ({tailorResult.engine === 'smart_local' ? 'Smart ATS Optimizer' : tailorResult.engine.toUpperCase()})
                    </strong>
                    {(tailorResult.suggested_summary || tailorResult.bullet_updates?.length > 0 || tailorResult.suggested_skills?.length > 0) && (
                      <button type="button" className="btn sm green" onClick={applyAllSuggestions}>
                        <Check size={12} /> Apply All
                      </button>
                    )}
                  </div>

                  {tailorResult.notes?.length > 0 && (
                    <ul style={{ margin: 0, paddingLeft: 18, fontSize: '0.82rem', color: 'var(--muted)' }}>
                      {tailorResult.notes.map((n, i) => <li key={i}>{n}</li>)}
                    </ul>
                  )}

                  {tailorResult.suggested_summary && (
                    <div style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 8, padding: 10 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                        <span style={{ fontSize: '0.78rem', fontWeight: 700, color: 'var(--accent-2)' }}>Improved Summary</span>
                        <button
                          type="button"
                          className="btn sm primary"
                          onClick={() => {
                            updateDraft((c) => ({ ...c, summary: tailorResult.suggested_summary }))
                            onNotify('Applied improved summary.', 'ok')
                          }}
                        >
                          Apply Summary
                        </button>
                      </div>
                      <div style={{ fontSize: '0.84rem' }}>{tailorResult.suggested_summary}</div>
                    </div>
                  )}

                  {tailorResult.suggested_skills?.length > 0 && (
                    <div>
                      <div style={{ fontSize: '0.78rem', fontWeight: 700, color: 'var(--muted)', marginBottom: 6 }}>
                        Suggested Skills to Add (click to add):
                      </div>
                      <div className="chip-grid">
                        {tailorResult.suggested_skills.map((sk) => (
                          <button key={sk} type="button" className="pill mid" style={{ cursor: 'pointer' }} onClick={() => addSkillKeyword(sk)}>
                            <Plus size={11} /> {sk}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {tailorResult.bullet_updates?.length > 0 && (
                    <div style={{ display: 'grid', gap: 8 }}>
                      <div style={{ fontSize: '0.78rem', fontWeight: 700, color: 'var(--muted)' }}>Bullet Rewrites:</div>
                      {tailorResult.bullet_updates.map((u, idx) => (
                        <div key={idx} style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 8, padding: 10 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 5 }}>
                            <span style={{ fontSize: '0.75rem', fontWeight: 700, color: 'var(--muted)' }}>{u.entry_label}</span>
                            <button
                              type="button"
                              className={`btn sm ${appliedBullets[idx] ? 'green' : 'primary'}`}
                              disabled={!!appliedBullets[idx]}
                              onClick={() => applyBulletSuggestion(u, idx)}
                            >
                              {appliedBullets[idx] ? <><Check size={12} /> Applied</> : 'Apply'}
                            </button>
                          </div>
                          <div style={{ fontSize: '0.78rem', color: 'var(--muted)', textDecoration: 'line-through', marginBottom: 4 }}>{u.original}</div>
                          <div style={{ fontSize: '0.84rem', color: 'var(--text)', marginBottom: 4 }}>{u.improved}</div>
                          {u.reason && <div style={{ fontSize: '0.74rem', color: 'var(--accent-2)' }}>{u.reason}</div>}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Right Pane: Live ATS Meter + Paper Preview */}
        <div className="resume-preview-col">
          {/* Live ATS Health Strip */}
          <div className="card" style={{ padding: '12px 14px' }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span className={`pill ${ats?.ats_friendly === false ? 'bounce' : scoreTier}`} style={{ fontSize: '0.84rem', padding: '4px 10px' }}>
                  ATS: {score !== null ? `${score}/100` : '--'} {ats?.grade ? `• ${ats.grade}` : ''}
                </span>
                {ats && (
                  <span className={`pill ${ats.ats_friendly === false ? 'bounce' : 'high'}`} style={{ fontSize: '0.74rem' }}>
                    {ats.ats_friendly === false ? 'Format/Date Blocker' : 'ATS-Friendly ✓'}
                  </span>
                )}
                {ats?.stats && (
                  <span style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
                    {ats.stats.word_count} words · {ats.stats.bullet_count} bullets · {ats.stats.metric_count} metrics · {ats.stats.skills_detected?.length || 0} skills
                  </span>
                )}
              </div>
              <div style={{ display: 'flex', gap: 6 }}>
                <button type="button" className="btn sm" onClick={() => setShowChecks((v) => !v)}>
                  {showChecks ? 'Hide Checks' : `Checks (${(ats?.checks || []).filter((c) => c.status !== 'pass').length} tips)`}
                </button>
                <button type="button" className="btn sm" disabled={!!busy} onClick={() => runAtsPreview(draft, false)} title="Recalculate live ATS score">
                  <RefreshCw size={12} />
                </button>
              </div>
            </div>

            {showChecks && ats?.checks && (
              <div style={{ display: 'grid', gap: 6, marginTop: 10, maxHeight: 220, overflowY: 'auto' }}>
                {[...ats.checks]
                  .sort((a, b) => (a.status === 'critical' ? -1 : a.status === 'warn' && b.status === 'pass' ? -1 : 1))
                  .map((chk, idx) => (
                    <div key={idx} className="ats-check-row" style={{ padding: '7px 10px' }}>
                      {statusIcon(chk.status)}
                      <div style={{ fontSize: '0.78rem' }}>
                        <strong>{chk.title}</strong>
                        <div style={{ color: 'var(--muted)' }}>{chk.detail}</div>
                      </div>
                    </div>
                  ))}
              </div>
            )}
          </div>

          {/* Live Resume Paper Preview */}
          <div className="resume-paper-wrap">
            <div
              className={`resume-paper tpl-${draft.template}`}
              style={{ '--paper-accent': draft.accent_color || '#1e3a8a' }}
            >
              {/* Header */}
              <div className="rp-header">
                <div className="rp-name">{p.full_name || 'Your Full Name'}</div>
                {p.headline && <div className="rp-headline">{p.headline}</div>}
                {contactLine.length > 0 && (
                  <div className="rp-contact">{contactLine.join('  |  ')}</div>
                )}
              </div>

              {/* Summary */}
              {draft.summary && (
                <div className="rp-section">
                  <div className="rp-sec-title">Summary</div>
                  <p className="rp-text">{draft.summary}</p>
                </div>
              )}

              {/* Skills */}
              {(draft.skills || []).some((g) => g.items?.length) && (
                <div className="rp-section">
                  <div className="rp-sec-title">Technical Skills</div>
                  {(draft.skills || []).filter((g) => g.items?.length).map((g, i) => (
                    <div key={i} className="rp-skill-line">
                      <strong>{g.category}: </strong>
                      <span>{g.items.join(', ')}</span>
                    </div>
                  ))}
                </div>
              )}

              {/* Experience */}
              {(draft.experience || []).some((e) => e.role || e.company || e.bullets?.some(Boolean)) && (
                <div className="rp-section">
                  <div className="rp-sec-title">Experience</div>
                  {(draft.experience || []).map((e, i) => {
                    const dates = [e.start, e.end].filter(Boolean).join(' – ')
                    const meta = [e.location, dates].filter(Boolean).join(' | ')
                    return (
                      <div key={i} className="rp-entry">
                        <div className="rp-entry-head">
                          <span className="rp-entry-title">
                            {[e.role, e.company].filter(Boolean).join(' — ')}
                          </span>
                          {meta && <span className="rp-entry-meta">{meta}</span>}
                        </div>
                        {(e.bullets || []).filter(Boolean).length > 0 && (
                          <ul className="rp-bullets">
                            {(e.bullets || []).filter(Boolean).map((b, j) => <li key={j}>{b}</li>)}
                          </ul>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}

              {/* Projects */}
              {(draft.projects || []).some((pr) => pr.name || pr.bullets?.some(Boolean)) && (
                <div className="rp-section">
                  <div className="rp-sec-title">Projects</div>
                  {(draft.projects || []).map((pr, i) => (
                    <div key={i} className="rp-entry">
                      <div className="rp-entry-head">
                        <span className="rp-entry-title">
                          {pr.name}{pr.tech ? <span className="rp-tech"> ({pr.tech})</span> : ''}
                        </span>
                        {pr.link && <span className="rp-entry-meta">{pr.link}</span>}
                      </div>
                      {(pr.bullets || []).filter(Boolean).length > 0 && (
                        <ul className="rp-bullets">
                          {(pr.bullets || []).filter(Boolean).map((b, j) => <li key={j}>{b}</li>)}
                        </ul>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {/* Education */}
              {(draft.education || []).some((ed) => ed.degree || ed.school) && (
                <div className="rp-section">
                  <div className="rp-sec-title">Education</div>
                  {(draft.education || []).map((ed, i) => (
                    <div key={i} className="rp-entry">
                      <div className="rp-entry-head">
                        <span className="rp-entry-title">{[ed.degree, ed.school].filter(Boolean).join(' — ')}</span>
                        <span className="rp-entry-meta">{[ed.location, ed.dates].filter(Boolean).join(' | ')}</span>
                      </div>
                      {ed.details && <div className="rp-subtext">{ed.details}</div>}
                    </div>
                  ))}
                </div>
              )}

              {/* Certifications */}
              {(draft.certifications || []).some((c) => c.name) && (
                <div className="rp-section">
                  <div className="rp-sec-title">Certifications</div>
                  <ul className="rp-bullets">
                    {(draft.certifications || []).filter((c) => c.name).map((c, i) => (
                      <li key={i}>{[c.name, c.issuer, c.date].filter(Boolean).join(' | ')}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
