import React, { useId } from 'react'

export function PingHRMark({ size = 34 }) {
  const uid = useId().replace(/:/g, '')
  const bgId = `pinghr-bg-${uid}`
  const planeId = `pinghr-plane-${uid}`

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      style={{ flexShrink: 0, display: 'block' }}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={bgId} x1="6" y1="6" x2="58" y2="58" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#4f46e5" />
          <stop offset="55%" stopColor="#6366f1" />
          <stop offset="100%" stopColor="#06b6d4" />
        </linearGradient>
        <linearGradient id={planeId} x1="18" y1="44" x2="48" y2="18" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#e0f2fe" />
          <stop offset="100%" stopColor="#ffffff" />
        </linearGradient>
      </defs>
      <rect x="4" y="4" width="56" height="56" rx="16" fill={`url(#${bgId})`} />
      <path d="M45 14C49.5 16.5 52 21 52 26" stroke="#a5f3fc" strokeWidth="2.5" strokeLinecap="round" opacity="0.85" />
      <path d="M42 19C44.8 20.5 46.5 23.2 46.5 26" stroke="#ffffff" strokeWidth="2.2" strokeLinecap="round" opacity="0.95" />
      <path d="M15 32.5L47 18L36 48L29.5 36.5L15 32.5Z" fill={`url(#${planeId})`} />
      <path d="M29.5 36.5L47 18L33.5 39L29.5 36.5Z" fill="#a5b4fc" opacity="0.85" />
      <circle cx="48" cy="17" r="3.5" fill="#10b981" stroke="#ffffff" strokeWidth="1.5" />
    </svg>
  )
}

export default function PingHRLogo({
  size = 34,
  subtitle = '',
  wordmarkSize = '1.25rem',
  tag = '',
}) {
  return (
    <div style={{ display: 'inline-flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
      <PingHRMark size={size} />
      <div style={{ minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 7, lineHeight: 1.1 }}>
          <span style={{ fontSize: wordmarkSize, fontWeight: 800, letterSpacing: '-0.03em', color: 'var(--text)' }}>
            Ping<span style={{ background: 'linear-gradient(135deg, #818cf8, #06b6d4)', WebkitBackgroundClip: 'text', WebkitTextFillColor: 'transparent' }}>HR</span>
          </span>
          {tag && (
            <span className="pill mid" style={{ padding: '1px 7px', fontSize: '0.66rem', fontWeight: 700 }}>
              {tag}
            </span>
          )}
        </div>
        {subtitle && (
          <div style={{ fontSize: '0.75rem', color: 'var(--muted)', marginTop: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {subtitle}
          </div>
        )}
      </div>
    </div>
  )
}
