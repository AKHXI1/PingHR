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
  Github,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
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
  onPublishedScore,
  initialFixId = '',
  onConsumeFixIntent,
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
  const [formSyncedToLatex, setFormSyncedToLatex] = useState(true)
  const [ghUserInput, setGhUserInput] = useState('')
  const [ghFetchedProjects, setGhFetchedProjects] = useState([])
  const [ghSyncedUser, setGhSyncedUser] = useState('')
  const [ghSelectedKeys, setGhSelectedKeys] = useState({})
  const [ghSearch, setGhSearch] = useState('')
  const [ghEngine, setGhEngine] = useState('')
  const [openUrlMenuIdx, setOpenUrlMenuIdx] = useState(null)
  const [urlDropdownTyped, setUrlDropdownTyped] = useState(false)
  const [aiRepoLoadingIdx, setAiRepoLoadingIdx] = useState(null)
  const [linksText, setLinksText] = useState('')
  const [skillTexts, setSkillTexts] = useState([])
  const [metricPrompts, setMetricPrompts] = useState([])
  const [metricEdits, setMetricEdits] = useState({})
  const ghAutoLoadedRef = useRef(false)

  const debounceRef = useRef(null)

  useEffect(() => {
    loadDraft()
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current)
    }
  }, [])

  useEffect(() => {
    if (!initialFixId || !draft) return
    setShowChecks(true)
    const fid = initialFixId
    onConsumeFixIntent?.()
    handleAtsFix(fid)
  }, [initialFixId, Boolean(draft)])

  useEffect(() => {
    if (ghUserInput) return
    const fromProf = (profile?.github_user || '').trim()
    if (fromProf) {
      setGhUserInput(fromProf)
      return
    }
    const links = draft?.personal?.links || []
    for (const lk of links) {
      const m = String(lk || '').match(/github\.com\/([A-Za-z0-9-]+)(?:\/|$)/i)
      if (m) {
        setGhUserInput(m[1])
        break
      }
    }
  }, [profile?.github_user, draft?.personal?.links])

  useEffect(() => {
    if (profile?.github?.projects?.length && ghFetchedProjects.length === 0) {
      setGhSyncedUser(profile.github.username || profile.github_user || '')
    }
  }, [profile?.github?.projects?.length])

  useEffect(() => {
    if (section !== 'projects' || ghFetchedProjects.length > 0 || ghAutoLoadedRef.current) return
    const candidateUser = (ghUserInput || profile?.github?.username || profile?.github_user || '').trim()
    const cachedList = profile?.github?.projects || []
    if (!candidateUser && !cachedList.length) return
    ghAutoLoadedRef.current = true
    const hasFreshCache = Boolean(
      profile?.github?.source_only &&
      cachedList.some((p) => Object.prototype.hasOwnProperty.call(p || {}, 'readme_found'))
    )
    handleFetchGithubProjects({ refresh: !hasFreshCache, useAi: false, quiet: true })
  }, [section, ghUserInput, profile?.github_user, profile?.github?.projects?.length])

  function syncTextBuffers(nextDraft) {
    const d = nextDraft || EMPTY_DRAFT
    setLinksText((d.personal?.links || []).join('\n'))
    setSkillTexts((d.skills || []).map((g) => (g.items || []).join(', ')))
  }

  async function loadDraft() {
    setBusy('load')
    try {
      const res = await apiFetch('/api/resume/draft')
      const next = res.draft || EMPTY_DRAFT
      setDraft(next)
      syncTextBuffers(next)
      setAts(res.ats || null)
      setActiveFile(res.active_resume_filename || profile?.resume_filename || '')
      setDirty(false)
      if (res.ats?.overall_score !== undefined) {
        onScoreChange?.(res.ats.overall_score)
      }
    } catch (e) {
      onNotify(e.message, 'err')
      setDraft(EMPTY_DRAFT)
      syncTextBuffers(EMPTY_DRAFT)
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
    setFormSyncedToLatex(false)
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
        onPublishedScore?.(res.ats.overall_score)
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
      syncTextBuffers(res.draft)
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
        onPublishedScore?.(res.ats.overall_score)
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
      syncTextBuffers(res.draft)
      setActiveFile(res.resume_filename)
      setDirty(false)
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
        onPublishedScore?.(res.ats.overall_score)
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
      syncTextBuffers(res.draft)
      setAts(res.ats || null)
      setDirty(true)
      setFormSyncedToLatex(false)
      if (res.ats?.overall_score !== undefined) onScoreChange?.(res.ats.overall_score)
      onNotify('Re-imported sections from your current uploaded resume & profile. Review and click Save Draft or Save & Activate PDF.', 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleAtsFix(fixId = 'all', draftOverride = draft) {
    if (!draftOverride) return
    setBusy(`fix_${fixId}`)
    try {
      const res = await apiFetch('/api/resume/ats-fix', {
        method: 'POST',
        body: {
          draft: draftOverride,
          fix_id: fixId,
          user_job_id: selectedJobId ? Number(selectedJobId) : null,
          job_description: jobDesc.trim(),
        },
      })
      if (res.draft) {
        setDraft(res.draft)
        syncTextBuffers(res.draft)
        setDirty(true)
        setFormSyncedToLatex(false)
      }
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
        onPublishedScore?.(res.ats.overall_score)
      }
      const prompts = Array.isArray(res.metric_prompts) ? res.metric_prompts : []
      if (fixId === 'fix_quantified_metrics' || fixId === 'all') {
        setMetricPrompts(prompts)
        const initEdits = {}
        prompts.forEach((mp, i) => {
          initEdits[`${mp.section}:${mp.entry_index}:${mp.bullet_index}:${i}`] = mp.suggested || mp.original
        })
        setMetricEdits(initEdits)
      }
      const changesTxt = (res.changes || []).join(', ')
      if (changesTxt) {
        onNotify(
          `Applied ATS fix (${changesTxt}) -> ATS ${res.ats?.overall_score ?? '--'}/100. Click Save & Activate PDF when ready.`,
          'ok',
        )
      } else if (prompts.length > 0) {
        onNotify('Metric suggestions ready below — add your real numbers and click Apply on each bullet.', 'ok')
      } else if (fixId === 'add_profile_links') {
        setSection('personal')
        onNotify('Add your GitHub & LinkedIn URLs in the Header Links box on the left.', 'warn')
      } else {
        onNotify('Already clean for that check!', 'ok')
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  function applyMetricPrompt(mp, key) {
    const updatedText = (metricEdits[key] ?? mp.suggested ?? '').trim()
    if (!updatedText) return
    updateDraft((cur) => {
      const list = [...(cur[mp.section] || [])]
      const entry = list[mp.entry_index]
      if (!entry) return cur
      const bullets = [...(entry.bullets || [])]
      if (mp.bullet_index < 0 || mp.bullet_index >= bullets.length) return cur
      bullets[mp.bullet_index] = updatedText
      list[mp.entry_index] = { ...entry, bullets }
      return { ...cur, [mp.section]: list }
    })
    setMetricPrompts((prev) =>
      prev.filter((item) => !(item.section === mp.section && item.entry_index === mp.entry_index && item.bullet_index === mp.bullet_index)),
    )
    onNotify(`Updated metric bullet in "${mp.entry_label}".`, 'ok')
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
        onPublishedScore?.(res.ats.overall_score)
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
      setFormSyncedToLatex(true)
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
      if (res.draft) {
        setDraft(res.draft)
        syncTextBuffers(res.draft)
      }
      if (res.ats) {
        setAts(res.ats)
        onScoreChange?.(res.ats.overall_score)
        onPublishedScore?.(res.ats.overall_score)
      }
      setDirty(true)
      setLatexDirty(false)
      setFormSyncedToLatex(true)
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
      setSkillTexts(skills.map((g) => (g.items || []).join(', ')))
      return { ...cur, skills }
    })
    onNotify(`Added "${clean}" to Skills.`, 'ok')
  }

  function normProjKey(s) {
    return String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '')
  }

  function ghRepoKey(gp) {
    return String(gp?.link || gp?.repo_name || gp?.name || '').trim().toLowerCase().replace(/\/+$/, '')
  }

  function isGithubProjectInDraft(ghProj, curDraft = draft) {
    const linkKey = String(ghProj?.link || '').trim().toLowerCase().replace(/\/+$/, '')
    const nameKey = normProjKey(ghProj?.name)
    const rawKey = normProjKey(ghProj?.repo_name)
    return (curDraft?.projects || []).some((p) => {
      const pLink = String(p?.link || '').trim().toLowerCase().replace(/\/+$/, '')
      const pName = normProjKey(p?.name)
      return (linkKey && pLink && linkKey === pLink) || (nameKey && pName && nameKey === pName) || (rawKey && pName && rawKey === pName)
    })
  }

  async function handleFetchGithubProjects({ refresh = true, useAi = false, quiet = false } = {}) {
    setBusy(useAi ? 'gh_ai' : 'gh_projects')
    try {
      const res = await apiFetch('/api/resume/github-projects', {
        method: 'POST',
        body: { github_user: ghUserInput.trim(), refresh, use_ai: useAi },
      })
      const items = res.projects || []
      setGhFetchedProjects(items)
      setGhEngine(res.engine || 'readme_summary')
      setGhSyncedUser(res.username || ghUserInput.trim())
      if (res.username) setGhUserInput(res.username)
      setGhSelectedKeys({})
      if (!quiet) {
        if (items.length === 0) {
          onNotify(`No eligible public repos found for @${res.username || ghUserInput}.`, 'warn')
        } else if (useAi) {
          onNotify(`Summarized ${items.length} GitHub project(s) (${res.engine}) — check projects to add.`, 'ok')
        } else {
          onNotify(`Fetched ${items.length} project(s) & READMEs from @${res.username} — review concepts and check projects to add.`, 'ok')
        }
      }
      if (refresh) {
        await onReloadAll?.()
      }
    } catch (e) {
      if (!quiet) onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  function updateFetchedProject(idx, patch) {
    setGhFetchedProjects((prev) => prev.map((item, i) => (i === idx ? { ...item, ...patch } : item)))
  }

  function toggleGhSelect(gp) {
    const key = ghRepoKey(gp)
    if (!key) return
    setGhSelectedKeys((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  function buildGithubProjectPayload(item) {
    const cleanBullets = (Array.isArray(item?.bullets) ? item.bullets : [])
      .map((b) => String(b || '').trim())
      .filter(Boolean)
      .slice(0, 2)
    return {
      name: item?.name || '',
      tech: item?.tech || '',
      link: item?.link || '',
      bullets: cleanBullets.length ? cleanBullets : [item?.concept || ''].filter(Boolean),
    }
  }

  function findMatchingGithubRepo(pr) {
    if (!pr || ghFetchedProjects.length === 0) return null
    const pLink = String(pr.link || '').trim().toLowerCase().replace(/\/+$/, '')
    const pName = normProjKey(pr.name)
    if (pLink) {
      const byLink = ghFetchedProjects.find((gp) => String(gp.link || '').trim().toLowerCase().replace(/\/+$/, '') === pLink)
      if (byLink) return byLink
    }
    if (!pName) return null
    const exact = ghFetchedProjects.find((gp) => normProjKey(gp.name) === pName || normProjKey(gp.repo_name) === pName)
    if (exact) return exact
    if (pName.length >= 4) {
      return ghFetchedProjects.find((gp) => {
        const g1 = normProjKey(gp.name)
        const g2 = normProjKey(gp.repo_name)
        return (g1 && (g1.includes(pName) || pName.includes(g1))) || (g2 && (g2.includes(pName) || pName.includes(g2)))
      }) || null
    }
    return null
  }

  async function applyRepoToProjectCard(idx, gp, { mode = 'full', useAi = false } = {}) {
    if (!gp) return
    const payload = buildGithubProjectPayload(gp)
    updateDraft((cur) => {
      const list = [...(cur.projects || [])]
      const prev = list[idx] || {}
      if (mode === 'url_only') {
        list[idx] = {
          ...prev,
          link: payload.link || prev.link || '',
          tech: prev.tech || payload.tech || '',
        }
      } else {
        list[idx] = {
          name: payload.name || prev.name || '',
          tech: payload.tech || prev.tech || '',
          link: payload.link || prev.link || '',
          bullets: payload.bullets.length ? payload.bullets : (prev.bullets || ['']),
        }
      }
      return { ...cur, projects: list }
    })

    if (!useAi) {
      onNotify(
        mode === 'url_only'
          ? `Linked ${gp.name} GitHub URL to "${draft?.projects?.[idx]?.name || gp.name}".`
          : `Filled "${gp.name}" details & description from GitHub.`,
        'ok',
      )
      return
    }

    setAiRepoLoadingIdx(idx)
    try {
      const res = await apiFetch('/api/resume/github-project-ai', {
        method: 'POST',
        body: {
          name: gp.name || '',
          repo_name: gp.repo_name || '',
          link: gp.link || '',
          tech: gp.tech || '',
          concept: gp.concept || '',
          readme_excerpt: gp.readme_excerpt || '',
          bullets: Array.isArray(gp.bullets) ? gp.bullets : [],
        },
      })
      const aiProj = res?.project
      if (aiProj) {
        updateDraft((cur) => {
          const list = [...(cur.projects || [])]
          if (!list[idx]) return cur
          list[idx] = {
            name: aiProj.name || list[idx].name || '',
            tech: aiProj.tech || list[idx].tech || '',
            link: aiProj.link || list[idx].link || '',
            bullets: Array.isArray(aiProj.bullets) && aiProj.bullets.length ? aiProj.bullets : (list[idx].bullets || ['']),
          }
          return { ...cur, projects: list }
        })
        onNotify(
          `Generated "${aiProj.name}" stack & bullets (${res.engine || 'ai'}). You can edit any field below.`,
          'ok',
        )
      }
    } catch (e) {
      onNotify(`Filled GitHub README summary (AI polish unavailable: ${e.message}).`, 'mid')
    } finally {
      setAiRepoLoadingIdx((cur) => (cur === idx ? null : cur))
    }
  }

  function importGithubProjects(items, { replaceExisting = false, replaceAll = false } = {}) {
    if (!items || items.length === 0) return
    let addedCount = 0
    let updatedCount = 0
    updateDraft((cur) => {
      if (replaceAll) {
        addedCount = items.length
        return { ...cur, projects: items.map(buildGithubProjectPayload) }
      }
      const nextProjects = [...(cur.projects || [])]
      for (const item of items) {
        const payload = buildGithubProjectPayload(item)
        const linkKey = String(item?.link || '').trim().toLowerCase().replace(/\/+$/, '')
        const nameKey = normProjKey(item?.name)
        const rawKey = normProjKey(item?.repo_name)
        const existingIdx = nextProjects.findIndex((p) => {
          const pLink = String(p?.link || '').trim().toLowerCase().replace(/\/+$/, '')
          const pName = normProjKey(p?.name)
          return (linkKey && pLink && linkKey === pLink) || (nameKey && pName && nameKey === pName) || (rawKey && pName && rawKey === pName)
        })
        if (existingIdx >= 0) {
          if (replaceExisting) {
            nextProjects[existingIdx] = payload
            updatedCount += 1
          }
          continue
        }
        nextProjects.push(payload)
        addedCount += 1
      }
      return { ...cur, projects: nextProjects }
    })
    if (replaceAll) {
      const clearKeys = { ...ghSelectedKeys }
      for (const it of items) delete clearKeys[ghRepoKey(it)]
      setGhSelectedKeys(clearKeys)
      onNotify(`Replaced Projects section with ${items.length} selected GitHub repository(ies).`, 'ok')
    } else if (addedCount > 0 || updatedCount > 0) {
      const clearKeys = { ...ghSelectedKeys }
      for (const it of items) delete clearKeys[ghRepoKey(it)]
      setGhSelectedKeys(clearKeys)
      const parts = []
      if (addedCount) parts.push(`Added ${addedCount}`)
      if (updatedCount) parts.push(`Updated ${updatedCount}`)
      onNotify(`${parts.join(' & ')} GitHub project(s) in your resume.`, 'ok')
    } else {
      onNotify('Selected GitHub project(s) are already in your resume.', 'mid')
    }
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
                    if (t.id === 'latex' && (!latexCode || (!latexDirty && !formSyncedToLatex))) {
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
                  value={linksText}
                  onChange={(e) => {
                    const raw = e.target.value
                    setLinksText(raw)
                    updateDraft((c) => ({
                      ...c,
                      personal: { ...c.personal, links: raw.split('\n').map((x) => x.trim()).filter(Boolean) },
                    }))
                  }}
                  onBlur={() => setLinksText((p.links || []).join('\n'))}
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
                      onClick={() => {
                        setSkillTexts((prev) => prev.filter((_, i) => i !== idx))
                        updateDraft((c) => ({ ...c, skills: c.skills.filter((_, i) => i !== idx) }))
                      }}
                      title="Delete group"
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                  <label className="field-label">Skills (comma-separated)</label>
                  <input
                    className="input"
                    value={skillTexts[idx] ?? (grp.items || []).join(', ')}
                    onChange={(e) => {
                      const raw = e.target.value
                      setSkillTexts((prev) => {
                        const next = [...prev]
                        next[idx] = raw
                        return next
                      })
                      updateDraft((c) => {
                        const skills = [...c.skills]
                        skills[idx] = {
                          ...skills[idx],
                          items: raw.split(',').map((x) => x.trim()).filter(Boolean),
                        }
                        return { ...c, skills }
                      })
                    }}
                    onBlur={() =>
                      setSkillTexts((prev) => {
                        const next = [...prev]
                        next[idx] = (grp.items || []).join(', ')
                        return next
                      })
                    }
                    placeholder="Python, FastAPI, React, PostgreSQL, Docker"
                  />
                </div>
              ))}

              <button
                type="button"
                className="btn"
                onClick={() => {
                  setSkillTexts((prev) => [...prev, ''])
                  updateDraft((c) => ({
                    ...c,
                    skills: [...(c.skills || []), { category: 'Tools & Platforms', items: [] }],
                  }))
                }}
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
                      <RotateCcw size={12} /> Re-import Cleanly from Uploaded Resume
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
          {section === 'projects' && (() => {
            const q = ghSearch.trim().toLowerCase()
            const filteredRepos = ghFetchedProjects
              .map((gp, idx) => ({ gp, idx }))
              .filter(({ gp }) => {
                if (!q) return true
                return (
                  (gp.name || '').toLowerCase().includes(q) ||
                  (gp.tech || '').toLowerCase().includes(q) ||
                  (gp.concept || '').toLowerCase().includes(q) ||
                  (gp.bullets || []).some((b) => (b || '').toLowerCase().includes(q))
                )
              })
            const selectedRepos = ghFetchedProjects.filter((gp) => ghSelectedKeys[ghRepoKey(gp)])
            const newRepos = filteredRepos.filter(({ gp }) => !isGithubProjectInDraft(gp))
            return (
            <div style={{ display: 'grid', gap: 12 }}>
              <div className="resume-item-box" style={{ display: 'grid', gap: 10 }}>
                <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <div>
                    <strong style={{ fontSize: '0.86rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                      <Github size={15} /> GitHub Projects Browser &amp; README Summarizer
                    </strong>
                    <div style={{ fontSize: '0.73rem', color: 'var(--muted)', marginTop: 2 }}>
                      Lists only repositories you uploaded on GitHub (excludes forks) with auto-extracted concepts &amp; 1–2 line README summaries. Check projects below to add or replace your Projects section.
                    </div>
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                    <input
                      className="input"
                      style={{ width: 195 }}
                      placeholder="GitHub username or URL"
                      value={ghUserInput}
                      onChange={(e) => setGhUserInput(e.target.value)}
                    />
                    <button type="button" className="btn sm primary" disabled={!!busy} onClick={() => handleFetchGithubProjects({ refresh: true, useAi: false })}>
                      <RefreshCw size={12} /> {busy === 'gh_projects' ? 'Fetching...' : 'Fetch All & READMEs'}
                    </button>
                    {ghFetchedProjects.length > 0 && (
                      <button
                        type="button"
                        className="btn sm"
                        disabled={!!busy || !hasAiKey}
                        title={hasAiKey ? 'Polish every repo concept & 1-2 line description with your AI key' : 'Add a Gemini or Claude key in Settings for AI polish (README summary already works free)'}
                        onClick={() => handleFetchGithubProjects({ refresh: false, useAi: true })}
                      >
                        <Sparkles size={12} /> {busy === 'gh_ai' ? 'Summarizing...' : 'AI Polish Summaries'}
                      </button>
                    )}
                  </div>
                </div>

                {ghFetchedProjects.length > 0 && (
                  <>
                    <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8, paddingTop: 4, borderTop: '1px solid var(--border)' }}>
                      <div style={{ position: 'relative', flex: '1 1 220px', minWidth: 180 }}>
                        <Search size={13} style={{ position: 'absolute', left: 9, top: '50%', transform: 'translateY(-50%)', color: 'var(--muted)' }} />
                        <input
                          className="input"
                          style={{ paddingLeft: 28, fontSize: '0.78rem' }}
                          placeholder={`Filter ${ghFetchedProjects.length} repos from @${ghSyncedUser || 'github'}...`}
                          value={ghSearch}
                          onChange={(e) => setGhSearch(e.target.value)}
                        />
                      </div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                        <span style={{ fontSize: '0.73rem', color: 'var(--muted)' }}>
                          Showing {filteredRepos.length}/{ghFetchedProjects.length}
                          {ghEngine && ghEngine !== 'readme_summary' ? ` · ${ghEngine} polished` : ''}
                        </span>
                        <button
                          type="button"
                          className="btn sm"
                          disabled={filteredRepos.length === 0}
                          onClick={() => {
                            const next = { ...ghSelectedKeys }
                            filteredRepos.forEach(({ gp }) => { next[ghRepoKey(gp)] = true })
                            setGhSelectedKeys(next)
                          }}
                        >
                          Select All ({filteredRepos.length})
                        </button>
                        <button
                          type="button"
                          className="btn sm"
                          disabled={newRepos.length === 0}
                          onClick={() => {
                            const next = { ...ghSelectedKeys }
                            newRepos.forEach(({ gp }) => { next[ghRepoKey(gp)] = true })
                            setGhSelectedKeys(next)
                          }}
                        >
                          Select New ({newRepos.length})
                        </button>
                        {selectedRepos.length > 0 && (
                          <button type="button" className="btn sm" onClick={() => setGhSelectedKeys({})}>
                            Clear
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn sm"
                          disabled={selectedRepos.length === 0}
                          title="Append checked GitHub repos to your Projects section"
                          onClick={() => importGithubProjects(selectedRepos, { replaceExisting: true })}
                        >
                          <Plus size={12} /> Add Selected ({selectedRepos.length})
                        </button>
                        <button
                          type="button"
                          className="btn sm green"
                          disabled={selectedRepos.length === 0}
                          title="Keep ONLY the checked GitHub repos in your Projects section"
                          onClick={() => importGithubProjects(selectedRepos, { replaceAll: true })}
                        >
                          <Check size={12} /> Use Selected Only ({selectedRepos.length})
                        </button>
                      </div>
                    </div>

                    <div style={{ display: 'grid', gap: 8, maxHeight: 380, overflowY: 'auto', paddingRight: 2 }}>
                      {filteredRepos.map(({ gp, idx: gIdx }) => {
                        const added = isGithubProjectInDraft(gp)
                        const k = ghRepoKey(gp)
                        const checked = Boolean(ghSelectedKeys[k])
                        const b1 = gp.bullets?.[0] ?? ''
                        const b2 = gp.bullets?.[1] ?? ''
                        return (
                          <div
                            key={`${k}-${gIdx}`}
                            style={{
                              display: 'grid',
                              gap: 6,
                              background: 'var(--panel)',
                              border: `1px solid ${checked ? 'var(--accent)' : 'var(--border)'}`,
                              borderRadius: 8,
                              padding: '9px 11px',
                            }}
                          >
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                              <label style={{ display: 'flex', alignItems: 'flex-start', gap: 8, cursor: 'pointer', flex: 1, minWidth: 0 }}>
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={() => toggleGhSelect(gp)}
                                  style={{ marginTop: 3 }}
                                />
                                <div style={{ minWidth: 0, flex: 1 }}>
                                  <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.83rem', fontWeight: 700 }}>
                                    <span>{gp.name}</span>
                                    {gp.stars > 0 && <span className="pill" style={{ fontSize: '0.68rem', padding: '1px 6px' }}>★ {gp.stars}</span>}
                                    <span className={`pill ${gp.readme_found ? 'high' : ''}`} style={{ fontSize: '0.68rem', padding: '1px 6px' }}>
                                      {gp.readme_found ? 'README Summary' : 'Repo Metadata'}
                                    </span>
                                    {added && (
                                      <span className="pill high" style={{ fontSize: '0.68rem', padding: '1px 6px' }}>
                                        In Resume ✓
                                      </span>
                                    )}
                                  </div>
                                  {gp.concept && (
                                    <div style={{ fontSize: '0.75rem', color: 'var(--text)', marginTop: 3 }}>
                                      <strong>Concept:</strong> {gp.concept}
                                    </div>
                                  )}
                                </div>
                              </label>
                              <button
                                type="button"
                                className={`btn sm ${added ? '' : 'primary'}`}
                                style={{ flexShrink: 0 }}
                                onClick={() => importGithubProjects([gp], { replaceExisting: added })}
                              >
                                {added ? <><RefreshCw size={11} /> Update</> : <><Plus size={12} /> Add</>}
                              </button>
                            </div>

                            <div className="grid-2" style={{ gap: 6, paddingLeft: 22 }}>
                              <input
                                className="input"
                                style={{ fontSize: '0.75rem', padding: '5px 8px' }}
                                placeholder="Tech Stack (e.g. Python, FastAPI, React)"
                                value={gp.tech || ''}
                                onChange={(e) => updateFetchedProject(gIdx, { tech: e.target.value })}
                              />
                              <input
                                className="input"
                                style={{ fontSize: '0.75rem', padding: '5px 8px' }}
                                placeholder="Project Concept (1-sentence idea)"
                                value={gp.concept || ''}
                                onChange={(e) => updateFetchedProject(gIdx, { concept: e.target.value })}
                              />
                            </div>
                            <div style={{ display: 'grid', gap: 5, paddingLeft: 22 }}>
                              <input
                                className="input"
                                style={{ fontSize: '0.75rem', padding: '5px 8px' }}
                                placeholder="Resume Line 1 (what it does & core tech)"
                                value={b1}
                                onChange={(e) => updateFetchedProject(gIdx, { bullets: [e.target.value, b2] })}
                              />
                              <input
                                className="input"
                                style={{ fontSize: '0.75rem', padding: '5px 8px' }}
                                placeholder="Resume Line 2 (optional key feature / impact)"
                                value={b2}
                                onChange={(e) => updateFetchedProject(gIdx, { bullets: [b1, e.target.value] })}
                              />
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  </>
                )}
              </div>

              {(draft.projects || []).map((pr, idx) => {
                const matchedRepo = findMatchingGithubRepo(pr)
                const hasExactRepoUrl = Boolean(pr.link && !/^https?:\/\/(?:www\.)?github\.com\/[^/]+\/?$/i.test(pr.link.trim()))
                const urlQuery = urlDropdownTyped && !/^https?:\/\//i.test((pr.link || '').trim()) ? (pr.link || '').trim().toLowerCase() : ''
                const urlMenuRepos = urlQuery
                  ? ghFetchedProjects.filter((gp) =>
                      (gp.name || '').toLowerCase().includes(urlQuery) ||
                      (gp.tech || '').toLowerCase().includes(urlQuery) ||
                      (gp.link || '').toLowerCase().includes(urlQuery) ||
                      (gp.concept || '').toLowerCase().includes(urlQuery)
                    )
                  : ghFetchedProjects
                return (
                <div key={idx} className="resume-item-box" style={{ position: 'relative' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, gap: 8 }}>
                    <strong style={{ fontSize: '0.86rem', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {pr.name || `Project #${idx + 1}`}
                    </strong>
                    <div style={{ display: 'flex', gap: 4, flexShrink: 0 }}>
                      {(matchedRepo || pr.name || pr.link) && (
                        <button
                          type="button"
                          className="btn sm"
                          disabled={aiRepoLoadingIdx === idx}
                          title="Generate or rewrite Project Name, Tech Stack & Highlights using AI from GitHub repo"
                          onClick={() =>
                            applyRepoToProjectCard(
                              idx,
                              matchedRepo || { name: pr.name, link: pr.link, tech: pr.tech, bullets: pr.bullets },
                              { mode: 'full', useAi: true },
                            )
                          }
                        >
                          <Sparkles size={12} /> {aiRepoLoadingIdx === idx ? 'AI Writing...' : 'AI Write'}
                        </button>
                      )}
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

                  {aiRepoLoadingIdx === idx && (
                    <div className="banner ok" style={{ marginBottom: 8, padding: '6px 10px', fontSize: '0.76rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                      <Sparkles size={13} /> Writing Project Name, Tech Stack &amp; Bullet Highlights from your GitHub repository with AI...
                    </div>
                  )}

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

                  {/* Clickable GitHub / Live URL field that drops down uploaded GitHub repos */}
                  <div style={{ position: 'relative', marginBottom: 8 }}>
                    <div style={{ position: 'relative' }}>
                      <Github size={13} style={{ position: 'absolute', left: 10, top: '50%', transform: 'translateY(-50%)', color: 'var(--muted)', pointerEvents: 'none' }} />
                      <input
                        className="input"
                        style={{ paddingLeft: 28, paddingRight: 118 }}
                        placeholder="GitHub / Live URL (click to pick your GitHub repository)"
                        value={pr.link || ''}
                        onFocus={() => {
                          setOpenUrlMenuIdx(idx)
                          setUrlDropdownTyped(false)
                          if (ghFetchedProjects.length === 0 && (ghUserInput || profile?.github_user || profile?.github?.username)) {
                            handleFetchGithubProjects({ refresh: false, useAi: false, quiet: true })
                          }
                        }}
                        onClick={() => setOpenUrlMenuIdx(idx)}
                        onBlur={() => {
                          setTimeout(() => {
                            setOpenUrlMenuIdx((cur) => (cur === idx ? null : cur))
                          }, 180)
                        }}
                        onChange={(e) => {
                          const val = e.target.value
                          setUrlDropdownTyped(true)
                          setOpenUrlMenuIdx(idx)
                          updateDraft((c) => {
                            const list = [...c.projects]
                            list[idx] = { ...list[idx], link: val }
                            return { ...c, projects: list }
                          })
                        }}
                      />
                      <button
                        type="button"
                        className="btn sm"
                        style={{ position: 'absolute', right: 4, top: '50%', transform: 'translateY(-50%)', fontSize: '0.7rem', padding: '3px 7px' }}
                        onMouseDown={(e) => {
                          e.preventDefault()
                          if (openUrlMenuIdx === idx) {
                            setOpenUrlMenuIdx(null)
                          } else {
                            setUrlDropdownTyped(false)
                            setOpenUrlMenuIdx(idx)
                            if (ghFetchedProjects.length === 0 && (ghUserInput || profile?.github_user || profile?.github?.username)) {
                              handleFetchGithubProjects({ refresh: false, useAi: false, quiet: true })
                            }
                          }
                        }}
                      >
                        Repos ({ghFetchedProjects.length}) ▾
                      </button>
                    </div>

                    {openUrlMenuIdx === idx && (
                      <div
                        style={{
                          position: 'absolute',
                          top: 'calc(100% + 4px)',
                          left: 0,
                          right: 0,
                          zIndex: 50,
                          background: 'var(--bg-card, #111827)',
                          border: '1px solid var(--accent)',
                          borderRadius: 10,
                          boxShadow: '0 14px 36px rgba(0, 0, 0, 0.5)',
                          maxHeight: 270,
                          overflowY: 'auto',
                        }}
                      >
                        <div
                          style={{
                            display: 'flex',
                            justifyContent: 'space-between',
                            alignItems: 'center',
                            padding: '7px 10px',
                            borderBottom: '1px solid var(--border)',
                            fontSize: '0.73rem',
                            color: 'var(--muted)',
                            position: 'sticky',
                            top: 0,
                            background: 'var(--bg-card, #111827)',
                          }}
                        >
                          <span>
                            Uploaded GitHub Repos {ghSyncedUser ? `(@${ghSyncedUser})` : ''} — click to {hasAiKey ? 'AI-fill Name, Stack & Bullets' : 'auto-fill'}
                          </span>
                          <button
                            type="button"
                            className="btn sm"
                            onMouseDown={(e) => {
                              e.preventDefault()
                              handleFetchGithubProjects({ refresh: true, useAi: false })
                            }}
                          >
                            <RefreshCw size={11} /> Refresh
                          </button>
                        </div>

                        {busy === 'gh_projects' && ghFetchedProjects.length === 0 ? (
                          <div style={{ padding: '12px 12px', fontSize: '0.78rem', color: 'var(--muted)' }}>
                            Fetching your uploaded GitHub repositories...
                          </div>
                        ) : urlMenuRepos.length === 0 ? (
                          <div style={{ padding: '12px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, fontSize: '0.77rem', color: 'var(--muted)' }}>
                            <span>
                              {ghFetchedProjects.length === 0
                                ? 'No GitHub repositories loaded yet.'
                                : 'No repository matched your filter — keep typing URL or click Refresh.'}
                            </span>
                            {ghFetchedProjects.length === 0 && (
                              <button
                                type="button"
                                className="btn sm primary"
                                onMouseDown={(e) => {
                                  e.preventDefault()
                                  handleFetchGithubProjects({ refresh: true, useAi: false })
                                }}
                              >
                                Fetch My Repos
                              </button>
                            )}
                          </div>
                        ) : (
                          urlMenuRepos.map((gp, gIdx) => (
                            <button
                              key={`${gp.name}-${gIdx}`}
                              type="button"
                              style={{
                                width: '100%',
                                textAlign: 'left',
                                background: 'transparent',
                                border: 'none',
                                borderBottom: '1px solid var(--border)',
                                padding: '8px 11px',
                                cursor: 'pointer',
                                color: 'var(--text)',
                                display: 'grid',
                                gap: 2,
                              }}
                              onMouseDown={(e) => {
                                e.preventDefault()
                                setOpenUrlMenuIdx(null)
                                setUrlDropdownTyped(false)
                                applyRepoToProjectCard(idx, gp, { mode: 'full', useAi: true })
                              }}
                            >
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                                <strong style={{ fontSize: '0.8rem' }}>{gp.name}</strong>
                                <span style={{ fontSize: '0.7rem', color: 'var(--muted)' }}>
                                  {gp.tech || gp.language || 'GitHub Repo'}
                                  {gp.stars > 0 ? ` · ★ ${gp.stars}` : ''}
                                </span>
                              </div>
                              {(gp.concept || gp.bullets?.[0]) && (
                                <div style={{ fontSize: '0.73rem', color: 'var(--muted)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                                  {gp.concept || gp.bullets[0]}
                                </div>
                              )}
                            </button>
                          ))
                        )}
                      </div>
                    )}

                    {matchedRepo && !hasExactRepoUrl && (
                      <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginTop: 6, padding: '6px 9px', borderRadius: 7, background: 'var(--panel)', border: '1px dashed var(--border)', fontSize: '0.74rem' }}>
                        <span style={{ color: 'var(--muted)' }}>
                          Matched repo <strong>{matchedRepo.name}</strong> on GitHub:
                        </span>
                        <div style={{ display: 'flex', gap: 5 }}>
                          <button
                            type="button"
                            className="btn sm primary"
                            onClick={() => applyRepoToProjectCard(idx, matchedRepo, { mode: 'url_only', useAi: false })}
                          >
                            Link Repo URL
                          </button>
                          <button
                            type="button"
                            className="btn sm"
                            onClick={() => applyRepoToProjectCard(idx, matchedRepo, { mode: 'full', useAi: true })}
                          >
                            <Sparkles size={11} /> AI Fill All
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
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
                )
              })}

              <button
                type="button"
                className="btn"
                onClick={() => {
                  updateDraft((c) => ({
                    ...c,
                    projects: [...(c.projects || []), { name: '', tech: '', link: '', bullets: [''] }],
                  }))
                  if (ghFetchedProjects.length === 0 && (ghUserInput || profile?.github_user || profile?.github?.username)) {
                    handleFetchGithubProjects({ refresh: false, useAi: false, quiet: true })
                  }
                }}
              >
                <Plus size={14} /> Add Project (or Pick from GitHub Repo)
              </button>
            </div>
            )
          })()}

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
                <code>\resumeSubheading</code>, <code>\resumeProjectHeading</code>, <code>\resumeItem</code>),
                standard Overleaf layouts (<code>\begin&#123;itemize&#125;[leftmargin=...]</code>, <code>tabular*</code>,{' '}
                <code>\textbf</code> + <code>\hfill</code>, <code>rSection</code>/<code>rSubsection</code>), and custom{' '}
                <code>\newcommand</code> macros.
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
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {(ats?.checks || []).some((c) => c.status !== 'pass' && c.fix_id) && (
                  <button
                    type="button"
                    className="btn sm primary"
                    disabled={!!busy}
                    onClick={() => {
                      setShowChecks(true)
                      handleAtsFix('all')
                    }}
                    title="Auto-fix school marks, non-SWE tools, action verbs, dates, and 1-page fit"
                  >
                    <Wand2 size={12} /> {busy === 'fix_all' ? 'Fixing All...' : 'Fix All Issues'}
                  </button>
                )}
                <button type="button" className="btn sm" onClick={() => setShowChecks((v) => !v)}>
                  {showChecks ? 'Hide Checks' : `Checks (${(ats?.checks || []).filter((c) => c.status !== 'pass').length} tips)`}
                </button>
                <button type="button" className="btn sm" disabled={!!busy} onClick={() => runAtsPreview(draft, false)} title="Recalculate live ATS score">
                  <RefreshCw size={12} />
                </button>
              </div>
            </div>

            {showChecks && ats?.checks && (
              <div style={{ display: 'grid', gap: 6, marginTop: 10, maxHeight: 380, overflowY: 'auto' }}>
                {[...ats.checks]
                  .sort((a, b) => (a.status === 'critical' ? -1 : a.status === 'warn' && b.status === 'pass' ? -1 : 1))
                  .map((chk, idx) => (
                    <div
                      key={idx}
                      className="ats-check-row"
                      style={{ padding: '7px 10px', justifyContent: 'space-between', alignItems: 'flex-start' }}
                    >
                      <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start', flex: 1, minWidth: 0 }}>
                        {statusIcon(chk.status)}
                        <div style={{ fontSize: '0.78rem' }}>
                          <strong>{chk.title}</strong>
                          <div style={{ color: 'var(--muted)' }}>{chk.detail}</div>
                        </div>
                      </div>
                      {chk.status !== 'pass' && chk.fix_id && (
                        <button
                          type="button"
                          className="btn sm primary"
                          style={{ padding: '3px 9px', fontSize: '0.72rem', flexShrink: 0 }}
                          disabled={!!busy}
                          onClick={() => handleAtsFix(chk.fix_id)}
                        >
                          <Wand2 size={11} /> {busy === `fix_${chk.fix_id}` ? 'Fixing...' : (chk.fix_label || 'Fix')}
                        </button>
                      )}
                    </div>
                  ))}

                {metricPrompts.length > 0 && (
                  <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8, marginTop: 4, display: 'grid', gap: 8 }}>
                    <div style={{ fontSize: '0.78rem', fontWeight: 700, color: 'var(--accent-2)' }}>
                      Add Real Metrics to Boost Impact ({metricPrompts.length} bullet{metricPrompts.length > 1 ? 's' : ''})
                    </div>
                    {metricPrompts.map((mp, idx) => {
                      const k = `${mp.section}:${mp.entry_index}:${mp.bullet_index}:${idx}`
                      return (
                        <div key={k} style={{ background: 'var(--panel)', border: '1px solid var(--border)', borderRadius: 8, padding: 8, display: 'grid', gap: 5 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                            <span style={{ fontSize: '0.73rem', fontWeight: 700, color: 'var(--muted)' }}>
                              {mp.entry_label} · <span style={{ color: 'var(--accent-2)' }}>{mp.hint}</span>
                            </span>
                            <button type="button" className="btn sm green" style={{ padding: '2px 8px', fontSize: '0.72rem' }} onClick={() => applyMetricPrompt(mp, k)}>
                              <Check size={11} /> Apply
                            </button>
                          </div>
                          <input
                            className="input"
                            style={{ fontSize: '0.77rem', padding: '5px 8px' }}
                            value={metricEdits[k] ?? mp.suggested}
                            onChange={(e) => setMetricEdits((prev) => ({ ...prev, [k]: e.target.value }))}
                          />
                        </div>
                      )
                    })}
                  </div>
                )}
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
                    const isLatexTpl = draft.template === 'latex'
                    const subComp = e.role && e.company ? e.company : ''
                    return (
                      <div key={i} className="rp-entry">
                        {isLatexTpl ? (
                          <>
                            <div className="rp-entry-head">
                              <span className="rp-entry-title">{e.role || e.company}</span>
                              {dates && <span className="rp-entry-dates">{dates}</span>}
                            </div>
                            {(subComp || e.location) && (
                              <div className="rp-entry-sub">
                                <span>{subComp}</span>
                                <span>{e.location || ''}</span>
                              </div>
                            )}
                          </>
                        ) : (
                          <div className="rp-entry-head">
                            <span className="rp-entry-title">
                              {[e.role, e.company].filter(Boolean).join(' — ')}
                            </span>
                            {meta && <span className="rp-entry-meta">{meta}</span>}
                          </div>
                        )}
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
                          {pr.name}
                          {pr.tech && (
                            <span className="rp-tech">
                              {draft.template === 'latex' ? ` | ${pr.tech}` : ` (${pr.tech})`}
                            </span>
                          )}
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
                  {(draft.education || []).map((ed, i) => {
                    const isLatexTpl = draft.template === 'latex'
                    const subDeg = ed.school && ed.degree ? ed.degree : ''
                    return (
                      <div key={i} className="rp-entry">
                        {isLatexTpl ? (
                          <>
                            <div className="rp-entry-head">
                              <span className="rp-entry-title">{ed.school || ed.degree}</span>
                              {ed.location && <span className="rp-entry-dates">{ed.location}</span>}
                            </div>
                            {(subDeg || ed.dates) && (
                              <div className="rp-entry-sub">
                                <span>{subDeg}</span>
                                <span>{ed.dates || ''}</span>
                              </div>
                            )}
                          </>
                        ) : (
                          <div className="rp-entry-head">
                            <span className="rp-entry-title">{[ed.degree, ed.school].filter(Boolean).join(' — ')}</span>
                            <span className="rp-entry-meta">{[ed.location, ed.dates].filter(Boolean).join(' | ')}</span>
                          </div>
                        )}
                        {ed.details && <div className="rp-subtext">{ed.details}</div>}
                      </div>
                    )
                  })}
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
