import React, { useEffect, useMemo, useState } from 'react'
import {
  Activity, ArrowLeft, CheckSquare, Copy, Download, ExternalLink, Globe, Mail, Pause, Play,
  RefreshCw, Search, Send, ShieldCheck, Sparkles, Wand2, Zap,
} from 'lucide-react'
import { apiFetch } from '../api'

function normalizeStatusFilter(rawFilter, mode) {
  if (mode === 'manual') {
    if (!rawFilter || ['new', 'captcha', 'auto_fill_ready', 'manual_ready'].includes(rawFilter)) {
      return 'manual_ready'
    }
    return rawFilter
  }
  if (!rawFilter || rawFilter === 'new' || rawFilter === 'auto_queue') {
    return 'auto_queue'
  }
  return rawFilter
}

function getTargetUrl(job) {
  return String(job?.apply_url || job?.url || '').trim()
}

function getHostLabel(urlStr) {
  if (!urlStr) return ''
  try {
    return new URL(urlStr).hostname.replace(/^www\./, '')
  } catch {
    return ''
  }
}

function hasDirectEmail(job) {
  return Boolean((job?.email || '').trim())
}

function matchesStatusFilter(job, statusFilter) {
  if (statusFilter === 'auto_queue') {
    return job.status === 'new' && (
      ['email_ready', 'waiting_hr_hours', 'needs_probe'].includes(job.action_bucket) || hasDirectEmail(job)
    )
  }
  if (statusFilter === 'email_ready') {
    return job.status === 'new' && (
      ['email_ready', 'waiting_hr_hours'].includes(job.action_bucket) || hasDirectEmail(job)
    )
  }
  if (statusFilter === 'needs_probe') {
    return job.status === 'new' && job.action_bucket === 'needs_probe'
  }
  if (statusFilter === 'manual_ready' || statusFilter === 'captcha' || statusFilter === 'auto_fill_ready') {
    return job.status === 'new' && job.action_bucket === 'auto_fill_ready'
  }
  if (statusFilter === 'manual_all_links') {
    return job.status === 'new' && !hasDirectEmail(job) && Boolean(getTargetUrl(job))
  }
  if (statusFilter === 'linkedin') {
    return job.status === 'new' && !hasDirectEmail(job) && job.source === 'linkedin'
  }
  if (statusFilter === 'external_ats') {
    return job.status === 'new' && job.action_bucket === 'auto_fill_ready' && job.source !== 'linkedin'
  }
  if (statusFilter === 'unreachable') {
    return job.status === 'new' && job.action_bucket === 'unreachable'
  }
  if (statusFilter === 'followup_due') {
    return job.action_bucket === 'followup_due'
  }
  if (statusFilter === 'all') {
    return true
  }
  return job.status === statusFilter
}

function autoQueueRank(job) {
  if (job.action_bucket === 'email_ready') return 3
  if (job.action_bucket === 'waiting_hr_hours') return 2
  if (hasDirectEmail(job)) return 2
  if (job.action_bucket === 'needs_probe') return 1
  return 0
}

function CopyKitBar({ applyKit, fallbackLetter, onCopy }) {
  if (!applyKit) return null
  const fields = [
    { label: 'Full Name', text: 'Name', value: applyKit.full_name },
    { label: 'Email', text: 'Email', value: applyKit.email },
    { label: 'Phone', text: 'Phone', value: applyKit.phone },
    { label: 'Location', text: 'Location', value: applyKit.location },
    { label: 'LinkedIn', text: 'LinkedIn', value: applyKit.linkedin },
    { label: 'GitHub', text: 'GitHub', value: applyKit.github },
    { label: 'Portfolio', text: 'Portfolio', value: applyKit.portfolio },
    { label: 'Cover Letter', text: 'Cover Letter', value: fallbackLetter || applyKit.cover_letter },
  ].filter((f) => Boolean((f.value || '').trim()))

  const defs = applyKit.ats_defaults || {}
  const quickAnswers = [
    defs.experience_years ? `Exp: ${defs.experience_years}y` : '',
    defs.notice_period ? `Notice: ${defs.notice_period}` : '',
    Array.isArray(defs.work_authorized_countries) && defs.work_authorized_countries.length
      ? `Work Auth: ${defs.work_authorized_countries.join(', ')}`
      : '',
    defs.expected_salary ? `Expected CTC: ${defs.expected_salary}` : '',
  ].filter(Boolean)

  return (
    <div style={{ display: 'grid', gap: 6 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
        <span style={{ fontSize: '0.76rem', color: 'var(--muted)', fontWeight: 600 }}>1-Click Copy Kit:</span>
        {fields.map((f) => (
          <button key={f.label} type="button" className="btn sm" onClick={() => onCopy(f.label, f.value)}>
            <Copy size={12} /> {f.text}
          </button>
        ))}
      </div>
      {quickAnswers.length > 0 && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', fontSize: '0.74rem', color: 'var(--muted)' }}>
          <span>Saved Form Answers:</span>
          {quickAnswers.map((ans) => (
            <span key={ans} className="pill">{ans}</span>
          ))}
        </div>
      )}
    </div>
  )
}

export default function JobsTab({
  mode = 'auto',
  jobs,
  regions,
  roles,
  stats = {},
  isPremium = false,
  onRequestPremium,
  onReload,
  onNavigateTab,
  onNotify,
  initialJobId = null,
  initialStatusFilter = null,
  onConsumeIntent,
}) {
  const isManual = mode === 'manual'
  const [statusFilter, setStatusFilter] = useState(() => normalizeStatusFilter(initialStatusFilter, mode))
  const [search, setSearch] = useState('')
  const [minScore, setMinScore] = useState(0)
  const [selectedRole, setSelectedRole] = useState('')
  const [selectedRegions, setSelectedRegions] = useState([])
  const [regionOpen, setRegionOpen] = useState(false)
  const [selectedIds, setSelectedIds] = useState([])
  const [activeId, setActiveId] = useState(initialJobId || null)
  const [mobilePane, setMobilePane] = useState(() => (initialJobId ? 'detail' : 'list'))
  const [detail, setDetail] = useState(null)
  const [applyKit, setApplyKit] = useState(null)
  const [subject, setSubject] = useState('')
  const [letter, setLetter] = useState('')
  const [emailOverride, setEmailOverride] = useState('')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState('')
  const [visibleCount, setVisibleCount] = useState(60)
  const [openedIds, setOpenedIds] = useState(() => new Set())
  const [apMeta, setApMeta] = useState(null)
  const [extReady, setExtReady] = useState(
    () => typeof document !== 'undefined' && document.documentElement?.dataset?.pinghrExt === '1',
  )
  const [extGuideOpen, setExtGuideOpen] = useState(false)
  const [importUrl, setImportUrl] = useState('')
  const [importScanAll, setImportScanAll] = useState(true)
  const [importWatchSite, setImportWatchSite] = useState(true)
  const [mobileToolsOpen, setMobileToolsOpen] = useState(false)

  useEffect(() => {
    const onReady = () => setExtReady(true)
    const onMsg = (e) => {
      if (e.source === window && e.data?.type === 'PINGHR_PONG_EXT') setExtReady(true)
    }
    window.addEventListener('pinghr:ext-ready', onReady)
    window.addEventListener('message', onMsg)
    window.postMessage({ type: 'PINGHR_PING_EXT' }, '*')
    return () => {
      window.removeEventListener('pinghr:ext-ready', onReady)
      window.removeEventListener('message', onMsg)
    }
  }, [])

  useEffect(() => {
    if (isManual) return
    let cancelled = false
    apiFetch('/api/outreach/autopilot')
      .then((res) => { if (!cancelled && res?.autopilot) setApMeta(res.autopilot) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [isManual, jobs.length])

  useEffect(() => {
    if (!initialJobId && !initialStatusFilter) return
    if (initialStatusFilter) {
      setStatusFilter(normalizeStatusFilter(initialStatusFilter, mode))
    }
    if (initialJobId) {
      const target = jobs.find((j) => j.id === initialJobId)
      if (target && !initialStatusFilter) {
        if (target.status !== 'new') {
          setStatusFilter(target.status || 'all')
        } else if (isManual) {
          setStatusFilter(target.action_bucket === 'unreachable' ? 'unreachable' : target.action_bucket === 'auto_fill_ready' ? 'manual_ready' : 'manual_all_links')
        } else {
          setStatusFilter('auto_queue')
        }
      }
      setActiveId(initialJobId)
      setMobilePane('detail')
    }
    onConsumeIntent?.()
  }, [initialJobId, initialStatusFilter, mode])

  const jobsById = useMemo(() => new Map(jobs.map((j) => [j.id, j])), [jobs])
  const selectedEmailIds = useMemo(
    () => selectedIds.filter((id) => Boolean((jobsById.get(id)?.email || '').trim())),
    [selectedIds, jobsById],
  )
  const selectedNoEmailIds = useMemo(
    () => selectedIds.filter((id) => !(jobsById.get(id)?.email || '').trim()),
    [selectedIds, jobsById],
  )

  const counts = useMemo(() => {
    let emailReady = 0
    let needsProbe = 0
    let autoQueue = 0
    let manualReady = 0
    let linkedin = 0
    let externalAts = 0
    let allLinks = 0
    let unreachable = 0
    let followUpDue = 0

    for (const j of jobs) {
      if (j.action_bucket === 'followup_due') followUpDue += 1
      if (j.status !== 'new') continue
      const hasEm = hasDirectEmail(j)
      if (['email_ready', 'waiting_hr_hours'].includes(j.action_bucket) || hasEm) {
        emailReady += 1
        autoQueue += 1
      } else if (j.action_bucket === 'needs_probe') {
        needsProbe += 1
        autoQueue += 1
      }
      if (j.action_bucket === 'auto_fill_ready') {
        manualReady += 1
        if (j.source === 'linkedin') linkedin += 1
        else externalAts += 1
      } else if (!hasEm && j.source === 'linkedin') {
        linkedin += 1
      }
      if (!hasEm && getTargetUrl(j)) allLinks += 1
      if (j.action_bucket === 'unreachable') unreachable += 1
    }
    return {
      emailReady, needsProbe, autoQueue, manualReady, linkedin, externalAts, allLinks, unreachable, followUpDue,
    }
  }, [jobs])

  const emailReadyIds = useMemo(
    () => jobs.filter((j) => matchesStatusFilter(j, 'email_ready') && hasDirectEmail(j)).map((j) => j.id),
    [jobs],
  )

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    const list = jobs.filter((j) => {
      if (!matchesStatusFilter(j, statusFilter)) return false
      if (Number(j.score || 0) < Number(minScore || 0)) return false
      if (q) {
        const hay = `${j.title} ${j.company} ${j.location} ${(j.matched || []).join(' ')} ${j.source} ${j.blocker_reason || ''}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    if (statusFilter === 'auto_queue') {
      return [...list].sort((a, b) => {
        const ra = autoQueueRank(a)
        const rb = autoQueueRank(b)
        if (ra !== rb) return rb - ra
        return Number(b.score || 0) - Number(a.score || 0)
      })
    }
    if (isManual && ['manual_ready', 'manual_all_links', 'linkedin', 'external_ats'].includes(statusFilter)) {
      return [...list].sort((a, b) => Number(b.score || 0) - Number(a.score || 0))
    }
    return list
  }, [jobs, statusFilter, search, minScore, isManual])

  useEffect(() => {
    setVisibleCount(60)
  }, [statusFilter, search, minScore])

  const visibleJobs = useMemo(() => filtered.slice(0, visibleCount), [filtered, visibleCount])

  useEffect(() => {
    if (!filtered.length) {
      setActiveId(null)
      setDetail(null)
      return
    }
    if (!activeId || !filtered.some((j) => j.id === activeId)) {
      setActiveId(filtered[0].id)
    }
  }, [filtered, activeId])

  useEffect(() => {
    if (!activeId) return
    let cancelled = false
    apiFetch(`/api/jobs/${activeId}`)
      .then((d) => {
        if (cancelled) return
        setDetail(d)
        setSubject(d.email_subject || '')
        setLetter(d.cover_letter || '')
        setEmailOverride(d.email || '')
        setNotes(d.notes || '')
      })
      .catch((e) => onNotify(e.message, 'err'))
    apiFetch(`/api/jobs/${activeId}/apply-kit`)
      .then((res) => {
        if (cancelled) return
        const k = res?.kit || null
        setApplyKit(k)
        if (k && isManual) {
          window.postMessage({ type: 'PINGHR_STAGE_KIT', kit: k }, '*')
        }
      })
      .catch(() => { if (!cancelled) setApplyKit(null) })
    return () => { cancelled = true }
  }, [activeId, isManual])

  function markOpened(jobId, explicitJob = null) {
    setOpenedIds((prev) => {
      if (prev.has(jobId)) return prev
      const next = new Set(prev)
      next.add(jobId)
      return next
    })
    if (applyKit && detail && detail.id === jobId) {
      window.postMessage({
        type: 'PINGHR_STAGE_KIT',
        kit: {
          ...applyKit,
          cover_letter: letter || applyKit.cover_letter,
          user_job_id: jobId,
          job_title: detail.title,
          company: detail.company,
        },
      }, '*')
    }
    apiFetch(`/api/jobs/${jobId}/stage-manual-apply`, { method: 'POST' })
      .then((res) => {
        if (res?.kit) {
          window.postMessage({ type: 'PINGHR_STAGE_KIT', kit: res.kit }, '*')
        }
      })
      .catch(() => {})
    if (explicitJob && explicitJob.id !== detail?.id) {
      setActiveId(explicitJob.id)
    }
  }

  function toggleRegion(id) {
    setSelectedRegions((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  }

  function toggleSelect(id) {
    setSelectedIds((prev) => prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
  }

  async function runFetch(useCacheOnly = false, demo = false) {
    setBusy(demo ? 'demo' : useCacheOnly ? 'cache' : 'fetch')
    try {
      const res = await apiFetch('/api/jobs/fetch', {
        method: 'POST',
        body: { regions: selectedRegions, role: selectedRole, use_cache_only: useCacheOnly, demo },
      })
      const diag = res.diagnostics || {}
      if (res.added > 0) {
        onNotify(`Matched ${res.added} new job(s) for your profile.`, 'ok')
      } else if ((diag.catalog_checked || 0) > 0) {
        const locHint = (diag.active_location_filter || []).length
          ? ` (Location filter [${diag.active_location_filter.join(', ')}] skipped ${diag.skipped_location_or_exclude || 0}; Min Score ${diag.min_score} skipped ${diag.skipped_min_score || 0})`
          : ` (${diag.skipped_location_or_exclude || 0} excluded, ${diag.skipped_min_score || 0} below Min Score ${diag.min_score})`
        onNotify(`Checked ${diag.catalog_checked} jobs, 0 new matches${locHint}.`, 'warn')
      } else {
        onNotify('0 live jobs returned for this filter. Try clearing Regions/Role or click "Partner Leads".', 'warn')
      }
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSeedPartners() {
    setBusy('partners')
    try {
      const res = await apiFetch('/api/jobs/seed-partners', { method: 'POST', body: { regions: selectedRegions } })
      onNotify(`Added ${res.added} verified partner lead(s) (${res.skipped} skipped).`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleImportJobUrl(e) {
    e?.preventDefault?.()
    const cleanUrl = importUrl.trim()
    if (!cleanUrl) {
      onNotify('Paste a company job or careers page URL first.', 'warn')
      return
    }
    setBusy('import-url')
    try {
      const res = await apiFetch('/api/jobs/import-url', {
        method: 'POST',
        body: {
          url: cleanUrl,
          scan_directory: importScanAll,
          auto_apply_now: true,
          save_career_site: importWatchSite,
        },
      })
      setImportUrl('')
      onNotify(
        `Scanned ${res.scanned} page(s) · matched ${res.matched} (${res.added} new) · auto-sent ${res.applied} HR email(s)`
          + (res.site_saved ? ' · saved to Autopilot watch' : ''),
        res.matched > 0 ? 'ok' : 'warn',
      )
      await onReload()
      if (res.matched_ids?.length) {
        const firstItem = res.items?.[0]
        if (firstItem?.status === 'applied') {
          setStatusFilter('applied')
        } else if (!isManual && firstItem && !firstItem.email) {
          setStatusFilter('all')
        }
        setActiveId(res.matched_ids[0])
      }
    } catch (err) {
      onNotify(err.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleAutopilotAction(action) {
    if (!isPremium && action !== 'stop') {
      onNotify('24/7 Autopilot requires a Premium account.', 'warn')
      onRequestPremium?.()
      return
    }
    setBusy(`ap-${action}`)
    try {
      const res = await apiFetch('/api/outreach/autopilot', { method: 'POST', body: { action } })
      if (res?.autopilot) setApMeta(res.autopilot)
      onNotify(res.message || 'Autopilot updated.', 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSaveDraft() {
    if (!detail) return
    setBusy('save')
    try {
      await apiFetch(`/api/jobs/${detail.id}/letter`, {
        method: 'POST',
        body: { subject, letter, email_override: emailOverride },
      })
      onNotify('Saved draft & recipient email.', 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleRedraft(ids) {
    setBusy('redraft')
    try {
      await apiFetch('/api/jobs/redraft', { method: 'POST', body: { ids } })
      onNotify(`Re-drafted ${ids.length} cover letter(s).`, 'ok')
      if (detail && ids.includes(detail.id)) {
        const d = await apiFetch(`/api/jobs/${detail.id}`)
        setDetail(d)
        setSubject(d.email_subject || '')
        setLetter(d.cover_letter || '')
      }
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSend(ids, refreshContent = false) {
    if (!ids.length) return
    if (ids.length === 1 && detail && ids[0] === detail.id) {
      await apiFetch(`/api/jobs/${detail.id}/letter`, {
        method: 'POST',
        body: { subject, letter, email_override: emailOverride },
      })
    }
    setBusy('send')
    try {
      const res = await apiFetch('/api/outreach/apply-batch', {
        method: 'POST',
        body: { ids, refresh_content: refreshContent },
      })
      const skipReasons = {}
      for (const sk of res.skipped || []) {
        const rsn = sk?.reason || 'skipped'
        skipReasons[rsn] = (skipReasons[rsn] || 0) + 1
      }
      const topSkip = Object.entries(skipReasons)
        .sort((a, b) => b[1] - a[1])
        .slice(0, 2)
        .map(([r, cnt]) => `${cnt} ${r}`)
        .join('; ')
      const skipNote = topSkip ? ` (${topSkip})` : ''
      const msg = `Sent ${res.sent.length}, skipped ${res.skipped.length}${skipNote}, errors ${res.errors.length}.`
      const type = res.errors.length ? 'warn' : (res.sent.length === 0 && res.skipped.length > 0 ? 'warn' : 'ok')
      onNotify(res.errors.length ? `${msg} (${res.errors[0].error})` : msg, type)
      setSelectedIds([])
      await onReload()
      if (detail && ids.includes(detail.id)) {
        const d = await apiFetch(`/api/jobs/${detail.id}`)
        setDetail(d)
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSendAllReady() {
    if (!emailReadyIds.length) return
    if (!isPremium && emailReadyIds.length > 1) {
      onNotify('Bulk send is a Premium feature — sending the top Email-Ready job.', 'warn')
      await handleSend([emailReadyIds[0]], false)
      return
    }
    await handleSend(emailReadyIds, false)
  }

  async function handleFindEmail() {
    if (!detail) return
    setBusy('find-email')
    try {
      const res = await apiFetch(`/api/jobs/${detail.id}/find-email`, { method: 'POST' })
      if (res.ok) {
        setEmailOverride(res.email)
        onNotify(`Found deliverable HR email: ${res.email}`, 'ok')
        await onReload()
      } else {
        onNotify(res.message || 'No HR email found.', 'warn')
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleFindEmailsBatch(ids) {
    if (!ids.length) return
    setBusy('find-batch')
    try {
      const res = await apiFetch('/api/jobs/find-emails-batch', {
        method: 'POST',
        body: { ids, limit: 12 },
      })
      onNotify(
        res.found > 0
          ? `Probed ${res.checked} job(s) -> found ${res.found} deliverable HR email(s)!`
          : `Probed ${res.checked} job(s) -> no direct HR email exposed (moved to Manual Apply Queue where applicable).`,
        res.found > 0 ? 'ok' : 'warn',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleVerifyMx() {
    if (!emailOverride.trim()) return onNotify('Enter an email address first.', 'warn')
    setBusy('mx')
    try {
      const res = await apiFetch('/api/jobs/verify-mx', { method: 'POST', body: { email: emailOverride } })
      onNotify(res.reason, res.valid ? 'ok' : 'err')
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleRecoverBounced() {
    setBusy('recover')
    try {
      const res = await apiFetch('/api/jobs/recover-bounced', { method: 'POST' })
      onNotify(
        `Analyzed ${res.checked} bounced job(s): ${res.fixed_typo} typo(s) fixed, ${res.found_alt_email} alt email(s) found, ${res.converted_web_apply} moved to Manual Apply.`,
        'ok',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleAutoFill() {
    if (!detail) return
    markOpened(detail.id)
    setBusy('autofill')
    try {
      const res = await apiFetch(`/api/jobs/${detail.id}/auto-fill`, { method: 'POST' })
      onNotify(res.message || 'Auto-fill finished.', res.ok ? 'ok' : 'warn')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleGuidedStep(nextStatus) {
    if (!detail) return
    const curIdx = filtered.findIndex((j) => j.id === detail.id)
    const nextJob = curIdx >= 0 && curIdx + 1 < filtered.length ? filtered[curIdx + 1] : null
    await handleMark(detail.id, nextStatus)
    if (nextJob) {
      setActiveId(nextJob.id)
    }
  }

  async function handleWebApplyBatch() {
    setBusy('web-batch')
    try {
      const res = await apiFetch('/api/jobs/web-apply-batch', {
        method: 'POST',
        body: { ids: selectedNoEmailIds, limit: 5 },
      })
      onNotify(
        `Web Auto-Apply: ${res.submitted} submitted, ${res.auto_fill_ready} moved to Manual Apply, ${res.archived} dead archived.`,
        res.submitted > 0 ? 'ok' : 'warn',
      )
      setSelectedIds([])
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleArchiveDead() {
    setBusy('archive')
    try {
      const res = await apiFetch('/api/jobs/archive-unreachable', { method: 'POST' })
      onNotify(`Archived ${res.archived} unreachable stub(s).`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSendFollowUps() {
    setBusy('followup')
    try {
      const res = await apiFetch('/api/outreach/follow-up-due', { method: 'POST', body: { limit: 5 } })
      onNotify(
        res.sent?.length
          ? `Sent ${res.sent.length} polite 5-day follow-up(s)!`
          : (res.errors?.length ? res.errors[0].error : 'No follow-ups sent.'),
        res.sent?.length ? 'ok' : 'warn',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function copyField(label, value) {
    if (!value) return onNotify(`No ${label} set in Profile.`, 'warn')
    try {
      await navigator.clipboard.writeText(value)
      onNotify(`Copied ${label} to clipboard.`, 'ok')
    } catch {
      onNotify(`Could not copy ${label}.`, 'err')
    }
  }

  async function handleMark(id, status) {
    try {
      await apiFetch(`/api/jobs/${id}/mark`, { method: 'POST', body: { status } })
      if (detail && detail.id === id) {
        setDetail((prev) => (prev ? { ...prev, status } : prev))
      }
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  async function handleBulkStatus(status) {
    if (!selectedIds.length) return
    await apiFetch('/api/jobs/mark-bulk', { method: 'POST', body: { ids: selectedIds, status } })
    onNotify(`Marked ${selectedIds.length} job(s) as ${status}.`, 'ok')
    setSelectedIds([])
    await onReload()
  }

  async function handleMarkOpenedApplied() {
    const ids = jobs.filter((j) => j.status === 'new' && openedIds.has(j.id)).map((j) => j.id)
    if (!ids.length) return
    await apiFetch('/api/jobs/mark-bulk', { method: 'POST', body: { ids, status: 'applied' } })
    onNotify(`Marked ${ids.length} opened job(s) as applied.`, 'ok')
    setOpenedIds(new Set())
    await onReload()
  }

  async function handleAnalyzeJobs() {
    setBusy('analyze')
    try {
      const res = await apiFetch('/api/outreach/analyze-jobs', { method: 'POST' })
      const imapMsg = res.imap_error ? ` (IMAP: ${res.imap_error})` : ` · checked ${res.checked || 0} inbox msg(s)`
      onNotify(`Analyzed mail responses & updated Next-Action notes on ${res.updated_notes ?? 0} job(s)${imapMsg}.`, 'ok')
      await onReload()
      if (detail) {
        const d = await apiFetch(`/api/jobs/${detail.id}`)
        setDetail(d)
        setNotes(d.notes || '')
      }
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleSyncSentMail() {
    setBusy('sync-sent')
    try {
      const res = await apiFetch('/api/outreach/sync-sent-mail', { method: 'POST', body: { days: 180 } })
      onNotify(
        `Scanned ${res.scanned_sent} Sent emails -> marked ${res.queue_marked_applied} queued job(s) Already Applied & guarded ${res.new_sent_recipients} recipient(s)!`,
        'ok',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function handleRecheckSkippedFailed() {
    setBusy('recheck')
    try {
      const res = await apiFetch('/api/outreach/recheck-skipped', { method: 'POST' })
      onNotify(
        `Rechecked ${res.checked || 0} skipped/failed job(s): ${res.recovered || 0} recovered to queue, ${res.discarded || 0} unapply-able removed.`,
        (res.recovered || 0) > 0 ? 'ok' : 'warn',
      )
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    } finally {
      setBusy('')
    }
  }

  async function downloadBlobFile(urlPath, fallbackName, okLabel) {
    try {
      const resp = await fetch(urlPath, { credentials: 'include' })
      if (!resp.ok) throw new Error(`Download failed (${resp.status})`)
      const blob = await resp.blob()
      const cd = resp.headers.get('content-disposition') || ''
      const m = cd.match(/filename="([^"]+)"/)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = m ? m[1] : fallbackName
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      const tNote = resp.headers.get('x-tailor-note')
      onNotify(tNote ? `${okLabel}: ${tNote}` : okLabel, 'ok')
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  async function handleSaveNote() {
    if (!detail) return
    await apiFetch(`/api/jobs/${detail.id}/note`, { method: 'POST', body: { notes } })
    onNotify('Saved notes.', 'ok')
    await onReload()
  }

  async function handleWorkweekChange(val) {
    if (!detail) return
    try {
      await apiFetch(`/api/jobs/${detail.id}/workweek`, {
        method: 'POST',
        body: { workweek_override: val },
      })
      const d = await apiFetch(`/api/jobs/${detail.id}`)
      setDetail(d)
      onNotify(`Workweek schedule updated (${val === 'weekend_ok' ? 'Sat / Weekend Working' : val === 'five_day' ? 'Strict 5-Day' : 'Auto'}).`, 'ok')
      await onReload()
    } catch (e) {
      onNotify(e.message, 'err')
    }
  }

  const apRunning = Boolean(apMeta?.running ?? stats?.autopilot_running)
  const apInterval = apMeta?.interval_min ?? 5
  const apMaxCycle = apMeta?.max_per_cycle ?? 0
  const filterTabs = isManual
    ? [
        { id: 'manual_ready', label: `Ready to Apply (${counts.manualReady})` },
        { id: 'linkedin', label: `LinkedIn (${counts.linkedin})` },
        { id: 'external_ats', label: `External ATS / Workday (${counts.externalAts})` },
        { id: 'manual_all_links', label: `All Openable Links (${counts.allLinks})` },
        ...(counts.unreachable > 0 ? [{ id: 'unreachable', label: `Blocked / Dead (${counts.unreachable})` }] : []),
        { id: 'applied', label: 'Applied' },
        { id: 'skip', label: 'Skipped' },
      ]
    : [
        { id: 'auto_queue', label: `Auto Queue (${counts.autoQueue})` },
        { id: 'email_ready', label: `Email Ready (${counts.emailReady})` },
        { id: 'needs_probe', label: `Needs Probe (${counts.needsProbe})` },
        ...(counts.followUpDue > 0 ? [{ id: 'followup_due', label: `Follow-Up Due (${counts.followUpDue})` }] : []),
        { id: 'applied', label: 'Applied' },
        { id: 'bounced', label: 'Bounced' },
        { id: 'skip', label: 'Skipped' },
      ]

  const detailTargetUrl = getTargetUrl(detail)
  const detailHost = getHostLabel(detailTargetUrl)
  const openedPendingCount = useMemo(
    () => jobs.filter((j) => j.status === 'new' && openedIds.has(j.id)).length,
    [jobs, openedIds],
  )

  return (
    <div>
      <div className={`jobs-top-controls ${mobilePane === 'detail' && detail ? 'mobile-hide-on-detail' : ''}`}>
      {/* Mode Command Banner */}
      {!isManual ? (
        <div className={`banner ${apRunning ? 'ok' : ''}`} style={{ flexWrap: 'wrap', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', fontWeight: 700 }}>
              <span className={`dot ${apRunning ? 'on' : 'off'}`} />
              {apRunning
                ? `Autopilot LIVE · Refresh every ${apInterval}m · ${apMaxCycle === 0 ? 'Instant Apply All' : `Max ${apMaxCycle}/cycle`}`
                : 'Autopilot Paused — Emails wait until Send or Start'}
            </span>
            {apMeta?.next_run && (
              <span style={{ fontSize: '0.78rem', opacity: 0.85 }}>Next refresh: {apMeta.next_run}</span>
            )}
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn sm green"
              disabled={!!busy || emailReadyIds.length === 0}
              onClick={handleSendAllReady}
              title="Send email + resume immediately to Email-Ready jobs"
            >
              <Send size={13} /> {busy === 'send' ? 'Sending...' : `Send Email-Ready Now (${emailReadyIds.length})`}
            </button>
            <button
              type="button"
              className="btn sm primary"
              disabled={!!busy}
              onClick={() => handleAutopilotAction('run_once')}
            >
              <Zap size={13} /> {busy === 'ap-run_once' ? 'Running...' : 'Run Instant Cycle'}
            </button>
            <button
              type="button"
              className="btn sm mobile-tools-toggle"
              onClick={() => setMobileToolsOpen((v) => !v)}
            >
              {mobileToolsOpen ? 'Hide Tools ▴' : 'Filters & URL ▾'}
            </button>
            <div className={`jobs-extra-controls ${mobileToolsOpen ? 'open' : ''}`}>
              <button
                type="button"
                className="btn sm"
                disabled={!!busy}
                onClick={handleAnalyzeJobs}
                title="Check inbox mail responses, decide next step, and write a note on every job"
              >
                <Mail size={13} /> {busy === 'analyze' ? 'Analyzing...' : 'Check Mails & Analyze'}
              </button>
              <button
                type="button"
                className="btn sm"
                disabled={!!busy}
                onClick={handleSyncSentMail}
                title="Check Sent Mail folder and mark already-emailed companies/jobs as Applied so no duplicates are sent"
              >
                <ShieldCheck size={13} /> {busy === 'sync-sent' ? 'Syncing Sent...' : 'Sync Sent Mail'}
              </button>
              <button
                type="button"
                className="btn sm"
                disabled={!!busy}
                onClick={handleRecheckSkippedFailed}
                title="Within-24h recheck: promote apply-able skipped/failed jobs back to queue and remove unapply-able ones"
              >
                <RefreshCw size={13} />{' '}
                {busy === 'recheck'
                  ? 'Rechecking...'
                  : `Recheck Skipped/Failed${(stats?.skipped || 0) + (stats?.bounced || 0) > 0 ? ` (${(stats.skipped || 0) + (stats.bounced || 0)})` : ''}`}
              </button>
              {apRunning ? (
                <button type="button" className="btn sm amber" disabled={!!busy} onClick={() => handleAutopilotAction('stop')}>
                  <Pause size={13} /> Pause
                </button>
              ) : (
                <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleAutopilotAction('start')}>
                  <Play size={13} /> Start 24/7
                </button>
              )}
              <button type="button" className="btn sm" onClick={() => onNavigateTab?.('autopilot')}>
                <Activity size={13} /> Settings &amp; Radar
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div style={{ display: 'grid', gap: 10, marginBottom: 12 }}>
          <div className="banner warn" style={{ flexWrap: 'wrap', gap: 10, marginBottom: 0 }}>
            <div>
              <strong>Manual Apply Menu:</strong>{' '}
              {counts.manualReady} job(s) ready to open · <strong>{openedIds.size}</strong> opened
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <button
                type="button"
                className="btn sm mobile-tools-toggle"
                onClick={() => setMobileToolsOpen((v) => !v)}
              >
                {mobileToolsOpen ? 'Hide Tools ▴' : 'Chrome & URL Tools ▾'}
              </button>
              <div className={`jobs-extra-controls ${mobileToolsOpen ? 'open' : ''}`}>
                {extReady ? (
                  <span className="pill high" title="Links open in your logged-in Chrome profile with PingHR Auto-Fill active">
                    <span className="dot on" /> Running Chrome Connected ✓
                  </span>
                ) : (
                  <button
                    type="button"
                    className="btn sm primary"
                    onClick={() => setExtGuideOpen((v) => !v)}
                    title="Connect Auto-Fill directly to your normal logged-in Chrome profile"
                  >
                    <Wand2 size={13} /> Connect Running Chrome Profile (15s Setup)
                  </button>
                )}
                <button type="button" className="btn sm" onClick={() => setExtGuideOpen((v) => !v)}>
                  {extGuideOpen ? 'Hide Chrome Setup' : 'Chrome Extension'}
                </button>
                {openedPendingCount > 0 && (
                  <button type="button" className="btn sm green" disabled={!!busy} onClick={handleMarkOpenedApplied}>
                    Mark Opened Applied ({openedPendingCount})
                  </button>
                )}
                {counts.unreachable > 0 && (
                  <button type="button" className="btn sm" disabled={!!busy} onClick={handleArchiveDead}>
                    {busy === 'archive' ? 'Archiving...' : `Archive Dead (${counts.unreachable})`}
                  </button>
                )}
                <button type="button" className="btn sm" onClick={() => onNavigateTab?.('auto_apply')}>
                  <Zap size={13} /> Go to Auto Apply ({counts.autoQueue})
                </button>
              </div>
            </div>
          </div>

          {extGuideOpen && (
            <div className="card" style={{ borderColor: 'rgba(99,102,241,0.45)', background: 'var(--panel-2)', padding: 14 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                <strong style={{ fontSize: '0.94rem' }}>
                  ⚡ Auto-Fill Directly Inside Your Normal Logged-In Chrome Profile
                </strong>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  <a className="btn sm primary" href="/api/jobs/extension.zip" style={{ textDecoration: 'none' }}>
                    <Download size={13} /> Download Extension (.zip)
                  </a>
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() => copyField('Extension Path', String.raw`d:\self made projects\job seeker\chrome_extension`)}
                  >
                    <Copy size={12} /> Copy Folder Path
                  </button>
                </div>
              </div>
              <div style={{ fontSize: '0.82rem', color: 'var(--muted)', display: 'grid', gap: 4 }}>
                <div>Why: Opening links uses your active Chrome logins (LinkedIn, Workday, Google), while this extension adds the floating <strong>⚡ PingHR Auto-Fill</strong> helper &amp; attaches your Resume PDF directly inside those tabs.</div>
                <div><strong>1.</strong> Open <code style={{ color: 'var(--text)' }}>chrome://extensions</code> in this Chrome window and switch on <strong>Developer mode</strong> (top-right).</div>
                <div><strong>2.</strong> Click <strong>Load unpacked</strong> → choose <code style={{ color: 'var(--text)' }}>d:\self made projects\job seeker\chrome_extension</code> (or unzip the downloaded ZIP).</div>
                <div><strong>3.</strong> Refresh this PingHR page once — badge changes to <strong>Running Chrome Connected ✓</strong>. Then click <strong>Open Application Page ↗</strong> on any job!</div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Direct Company Career / Job URL Importer */}
      <div className={`jobs-extra-controls ${mobileToolsOpen ? 'open' : ''}`}>
      <form
        onSubmit={handleImportJobUrl}
        className="card url-import-form"
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.84rem', fontWeight: 600 }}>
          <Globe size={14} color="#818cf8" />
          <span>Company Career / Job URL:</span>
        </div>
        <input
          className="input url-import-input"
          placeholder="Paste company career or job URL (https://...)"
          value={importUrl}
          onChange={(e) => setImportUrl(e.target.value)}
        />
        <label style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: '0.79rem', color: 'var(--muted)', cursor: 'pointer' }}>
          <input type="checkbox" checked={importScanAll} onChange={(e) => setImportScanAll(e.target.checked)} />
          Scan sibling jobs
        </label>
        <label style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: '0.79rem', color: 'var(--muted)', cursor: 'pointer' }}>
          <input type="checkbox" checked={importWatchSite} onChange={(e) => setImportWatchSite(e.target.checked)} />
          Watch in Autopilot
        </label>
        <button type="submit" className="btn sm primary" disabled={!!busy}>
          <Zap size={13} /> {busy === 'import-url' ? 'Scanning & Applying...' : 'Scan & Apply'}
        </button>
      </form>
      </div>

      {/* Search & Fetch Toolbar */}
      <div className="toolbar">
        <div style={{ position: 'relative', flex: '1 1 210px' }}>
          <Search size={14} style={{ position: 'absolute', left: 10, top: 11, color: 'var(--muted)' }} />
          <input
            className="input"
            style={{ paddingLeft: 30 }}
            placeholder="Filter title, company, skill, location..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <select className="input toolbar-select" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
          {filterTabs.map((ft) => (
            <option key={ft.id} value={ft.id}>{ft.label}</option>
          ))}
          <option value="interview">Interview</option>
          <option value="offer">Offer</option>
          <option value="rejected">Rejected</option>
          <option value="all">All Jobs ({jobs.length})</option>
        </select>

        <div className={`jobs-extra-controls ${mobileToolsOpen ? 'open' : ''}`}>
          <select className="input toolbar-select-sm" value={selectedRole} onChange={(e) => setSelectedRole(e.target.value)}>
            <option value="">All Roles</option>
            {roles.map((r) => <option key={r} value={r}>{r.toUpperCase()}</option>)}
          </select>

          <div className="pop-wrap">
            <button type="button" className="btn" onClick={() => setRegionOpen((v) => !v)}>
              Regions ({selectedRegions.length || 'All'})
            </button>
            {regionOpen && (
              <div className="popover">
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                  <strong style={{ fontSize: '0.84rem' }}>Target Regions</strong>
                  <button type="button" className="btn sm" onClick={() => setSelectedRegions([])}>Clear</button>
                </div>
                <div className="chip-grid">
                  {regions.map((r) => (
                    <button
                      key={r.id}
                      type="button"
                      className={`chip-btn ${selectedRegions.includes(r.id) ? 'active' : ''}`}
                      onClick={() => toggleRegion(r.id)}
                    >
                      {r.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>

          <input
            className="input toolbar-score-input"
            type="number"
            min={0}
            max={100}
            title="Minimum match score"
            value={minScore}
            onChange={(e) => setMinScore(e.target.value)}
          />
        </div>

        <button type="button" className="btn primary" disabled={!!busy} onClick={() => runFetch(false, false)}>
          <RefreshCw size={14} /> {busy === 'fetch' ? 'Fetching...' : 'Find Live Jobs'}
        </button>

        <div className={`jobs-extra-controls ${mobileToolsOpen ? 'open' : ''}`}>
          <button type="button" className="btn" disabled={!!busy} onClick={() => runFetch(true, false)} title="Match cached shared jobs instantly">
            <Sparkles size={14} /> {busy === 'cache' ? 'Matching...' : 'Quick Match'}
          </button>

          {!isManual && (
            <>
              <button type="button" className="btn" disabled={!!busy} onClick={handleSeedPartners}>
                Partner Leads
              </button>
              <button
                type="button"
                className="btn"
                disabled={!!busy}
                onClick={handleWebApplyBatch}
                title="Attempt headless Playwright auto-apply on up to 5 ATS-form jobs"
              >
                <Wand2 size={14} /> {busy === 'web-batch' ? 'Applying...' : 'Web Auto-Apply (5)'}
              </button>
              {counts.followUpDue > 0 && (
                <button type="button" className="btn primary" disabled={!!busy} onClick={handleSendFollowUps}>
                  {busy === 'followup' ? 'Following up...' : `Send Follow-Ups (${counts.followUpDue})`}
                </button>
              )}
              <button type="button" className="btn" disabled={!!busy} onClick={handleRecoverBounced} title="Analyze bounced jobs, fix typos/emails, or move to Manual Apply">
                <RefreshCw size={14} /> {busy === 'recover' ? 'Recovering...' : 'Recover Bounced'}
              </button>
            </>
          )}

          <a className="btn" href="/api/jobs/export.csv">
            <Download size={14} /> CSV
          </a>
        </div>
      </div>

      {/* Quick Filter Chips */}
      <div className={`jobs-extra-controls ${mobileToolsOpen ? 'open' : ''}`}>
        <div className="chip-grid" style={{ marginBottom: 12 }}>
          {filterTabs.map((ft) => (
            <button
              key={ft.id}
              type="button"
              className={`chip-btn ${statusFilter === ft.id ? 'active' : ''}`}
              onClick={() => setStatusFilter(ft.id)}
            >
              {ft.label}
            </button>
          ))}
        </div>
      </div>
      </div>

      {selectedIds.length > 0 && (
        <div className="banner warn">
          <span>
            <strong>{selectedIds.length}</strong> selected ({selectedEmailIds.length} Email-Ready, {selectedNoEmailIds.length} Link/Web)
          </span>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {selectedEmailIds.length > 0 && (
              <button
                type="button"
                className="btn sm green"
                disabled={!!busy}
                onClick={() => {
                  if (!isPremium && selectedEmailIds.length > 1) {
                    onNotify('Bulk send is a Premium feature (Free allows 1 email at a time).', 'warn')
                    onRequestPremium?.()
                    return
                  }
                  handleSend(selectedEmailIds, false)
                }}
              >
                <Send size={13} /> Send Email ({selectedEmailIds.length}) {(!isPremium && selectedEmailIds.length > 1) ? '(PRO)' : ''}
              </button>
            )}
            {selectedNoEmailIds.length > 0 && (
              <button
                type="button"
                className="btn sm primary"
                disabled={!!busy}
                onClick={() => handleFindEmailsBatch(selectedNoEmailIds)}
                title="Scan company websites for HR emails on up to 12 selected jobs"
              >
                <Search size={13} /> {busy === 'find-batch' ? 'Finding...' : `Find HR Emails (${Math.min(12, selectedNoEmailIds.length)})`}
              </button>
            )}
            {isManual && (
              <button type="button" className="btn sm green" disabled={!!busy} onClick={() => handleBulkStatus('applied')}>
                Mark Applied ({selectedIds.length})
              </button>
            )}
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleRedraft(selectedIds)}>
              <Wand2 size={13} /> Redraft
            </button>
            <button type="button" className="btn sm red" onClick={() => handleBulkStatus('skip')}>Skip</button>
          </div>
        </div>
      )}

      <div className={`split-layout ${mobilePane === 'detail' && detail ? 'mobile-detail' : ''}`}>
        <div className="split-left">
          <div className="list-head">
            <span>{filtered.length} matching job(s)</span>
            <div style={{ display: 'flex', gap: 6 }}>
              {!isManual && statusFilter !== 'email_ready' && counts.emailReady > 0 && (
                <button
                  type="button"
                  className="btn sm green"
                  onClick={() => {
                    const emailIds = filtered.filter((j) => hasDirectEmail(j)).map((j) => j.id)
                    setSelectedIds(emailIds)
                    onNotify(`Selected ${emailIds.length} Email-Ready job(s).`, 'ok')
                  }}
                >
                  Select Email-Ready ({filtered.filter((j) => hasDirectEmail(j)).length})
                </button>
              )}
              <button
                type="button"
                className="btn sm"
                onClick={() => setSelectedIds(selectedIds.length === filtered.length ? [] : filtered.map((j) => j.id))}
              >
                <CheckSquare size={13} /> {selectedIds.length === filtered.length && filtered.length > 0 ? 'Unselect All' : 'Select All'}
              </button>
            </div>
          </div>
          <div className="job-list">
            {filtered.length === 0 ? (
              <div style={{ padding: 28, textAlign: 'center', color: 'var(--muted)' }}>
                <p>{isManual ? 'No manual-apply jobs in this filter right now.' : 'No auto-apply jobs in this filter yet.'}</p>
                <div style={{ display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
                  <button type="button" className="btn primary" onClick={() => runFetch(false, false)}>Find Live Jobs</button>
                  {isManual && counts.allLinks > 0 && statusFilter !== 'manual_all_links' && (
                    <button type="button" className="btn" onClick={() => setStatusFilter('manual_all_links')}>
                      Show All Non-Email Links ({counts.allLinks})
                    </button>
                  )}
                  <button type="button" className="btn" onClick={() => runFetch(false, true)}>Load Demo Jobs</button>
                </div>
              </div>
            ) : (
              <>
                {visibleJobs.map((j) => {
                  const rowUrl = getTargetUrl(j)
                  const rowHost = getHostLabel(rowUrl)
                  const wasOpened = openedIds.has(j.id)
                  return (
                    <div
                      key={j.id}
                      className={`job-card ${activeId === j.id ? 'active' : ''}`}
                      onClick={() => {
                        setActiveId(j.id)
                        setMobilePane('detail')
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(j.id)}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => toggleSelect(j.id)}
                        style={{ marginTop: 4 }}
                      />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6, alignItems: 'center' }}>
                          <strong style={{ fontSize: '0.92rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{j.title}</strong>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 5, flexShrink: 0 }}>
                            {isManual && rowUrl && (
                              <a
                                className="btn sm primary"
                                style={{ padding: '2px 7px', fontSize: '0.72rem', textDecoration: 'none' }}
                                href={rowUrl}
                                target="_blank"
                                rel="noreferrer"
                                onClick={(e) => {
                                  e.stopPropagation()
                                  markOpened(j.id, j)
                                }}
                                title={`Open ${rowUrl}`}
                              >
                                <ExternalLink size={11} /> Open
                              </a>
                            )}
                            <span className={`pill ${j.score >= 60 ? 'high' : 'mid'}`}>{j.score}%</span>
                          </div>
                        </div>
                        <div style={{ fontSize: '0.82rem', color: 'var(--muted)', marginTop: 2 }}>
                          {j.company || 'Company'} · {j.location || 'Remote'}
                        </div>
                        <div className="chip-grid" style={{ marginTop: 6 }}>
                          <span className="pill">{j.source}</span>
                          {isManual && rowHost && <span className="pill mid">{rowHost}</span>}
                          {!isManual && (
                            <span className={`pill ${j.tz_window === 'morning' ? 'high' : (j.tz_window === 'business' || j.tz_window === 'saturday_open') ? 'mid' : ''}`}>{j.tz_badge}</span>
                          )}
                          {j.action_bucket === 'email_ready' && <span className="pill high"><Mail size={11} /> Ready to Email</span>}
                          {j.action_bucket === 'waiting_hr_hours' && <span className="pill mid"><Mail size={11} /> Waiting HR Hours</span>}
                          {j.action_bucket === 'auto_fill_ready' && !j.moved_from_failure && <span className="pill amber">Manual / Chrome Auto-Fill</span>}
                          {j.moved_from_failure && j.status === 'new' && <span className="pill bounce">Email Failed → Manual</span>}
                          {j.action_bucket === 'needs_probe' && <span className="pill">Needs Discovery</span>}
                          {j.action_bucket === 'unreachable' && <span className="pill warn">No Form/Email</span>}
                          {j.action_bucket === 'followup_due' && <span className="pill mid">Follow-Up Due</span>}
                          {j.status === 'skip' && j.skip_reason && <span className="pill warn">{j.skip_reason}</span>}
                          {wasOpened && <span className="pill high">Opened ✓</span>}
                          {j.replied_at && j.reply_kind !== 'bounce' && <span className="pill high">{j.reply_kind === 'auto_ack' ? 'Auto-Ack' : 'Replied'}</span>}
                        </div>
                      </div>
                    </div>
                  )
                })}
                {filtered.length > visibleJobs.length && (
                  <div style={{ padding: '12px 10px', textAlign: 'center', display: 'flex', gap: 8, justifyContent: 'center', alignItems: 'center', flexWrap: 'wrap' }}>
                    <span style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
                      Showing {visibleJobs.length} of {filtered.length}
                    </span>
                    <button type="button" className="btn sm primary" onClick={() => setVisibleCount((c) => c + 60)}>
                      Load 60 More
                    </button>
                    <button type="button" className="btn sm" onClick={() => setVisibleCount(filtered.length)}>
                      Show All ({filtered.length})
                    </button>
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        <div className="split-right">
          {!detail ? (
            <div style={{ padding: 36, textAlign: 'center', color: 'var(--muted)' }}>
              {isManual
                ? 'Select a job on the left to open its application page, copy your details, or launch 1-Click Chrome Auto-Fill.'
                : 'Select a job on the left to review its match score, HR email, and tailored cover letter.'}
            </div>
          ) : (
            <div>
              <div className="mobile-back-bar">
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => setMobilePane('list')}
                >
                  <ArrowLeft size={14} /> Back to Jobs ({filtered.length})
                </button>
                <span className={`pill ${detail.score >= 60 ? 'high' : 'mid'}`}>Match {detail.score}%</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, marginBottom: 12, flexWrap: 'wrap' }}>
                <div>
                  <h3 style={{ margin: '0 0 4px', fontSize: '1.15rem' }}>{detail.title}</h3>
                  <div style={{ color: 'var(--muted)', fontSize: '0.88rem' }}>
                    {detail.company} · {detail.location} · <strong>{detail.tz_local_time}</strong> ({detail.tz_badge})
                  </div>
                </div>
                <select
                  className="input"
                  style={{ width: 140 }}
                  value={detail.status}
                  onChange={(e) => handleMark(detail.id, e.target.value)}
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

              <div className="chip-grid" style={{ marginBottom: 12, alignItems: 'center' }}>
                <span className="pill high">Match {detail.score}%</span>
                <span className={`pill ${detail.workweek_type === 'weekend_ok' ? 'mid' : ''}`}>
                  {detail.workweek_type === 'weekend_ok' ? '6-Day / Sat Open' : 'Strict 5-Day'}
                </span>
                {detail.exp_label && <span className="pill">{detail.exp_label}</span>}
                {(detail.matched || []).map((sk) => <span key={sk} className="pill mid">{sk}</span>)}
                {!isManual && (
                  <select
                    className="input"
                    style={{ width: 190, marginLeft: 'auto', padding: '5px 8px', fontSize: '0.8rem' }}
                    title="Override company workweek for Autopilot"
                    value={detail.workweek_override || 'auto'}
                    onChange={(e) => handleWorkweekChange(e.target.value)}
                  >
                    <option value="auto">Workweek: Auto ({detail.workweek_type === 'weekend_ok' ? '6-Day/Sat' : '5-Day'})</option>
                    <option value="weekend_ok">Works Saturdays / Weekends</option>
                    <option value="five_day">Strict 5-Day (Pause Wknd)</option>
                  </select>
                )}
              </div>

              {/* Manual Apply Launchpad (Front & Center in Manual Apply Menu) */}
              {isManual && (
                <div className="manual-launchpad">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                    <div>
                      <strong style={{ fontSize: '0.94rem' }}>Manual Apply Launchpad</strong>
                      <div style={{ fontSize: '0.78rem', color: 'var(--muted)' }}>
                        {detail.blocker_reason || 'Open the application page in your browser, fill details, then mark Applied & Next.'}
                      </div>
                    </div>
                    <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                      {detailHost && <span className="pill mid">{detailHost}</span>}
                      {detail.moved_from_failure && <span className="pill bounce">Email Issue → Manual</span>}
                      {openedIds.has(detail.id) && <span className="pill high">Opened ✓</span>}
                    </div>
                  </div>

                  {(detail.moved_from_failure || detail.reply_kind === 'bounce') && (detail.reply_snippet || detail.reply_subject || detail.reply_from) && (
                    <div className="banner err" style={{ marginBottom: 10, fontSize: '0.78rem', display: 'grid', gap: 3 }}>
                      <div><strong>Previous Email Failed / Redirected:</strong> {detail.reply_from || 'Mail Delivery Notice'} {detail.reply_subject ? `· ${detail.reply_subject}` : ''}</div>
                      {detail.reply_snippet && <div style={{ opacity: 0.9 }}>{detail.reply_snippet}</div>}
                    </div>
                  )}

                  {detailTargetUrl ? (
                    <div style={{ fontSize: '0.76rem', color: 'var(--muted)', marginBottom: 10, wordBreak: 'break-all' }}>
                      Target URL: <a href={detailTargetUrl} target="_blank" rel="noreferrer" onClick={() => markOpened(detail.id)} style={{ color: 'var(--accent-2)' }}>{detailTargetUrl}</a>
                    </div>
                  ) : (
                    <div style={{ fontSize: '0.78rem', color: 'var(--amber)', marginBottom: 10 }}>
                      No external URL recorded for this job.
                    </div>
                  )}

                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
                    {detailTargetUrl && (
                      <a
                        className="btn primary"
                        style={{ textDecoration: 'none' }}
                        href={detailTargetUrl}
                        target="_blank"
                        rel="noreferrer"
                        onClick={() => markOpened(detail.id)}
                      >
                        <ExternalLink size={14} />{' '}
                        {extReady
                          ? 'Open & Auto-Fill in This Chrome ↗'
                          : (detail.apply_url && detail.apply_url !== detail.url ? 'Open Direct ATS Form ↗' : 'Open Application Page ↗')}
                      </a>
                    )}
                    {detailTargetUrl && (
                      <button
                        type="button"
                        className="btn amber"
                        disabled={!!busy}
                        onClick={handleAutoFill}
                        title="Connects to Chrome CDP (port 9222) if running, or opens persistent PingHR Chrome profile"
                      >
                        <Wand2 size={14} /> {busy === 'autofill' ? 'Filling Form...' : 'Server Auto-Fill (Playwright)'}
                      </button>
                    )}
                    <button type="button" className="btn green" disabled={!!busy} onClick={() => handleGuidedStep('applied')}>
                      Mark Applied &amp; Next →
                    </button>
                    <button type="button" className="btn" disabled={!!busy} onClick={() => handleGuidedStep('skip')}>
                      Skip &amp; Next →
                    </button>
                  </div>

                  <CopyKitBar applyKit={applyKit} fallbackLetter={letter} onCopy={copyField} />
                </div>
              )}

              {/* Auto Mode Blocker / Fallback Strip */}
              {!isManual && detail.blocker_reason && (
                <div className={`banner ${detail.action_bucket === 'unreachable' ? 'warn' : ''}`} style={{ marginBottom: 12, fontSize: '0.82rem' }}>
                  <span><strong>Status:</strong> {detail.blocker_reason}</span>
                  {detail.status === 'new' && detailTargetUrl && (
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <button type="button" className="btn sm amber" disabled={!!busy} onClick={handleAutoFill}>
                        <Wand2 size={12} /> 1. Chrome Auto-Fill
                      </button>
                      <button type="button" className="btn sm green" disabled={!!busy} onClick={() => handleGuidedStep('applied')}>
                        2. Mark Applied &amp; Next
                      </button>
                      <button type="button" className="btn sm" disabled={!!busy} onClick={() => handleGuidedStep('skip')}>
                        Skip &amp; Next
                      </button>
                    </div>
                  )}
                </div>
              )}

              {detail.next_action && (
                <div className={`banner ${detail.moved_from_failure || detail.reply_kind === 'bounce' ? 'warn' : 'ok'}`} style={{ marginBottom: 12, fontSize: '0.82rem' }}>
                  <span><strong>Next Action:</strong> {detail.next_action}</span>
                </div>
              )}

              {detail.fit_reason && (
                <div className="banner" style={{ marginBottom: 12, fontSize: '0.82rem' }}>
                  <span><strong>Fit Summary:</strong> {detail.fit_reason}</span>
                </div>
              )}

              {/* Primary Email + External Link Controls (Auto Mode) */}
              {!isManual && (
                <>
                  <div className="grid-2" style={{ marginBottom: 12 }}>
                    <div>
                      <label className="field-label">Recipient HR Email</label>
                      <div style={{ display: 'flex', gap: 6 }}>
                        <input
                          className="input"
                          placeholder="hr@company.com"
                          value={emailOverride}
                          onChange={(e) => setEmailOverride(e.target.value)}
                        />
                        <button type="button" className="btn sm" disabled={!!busy} onClick={handleFindEmail} title="Scan company site for HR email">
                          Find
                        </button>
                        <button type="button" className="btn sm" disabled={!!busy} onClick={handleVerifyMx} title="Verify DNS MX deliverability">
                          <ShieldCheck size={14} /> MX
                        </button>
                      </div>
                    </div>
                    <div>
                      <label className="field-label">External Application Page</label>
                      <div style={{ display: 'flex', gap: 6 }}>
                        {detailTargetUrl ? (
                          <>
                            <a className="btn" style={{ flex: 1, textDecoration: 'none' }} href={detailTargetUrl} target="_blank" rel="noreferrer" onClick={() => markOpened(detail.id)}>
                              <ExternalLink size={14} /> {detail.apply_url && detail.apply_url !== detail.url ? 'Open ATS Form' : 'Open Job Posting'}
                            </a>
                            <button
                              type="button"
                              className="btn amber"
                              disabled={!!busy}
                              onClick={handleAutoFill}
                              title="Open in local Chrome & auto-fill form fields (Playwright)"
                            >
                              <Wand2 size={14} /> {busy === 'autofill' ? 'Filling...' : 'Auto-Fill'}
                            </button>
                          </>
                        ) : <span className="pill">No external URL</span>}
                      </div>
                    </div>
                  </div>
                  {detailTargetUrl && applyKit && (
                    <div style={{ marginBottom: 12 }}>
                      <CopyKitBar applyKit={applyKit} fallbackLetter={letter} onCopy={copyField} />
                    </div>
                  )}
                </>
              )}

              <div className="field">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 5 }}>
                  <label className="field-label" style={{ marginBottom: 0 }}>Email Subject / Application Headline</label>
                  {isManual && subject && (
                    <button type="button" className="btn sm" onClick={() => copyField('Subject', subject)}>
                      <Copy size={11} /> Copy Subject
                    </button>
                  )}
                </div>
                <input className="input" value={subject} onChange={(e) => setSubject(e.target.value)} />
              </div>

              <div className="field">
                <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 6, marginBottom: 5 }}>
                  <label className="field-label" style={{ marginBottom: 0 }}>Tailored Cover Letter / Pitch</label>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    <button
                      type="button"
                      className="btn sm primary"
                      onClick={() => downloadBlobFile(`/api/jobs/${detail.id}/tailored-resume.pdf`, 'Tailored_Resume.pdf', 'Downloaded Tailored Resume PDF')}
                      title="Download per-job tailored Resume PDF (prioritizes JD-matching real skills & projects)"
                    >
                      <Download size={11} /> Tailored Resume PDF
                    </button>
                    <button
                      type="button"
                      className="btn sm"
                      onClick={() => downloadBlobFile(`/api/jobs/${detail.id}/cover-letter.pdf`, 'Cover_Letter.pdf', 'Downloaded Cover Letter PDF')}
                      title="Download tailored Cover Letter as PDF (auto-attached when applying)"
                    >
                      <Download size={11} /> Cover Letter PDF
                    </button>
                    <button type="button" className="btn sm" onClick={() => copyField('Cover Letter', letter)}>
                      <Copy size={11} /> Copy Letter
                    </button>
                  </div>
                </div>
                {detail.tailor_note && (
                  <div style={{ fontSize: '0.76rem', color: 'var(--green)', marginBottom: 6 }}>
                    ✓ {detail.tailor_note}
                  </div>
                )}
                <textarea className="input" rows={isManual ? 8 : 11} value={letter} onChange={(e) => setLetter(e.target.value)} />
              </div>

              {detail.recruiter_dm && (
                <div
                  style={{
                    marginBottom: 14,
                    padding: '10px 12px',
                    borderRadius: 10,
                    background: 'var(--input-bg)',
                    border: '1px solid var(--border)',
                    display: 'grid',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontSize: '0.8rem', fontWeight: 700, color: 'var(--accent-2)' }}>
                      Referral &amp; Hiring Manager Booster
                    </span>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                      <button type="button" className="btn sm" onClick={() => copyField('Hiring Manager DM', detail.recruiter_dm)}>
                        <Copy size={11} /> Copy Warm HR DM
                      </button>
                      {detail.linkedin_search_url && (
                        <a
                          className="btn sm"
                          href={detail.linkedin_search_url}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          <ExternalLink size={11} /> Find Hiring Manager
                        </a>
                      )}
                    </div>
                  </div>
                  <div style={{ fontSize: '0.8rem', color: 'var(--muted)', lineHeight: 1.45 }}>
                    {detail.recruiter_dm}
                  </div>
                </div>
              )}

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 14 }}>
                {!isManual && (
                  <button type="button" className="btn green" disabled={!!busy || !emailOverride.trim()} onClick={() => handleSend([detail.id], false)}>
                    <Send size={14} /> {busy === 'send' ? 'Sending...' : 'Send Email + Resume'}
                  </button>
                )}
                <button type="button" className="btn primary" disabled={!!busy} onClick={handleSaveDraft}>Save Draft</button>
                <button type="button" className="btn" disabled={!!busy} onClick={() => handleRedraft([detail.id])}>
                  <Wand2 size={14} /> Redraft
                </button>
              </div>

              {isManual && (
                <details style={{ marginBottom: 14 }}>
                  <summary style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: '0.84rem', fontWeight: 600 }}>
                    Optional: Found an HR email on the site? Add, verify, or send direct email
                  </summary>
                  <div style={{ marginTop: 10, padding: 12, background: 'var(--input-bg)', border: '1px solid var(--border)', borderRadius: 9 }}>
                    <label className="field-label">Recipient HR Email</label>
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <input
                        className="input"
                        style={{ flex: '1 1 200px' }}
                        placeholder="hr@company.com"
                        value={emailOverride}
                        onChange={(e) => setEmailOverride(e.target.value)}
                      />
                      <button type="button" className="btn sm" disabled={!!busy} onClick={handleFindEmail}>Find Email</button>
                      <button type="button" className="btn sm" disabled={!!busy} onClick={handleVerifyMx}><ShieldCheck size={14} /> MX</button>
                      <button type="button" className="btn sm green" disabled={!!busy || !emailOverride.trim()} onClick={() => handleSend([detail.id], false)}>
                        <Send size={13} /> Send Email
                      </button>
                    </div>
                  </div>
                </details>
              )}

              <div className="field">
                <label className="field-label">Personal Notes</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input className="input" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Interview notes, follow-up dates..." />
                  <button type="button" className="btn" onClick={handleSaveNote}>Save Note</button>
                </div>
              </div>

              <details open={isManual} style={{ marginTop: 10 }}>
                <summary style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: '0.85rem', fontWeight: 600 }}>
                  Full Job Description
                </summary>
                <pre style={{ whiteSpace: 'pre-wrap', fontSize: '0.82rem', color: 'var(--muted)', background: 'var(--input-bg)', padding: 12, borderRadius: 8, marginTop: 8 }}>
                  {detail.description}
                </pre>
              </details>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
