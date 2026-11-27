#!/usr/bin/env python3
"""Local multi-tab Command Center web UI for jobbot."""
import csv
import io
import json
import os
import urllib.parse
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jobbot
import outreach_guard

VALID_STATUSES = ("new", "applied", "interview", "offer", "rejected", "skip", "bounced")
ALL_SOURCES = ("infopark", "technopark", "cyberpark", "remotive", "remoteok", "arbeitnow", "jobicy", "adzuna", "partners")

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>jobbot Command Center</title>
<style>
  :root {
    --bg: #0b1120;
    --sidebar: #0f172a;
    --panel: #131c31;
    --panel-2: #1c2842;
    --border: #2a3958;
    --text: #f8fafc;
    --muted: #a6b7d4;
    --accent: #6366f1;
    --accent-2: #818cf8;
    --green: #10b981;
    --amber: #f59e0b;
    --red: #ef4444;
    --cyan: #06b6d4;
    --pre-text: #dbeafe;
  }
  body.light {
    --bg: #f1f5f9;
    --sidebar: #ffffff;
    --panel: #ffffff;
    --panel-2: #f8fafc;
    --border: #cbd5e1;
    --text: #0f172a;
    --muted: #475569;
    --accent: #4f46e5;
    --accent-2: #6366f1;
    --pre-text: #1e293b;
  }
  body.light .nav-btn.active { background: #eef2ff; color: #312e81; border-color: #c7d2fe; }
  body.light .pill.high { background: #dcfce7; color: #166534; border-color: #86efac; }
  body.light .pill.mid { background: #e0e7ff; color: #3730a3; border-color: #a5b4fc; }
  body.light .pill.warn { background: #fef3c7; color: #92400e; border-color: #fcd34d; }
  body.light .pill.bounce { background: #fee2e2; color: #991b1b; border-color: #fca5a5; }
  body.light .setup-card strong { color: #92400e; }
  body.light .inline-alert.warn { color: #92400e; }
  body.light .inline-alert.err { color: #991b1b; }
  body.light .inline-alert.ok { color: #166534; }
  body.light .skill-tag { background: #eef2ff; color: #3730a3; border-color: #c7d2fe; }
  body.light .reg-pill.active { background: #4f46e5; color: #fff; }
  body.light .ap-term { background: #0f172a; color: #e2e8f0; }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: Inter, "Segoe UI", system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  .shell { display: flex; min-height: 100vh; }
  aside {
    width: 242px;
    flex-shrink: 0;
    background: var(--sidebar);
    border-right: 1px solid var(--border);
    padding: 20px 14px;
    display: flex;
    flex-direction: column;
    gap: 18px;
    position: sticky;
    top: 0;
    height: 100vh;
  }
  .logo h1 { margin: 0; font-size: 1.25rem; letter-spacing: -0.02em; }
  .logo p { margin: 4px 0 0; font-size: 0.78rem; color: var(--muted); }
  nav { display: flex; flex-direction: column; gap: 5px; }
  .nav-btn {
    width: 100%;
    text-align: left;
    background: transparent;
    border: 1px solid transparent;
    color: var(--muted);
    padding: 10px 12px;
    border-radius: 9px;
    font-size: 0.9rem;
    font-weight: 600;
    cursor: pointer;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .nav-btn:hover { background: rgba(99,102,241,0.08); color: var(--text); }
  .nav-btn.active { background: rgba(99,102,241,0.18); border-color: rgba(129,140,248,0.4); color: #fff; }
  .nav-badge {
    font-size: 0.75rem;
    padding: 2px 7px;
    border-radius: 999px;
    background: var(--panel-2);
    color: var(--muted);
  }
  .nav-btn.active .nav-badge { background: var(--accent); color: #fff; }
  .side-status {
    margin-top: auto;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 11px 12px;
    font-size: 0.78rem;
    color: var(--muted);
    display: flex;
    flex-direction: column;
    gap: 5px;
  }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
  .dot.on { background: var(--green); }
  .dot.off { background: var(--amber); }

  main { flex: 1; min-width: 0; padding: 14px 20px 28px; max-width: 1520px; }
  .topbar {
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between;
    margin-bottom: 10px;
  }
  .topbar h2 { margin: 0; font-size: 1.25rem; }
  .topbar .sub { color: var(--muted); font-size: 0.83rem; margin-top: 2px; }
  .summary-strip {
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    font-size: 0.82rem; color: var(--muted); margin-top: 3px;
  }
  .summary-strip strong { color: var(--text); }
  .actions { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }

  .toolbar {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 8px 11px;
    margin-bottom: 10px;
    display: flex; flex-direction: column; gap: 8px;
  }
  .toolbar-row { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }
  .pop-wrap { position: relative; display: inline-block; }
  .popover {
    display: none;
    position: absolute;
    top: calc(100% + 6px);
    left: 0;
    z-index: 60;
    width: min(460px, 90vw);
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 12px;
    box-shadow: 0 16px 38px rgba(0, 0, 0, 0.45);
  }
  .popover.open { display: block; }

  .split-layout {
    display: grid;
    grid-template-columns: minmax(340px, 43%) 1fr;
    gap: 12px;
    align-items: start;
  }
  .split-left {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    display: flex;
    flex-direction: column;
    max-height: calc(100vh - 205px);
    overflow: hidden;
  }
  .list-head {
    padding: 8px 12px;
    border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    font-size: 0.8rem; color: var(--muted);
    background: var(--panel-2);
  }
  .job-list { overflow-y: auto; flex: 1; }
  .job-card {
    padding: 11px 12px;
    border-bottom: 1px solid var(--border);
    cursor: pointer;
    display: flex; gap: 9px; align-items: flex-start;
    transition: background 0.12s;
  }
  .job-card:hover { background: rgba(99,102,241,0.08); }
  .job-card.active {
    background: rgba(99,102,241,0.16);
    border-left: 3px solid var(--accent);
    padding-left: 9px;
  }
  .job-card:last-child { border-bottom: none; }
  .job-card-title { font-size: 0.91rem; font-weight: 700; display: flex; justify-content: space-between; gap: 8px; align-items: flex-start; }
  .job-card-sub { color: var(--muted); font-size: 0.79rem; margin-top: 2px; }
  .job-card-meta { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; margin-top: 6px; }

  .split-right {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px 18px;
    max-height: calc(100vh - 205px);
    overflow-y: auto;
  }
  .detail-section {
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 11px 13px;
    margin-bottom: 10px;
    background: var(--panel-2);
  }
  .detail-section summary {
    cursor: pointer;
    font-size: 0.8rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--muted);
  }
  @media (max-width: 980px) {
    .split-layout { grid-template-columns: 1fr; }
    .split-left, .split-right { max-height: none; }
  }

  button, .btn {
    border: 1px solid var(--border);
    background: var(--panel-2);
    color: var(--text);
    padding: 8px 13px;
    border-radius: 9px;
    font-size: 0.85rem;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    display: inline-flex; align-items: center; gap: 6px;
  }
  button:hover, .btn:hover { border-color: var(--accent-2); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.primary:hover { background: #5254e6; }
  button.good { background: rgba(16,185,129,0.16); border-color: rgba(16,185,129,0.5); color: #6ee7b7; }
  button.danger { background: rgba(239,68,68,0.14); border-color: rgba(239,68,68,0.45); color: #fca5a5; }
  button:disabled { opacity: 0.55; cursor: wait; }

  .kpis {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
    gap: 8px;
    margin-bottom: 12px;
  }
  .kpi {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 9px 12px;
  }
  .kpi .label { color: var(--muted); font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.05em; }
  .kpi .val { font-size: 1.32rem; font-weight: 700; margin-top: 2px; }
  .kpi .sub { color: var(--muted); font-size: 0.76rem; margin-top: 1px; }
  .kpi.green .val { color: var(--green); }
  .kpi.cyan .val { color: var(--cyan); }
  .kpi.amber .val { color: var(--amber); }

  .setup-card {
    background: linear-gradient(135deg, rgba(245,158,11,0.12), rgba(99,102,241,0.10));
    border: 1px solid rgba(245,158,11,0.45);
    border-radius: 12px;
    padding: 13px 16px;
    margin-bottom: 12px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }
  .setup-card strong { color: #fde68a; font-size: 0.94rem; }
  .setup-card .hint { font-size: 0.81rem; color: var(--muted); margin-top: 2px; }
  .setup-card a { color: #a5b4fc; text-decoration: underline; }
  .pass-wrap { display: inline-flex; align-items: center; gap: 4px; }
  .eye-btn { padding: 6px 9px; font-size: 0.82rem; background: var(--bg); }
  .mini-btn { padding: 4px 9px; font-size: 0.76rem; border-radius: 7px; }
  .skill-tags { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 5px; }
  .skill-tag { background: rgba(99,102,241,0.12); color: #c7d2fe; border: 1px solid rgba(129,140,248,0.28); padding: 1px 7px; border-radius: 999px; font-size: 0.72rem; }
  .radar-strip {
    display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px;
  }
  .tz-pill {
    flex: 1 1 130px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 6px 10px;
    font-size: 0.76rem;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
  }
  .tz-pill.morning { border-color: rgba(16,185,129,0.5); background: rgba(16,185,129,0.08); }
  .tz-pill.business { border-color: rgba(245,158,11,0.4); }
  .ap-term {
    background: #050812;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 0.8rem;
    line-height: 1.5;
    max-height: 310px;
    overflow-y: auto;
  }
  .ap-badge {
    display: inline-flex; align-items: center; gap: 7px; padding: 5px 12px; border-radius: 999px; font-size: 0.8rem; font-weight: 700;
  }
  .ap-badge.on { background: rgba(16,185,129,0.16); border: 1px solid #10b981; color: #6ee7b7; }
  .ap-badge.off { background: rgba(147,163,204,0.1); border: 1px solid var(--border); color: var(--muted); }

  .banner {
    display: none;
    position: fixed;
    top: 16px;
    right: 20px;
    z-index: 120;
    max-width: min(560px, calc(100vw - 32px));
    padding: 12px 14px;
    border-radius: 11px;
    font-size: 0.88rem;
    border: 1px solid var(--border);
    background: var(--panel-2);
    box-shadow: 0 14px 36px rgba(0, 0, 0, 0.58);
  }
  .banner.show { display: flex; align-items: flex-start; gap: 10px; justify-content: space-between; }
  .banner.ok { border-color: rgba(16,185,129,0.6); background: #0f2924; color: #d1fae5; }
  .banner.err { border-color: rgba(239,68,68,0.65); background: #2c141d; color: #fecaca; }
  .inline-alert {
    padding: 10px 12px;
    border-radius: 9px;
    margin-bottom: 12px;
    font-size: 0.84rem;
    border: 1px solid var(--border);
    background: var(--panel-2);
  }
  .inline-alert.warn { border-color: rgba(245,158,11,0.55); background: rgba(245,158,11,0.12); color: #fde68a; }
  .inline-alert.err { border-color: rgba(239,68,68,0.55); background: rgba(239,68,68,0.14); color: #fecaca; }
  .inline-alert.ok { border-color: rgba(16,185,129,0.55); background: rgba(16,185,129,0.12); color: #d1fae5; }

  .target-box {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 13px 15px;
    margin-bottom: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .target-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .target-label { font-size: 0.76rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); font-weight: 700; min-width: 78px; }
  .reg-pills { display: flex; flex-wrap: wrap; gap: 6px; flex: 1; }
  .reg-pill {
    background: var(--bg);
    border: 1px solid var(--border);
    color: var(--muted);
    padding: 5px 10px;
    border-radius: 999px;
    font-size: 0.79rem;
    font-weight: 600;
  }
  .reg-pill:hover { border-color: var(--accent-2); color: var(--text); }
  .reg-pill.active { background: rgba(99,102,241,0.22); border-color: var(--accent-2); color: #fff; }
  .target-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; padding-top: 4px; border-top: 1px solid rgba(39,53,95,0.55); }

  .filters {
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 12px;
  }
  .tabs { display: flex; flex-wrap: wrap; gap: 6px; margin-right: auto; }
  .tab {
    background: var(--panel);
    border: 1px solid var(--border);
    color: var(--muted);
    padding: 6px 11px;
    border-radius: 999px;
    font-size: 0.8rem;
    font-weight: 600;
  }
  .tab.active { background: var(--accent); border-color: var(--accent); color: #fff; }
  input[type="search"], input[type="text"], input[type="password"], input[type="number"], select, textarea {
    background: var(--panel);
    border: 1px solid var(--border);
    color: var(--text);
    padding: 7px 10px;
    border-radius: 8px;
    font-family: inherit;
    font-size: 0.84rem;
  }
  input:focus, select:focus, textarea:focus { outline: none; border-color: var(--accent-2); }

  .bulk-bar {
    display: none;
    align-items: center; flex-wrap: wrap; gap: 8px;
    background: rgba(99,102,241,0.14);
    border: 1px solid rgba(129,140,248,0.45);
    border-radius: 10px;
    padding: 9px 12px;
    margin-bottom: 12px;
    font-size: 0.85rem;
  }
  .bulk-bar.show { display: flex; }

  .table-wrap {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow-x: auto;
  }
  table { width: 100%; border-collapse: collapse; }
  th, td { padding: 11px 12px; text-align: left; border-bottom: 1px solid rgba(39,53,95,0.6); vertical-align: top; }
  th { font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); background: rgba(24,36,68,0.65); }
  tbody tr { cursor: pointer; transition: background 0.12s; }
  tbody tr:hover { background: rgba(99,102,241,0.08); }
  tbody tr:last-child td { border-bottom: none; }

  .title-cell strong { display: block; font-size: 0.92rem; }
  .title-cell .subline { color: var(--muted); font-size: 0.8rem; margin-top: 2px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }

  .pill {
    display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.73rem; font-weight: 600;
  }
  .pill.high { background: rgba(16,185,129,0.16); color: #6ee7b7; border: 1px solid rgba(16,185,129,0.4); }
  .pill.mid { background: rgba(99,102,241,0.18); color: #c7d2fe; border: 1px solid rgba(129,140,248,0.4); }
  .pill.low { background: rgba(147,163,204,0.1); color: var(--muted); border: 1px solid rgba(147,163,204,0.22); }
  .pill.warn { background: rgba(245,158,11,0.14); color: #fcd34d; border: 1px solid rgba(245,158,11,0.4); }
  .pill.bounce { background: rgba(239,68,68,0.15); color: #fca5a5; border: 1px solid rgba(239,68,68,0.4); }

  /* Kanban */
  .kanban {
    display: grid;
    grid-template-columns: repeat(5, minmax(220px, 1fr));
    gap: 12px;
    overflow-x: auto;
    padding-bottom: 8px;
  }
  .k-col {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 10px;
    min-height: 460px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .k-col.drag-over { border-color: var(--accent-2); background: rgba(99,102,241,0.08); }
  .k-head { display: flex; justify-content: space-between; align-items: center; padding: 4px 4px 8px; border-bottom: 1px solid var(--border); font-weight: 700; font-size: 0.86rem; }
  .k-card {
    background: var(--panel-2);
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 10px;
    cursor: pointer;
    font-size: 0.82rem;
  }
  .k-card:hover { border-color: var(--accent-2); }
  .k-card strong { display: block; font-size: 0.86rem; margin-bottom: 3px; }
  .k-card .meta { color: var(--muted); font-size: 0.76rem; }

  /* Profile & Settings grids */
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 14px; }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 15px 16px;
    margin-bottom: 14px;
  }
  .card h3 { margin: 0 0 10px; font-size: 0.86rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
  .field { margin-bottom: 11px; }
  .field label { display: block; font-size: 0.8rem; color: var(--muted); margin-bottom: 4px; font-weight: 600; }
  .field input, .field textarea, .field select { width: 100%; background: var(--bg); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip { background: var(--panel-2); border: 1px solid var(--border); padding: 4px 9px; border-radius: 999px; font-size: 0.78rem; }
  .chip.gh { border-color: rgba(6,182,212,0.5); color: #a5f3fc; }

  /* Drawer & Modals */
  .backdrop {
    display: none; position: fixed; inset: 0; background: rgba(4,7,17,0.74); z-index: 40;
    justify-content: flex-end;
  }
  .backdrop.open { display: flex; }
  .drawer {
    width: min(680px, 100vw);
    height: 100%;
    background: var(--sidebar);
    border-left: 1px solid var(--border);
    padding: 20px 22px;
    overflow-y: auto;
  }
  .drawer-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 14px; }
  .drawer h2 { margin: 0; font-size: 1.16rem; }
  .drawer .meta { color: var(--muted); font-size: 0.84rem; margin-top: 3px; }
  pre {
    white-space: pre-wrap;
    word-break: break-word;
    font-family: inherit;
    font-size: 0.84rem;
    margin: 0;
    color: var(--pre-text);
  }
  .empty { padding: 34px; text-align: center; color: var(--muted); }
  @media (max-width: 920px) {
    .shell { flex-direction: column; }
    aside { width: 100%; height: auto; position: static; }
    nav { flex-direction: row; flex-wrap: wrap; }
    .nav-btn { width: auto; }
    .hide-sm { display: none; }
  }
</style>
</head>
<body>
<div class="shell">
  <aside>
    <div class="logo">
      <h1>jobbot Center</h1>
      <p id="side-sub">Loading...</p>
    </div>
    <nav id="nav">
      <button class="nav-btn active" data-view="queue" onclick="switchView('queue')">Job Queue & Apply <span class="nav-badge" id="nb-queue">0</span></button>
      <button class="nav-btn" data-view="pipeline" onclick="switchView('pipeline')">Pipeline (Kanban) <span class="nav-badge" id="nb-pipe">0</span></button>
      <button class="nav-btn" data-view="replies" onclick="switchView('replies')">Replies Inbox <span class="nav-badge" id="nb-rep">0</span></button>
      <button class="nav-btn" data-view="autopilot" onclick="switchView('autopilot')">Autopilot &amp; Safety <span class="nav-badge" id="nb-ap">OFF</span></button>
      <button class="nav-btn" data-view="profile" onclick="switchView('profile')">GitHub & Resume <span class="nav-badge" id="nb-gh">0</span></button>
      <button class="nav-btn" data-view="settings" onclick="switchView('settings')">Settings & Keys</button>
    </nav>
    <div class="side-status" id="side-status"></div>
    <button id="btn-theme" onclick="toggleTheme()" style="width:100%;justify-content:center;">☀ Light Mode</button>
  </aside>

  <main>
    <div class="topbar">
      <div>
        <h2 id="view-title">Job Queue & Apply</h2>
        <div class="summary-strip" id="subtitle">Loading workspace...</div>
      </div>
      <div class="actions">
        <button id="btn-fetch-target" onclick="fetchJobsAI(true)">Find Jobs</button>
        <button class="primary" id="btn-apply-target" onclick="openBatchModal('filtered')">Review &amp; Apply (0)</button>
        <button id="btn-replies" onclick="checkReplies()">Check Replies</button>
        <a class="btn" href="/api/export.csv">Export CSV</a>
      </div>
    </div>

    <div id="gmail-setup"></div>
    <div class="banner" id="banner"></div>

    <!-- VIEW: QUEUE -->
    <section id="view-queue">
      <div class="toolbar">
        <div class="toolbar-row">
          <div class="tabs" id="tabs"></div>
          <div class="pop-wrap">
            <button id="reg-pop-btn" type="button" onclick="toggleRegPopover(event)">Regions: All ▾</button>
            <div class="popover" id="reg-popover" onclick="event.stopPropagation()">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
                <strong style="font-size:0.84rem;">Select Target Regions</strong>
                <div style="display:flex;gap:6px;">
                  <button class="mini-btn" type="button" onclick="pickKeralaRegions()">Kerala Only</button>
                  <button class="mini-btn" type="button" onclick="clearRegions()">All Regions</button>
                  <button class="mini-btn primary" type="button" onclick="closeRegPopover()">Done</button>
                </div>
              </div>
              <div class="reg-pills" id="region-pills"></div>
            </div>
          </div>
          <select id="f-role" onchange="onRoleSelect()">
            <option value="">All IT Roles</option>
            <option value="python">Python / Django / FastAPI</option>
            <option value="odoo">Odoo / ERP</option>
            <option value="fullstack">Full Stack (Node / React / Web)</option>
            <option value="backend">Backend Developer</option>
            <option value="frontend">Frontend / React / Angular</option>
            <option value="ai">AI / ML / Computer Vision</option>
            <option value="mobile">Flutter / Mobile</option>
            <option value="fresher">Fresher / Trainee / Intern</option>
          </select>
          <input id="f-role-custom" type="text" placeholder="Role keyword..." oninput="renderQueue()" style="width:145px;" />
        </div>
        <div class="toolbar-row">
          <input id="search" type="search" placeholder="Search title, company, skill..." oninput="renderQueue()" style="flex:1;min-width:180px;" />
          <select id="f-source" onchange="renderQueue()">
            <option value="">All Sources</option>
            <option value="infopark">Infopark Kochi</option>
            <option value="technopark">Technopark Trivandrum</option>
            <option value="cyberpark">UL CyberPark Kozhikode</option>
            <option value="arbeitnow">Remote (Arbeitnow)</option>
            <option value="remotive">Remotive</option>
            <option value="remoteok">RemoteOK</option>
            <option value="jobicy">Jobicy</option>
            <option value="adzuna">Adzuna India</option>
            <option value="partners">Odoo / IT Partners</option>
          </select>
          <select id="f-exp" onchange="renderQueue()">
            <option value="">All Exp</option>
            <option value="early">Fresher / 0–2 yrs</option>
            <option value="mid">2–3 yrs</option>
            <option value="senior">4+ yrs</option>
            <option value="unspec">Unspecified</option>
          </select>
          <select id="f-method" onchange="renderQueue()">
            <option value="">Email &amp; Web</option>
            <option value="email">Direct Email</option>
            <option value="web">Web Form</option>
          </select>
          <select id="f-sort" onchange="renderQueue()">
            <option value="score">Score ↓</option>
            <option value="applied">Applied Date ↓</option>
            <option value="company">Company A–Z</option>
          </select>
          <button class="mini-btn" onclick="selectTopEmail(10)" title="Check top 10 matching jobs with HR email">Pick Top 10</button>
          <button class="mini-btn" id="btn-reset-filters" style="display:none" onclick="resetAllFilters()">Reset</button>
        </div>
      </div>

      <div class="bulk-bar" id="bulk-bar">
        <strong id="bulk-count">0 selected</strong>
        <button class="primary" onclick="openBatchModal()">Review &amp; Send Selected</button>
        <button onclick="bulkRedraft()">Re-draft</button>
        <button onclick="bulkMark('skip')">Skip</button>
        <button onclick="bulkMark('new')">Move to Queued</button>
        <button onclick="clearSelection()" style="margin-left:auto">Clear</button>
      </div>

      <div class="split-layout">
        <div class="split-left">
          <div class="list-head">
            <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
              <input type="checkbox" id="sel-all" onclick="toggleAll(this.checked)" /> Select All
            </label>
            <span id="target-summary">0 jobs</span>
          </div>
          <div class="job-list" id="tbody"></div>
        </div>
        <div class="split-right" id="detail-pane">
          <div class="empty">Select a job on the left to review and send your tailored email.</div>
        </div>
      </div>
    </section>

    <!-- VIEW: PIPELINE KANBAN -->
    <section id="view-pipeline" style="display:none">
      <div class="kanban" id="kanban"></div>
    </section>

    <!-- VIEW: REPLIES INBOX -->
    <section id="view-replies" style="display:none">
      <div id="replies-body"></div>
    </section>

    <!-- VIEW: AUTOPILOT & GUARDRAILS -->
    <section id="view-autopilot" style="display:none">
      <div id="autopilot-body">Loading autopilot &amp; safety controls...</div>
    </section>

    <!-- VIEW: GITHUB & RESUME PROFILE -->
    <section id="view-profile" style="display:none">
      <div id="profile-body">Loading profile...</div>
    </section>

    <!-- VIEW: SETTINGS & KEYS -->
    <section id="view-settings" style="display:none">
      <div id="settings-body">Loading settings...</div>
    </section>
  </main>
</div>

<div class="backdrop" id="batch-backdrop" style="justify-content:center;align-items:center;" onclick="if(event.target===this) closeBatchModal()">
  <div class="card" style="width:min(760px,96vw);max-height:88vh;overflow-y:auto;padding:20px;margin:0;">
    <div class="drawer-head">
      <div>
        <h2>Review &amp; Send Email Applications</h2>
        <div class="meta" id="batch-meta"></div>
      </div>
      <button onclick="closeBatchModal()">Close</button>
    </div>
    <div id="batch-smtp-box"></div>
    <div id="batch-msg"></div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:8px;font-size:0.8rem;color:var(--muted);">
      <span id="batch-pick-info">Checked jobs will receive your cover letter + resume.pdf</span>
      <div style="display:flex;gap:6px;">
        <button class="mini-btn" onclick="batchPickLimit(10)">Keep Top 10</button>
        <button class="mini-btn" onclick="batchPickAll(true)">Check All</button>
        <button class="mini-btn" onclick="batchPickAll(false)">Uncheck All</button>
      </div>
    </div>
    <div id="batch-list" style="max-height:330px;overflow-y:auto;margin-bottom:14px;border:1px solid var(--border);border-radius:9px;"></div>
    <div style="display:flex;flex-wrap:wrap;gap:16px;margin-bottom:14px;">
      <label style="display:flex;align-items:center;gap:8px;font-size:0.84rem;color:#6ee7b7;">
        <input type="checkbox" id="refresh-content" checked /> Generate fresh unique subject &amp; wording for each mail
      </label>
      <label style="display:flex;align-items:center;gap:8px;font-size:0.84rem;color:var(--muted);">
        <input type="checkbox" id="dedupe-domain" checked /> One email per company domain (anti-spam)
      </label>
      <label style="display:flex;align-items:center;gap:8px;font-size:0.84rem;color:var(--muted);">
        <input type="checkbox" id="ignore-limit" onchange="updateBatchSummary()" /> Bypass daily send limit
      </label>
    </div>
    <div style="display:flex;gap:10px;justify-content:flex-end;">
      <button onclick="closeBatchModal()">Cancel</button>
      <button class="primary" id="btn-confirm-batch" onclick="confirmBatchApply()">Send Selected Emails</button>
    </div>
  </div>
</div>

<div class="backdrop" id="backdrop" onclick="if(event.target===this) closeDrawer()">
  <div class="drawer" id="drawer"></div>
</div>

<script>
let STATE = {
  view: 'queue',
  jobs: [],
  stats: {},
  filter: 'new',
  selected: new Set(),
  regions: new Set(),
  activeId: null,
  profile: null,
  config: null,
};

function applyTheme(theme) {
  const isLight = theme === 'light';
  document.body.classList.toggle('light', isLight);
  localStorage.setItem('jobbot_theme', isLight ? 'light' : 'dark');
  const btn = document.getElementById('btn-theme');
  if (btn) btn.textContent = isLight ? '🌙 Dark Theme' : '☀ Light Theme';
}

function toggleTheme() {
  applyTheme(document.body.classList.contains('light') ? 'dark' : 'light');
}

applyTheme(localStorage.getItem('jobbot_theme') || 'dark');

function toggleRegPopover(ev) {
  if (ev) ev.stopPropagation();
  const pop = document.getElementById('reg-popover');
  if (pop) pop.classList.toggle('open');
}

function closeRegPopover() {
  const pop = document.getElementById('reg-popover');
  if (pop) pop.classList.remove('open');
}

function pickKeralaRegions() {
  STATE.regions = new Set(['kochi', 'trivandrum', 'kozhikode']);
  renderQueue();
}

document.addEventListener('click', () => closeRegPopover());

const REGION_DEFS = [
  { id: 'kochi', label: 'Kochi (Infopark)', keywords: ['kochi', 'infopark', 'ernakulam', 'kakkanad'], sources: ['infopark'] },
  { id: 'trivandrum', label: 'Trivandrum (Technopark)', keywords: ['trivandrum', 'thiruvananthapuram', 'technopark'], sources: ['technopark'] },
  { id: 'kozhikode', label: 'Kozhikode (CyberPark)', keywords: ['kozhikode', 'calicut', 'cyberpark'], sources: ['cyberpark'] },
  { id: 'bengaluru', label: 'Bengaluru', keywords: ['bengaluru', 'bangalore'], sources: [] },
  { id: 'chennai', label: 'Chennai', keywords: ['chennai'], sources: [] },
  { id: 'hyderabad', label: 'Hyderabad', keywords: ['hyderabad'], sources: [] },
  { id: 'pune_mumbai_ncr', label: 'Pune / Mumbai / Delhi', keywords: ['pune', 'mumbai', 'delhi', 'ncr', 'noida', 'gurgaon', 'gurugram'], sources: [] },
  { id: 'uae_gulf', label: 'UAE / Gulf', keywords: ['uae', 'dubai', 'emirates', 'abu dhabi', 'saudi', 'riyadh', 'qatar', 'oman'], sources: [] },
  { id: 'europe_uk', label: 'Europe / UK', keywords: ['switzerland', 'germany', 'united kingdom', 'uk', 'london', 'netherlands', 'belgium', 'france', 'europe'], sources: [] },
  { id: 'north_america', label: 'USA / Canada', keywords: ['united states', 'usa', 'canada'], sources: [] },
  { id: 'apac', label: 'Singapore / Australia', keywords: ['singapore', 'australia'], sources: [] },
  { id: 'remote', label: 'Remote / Worldwide', keywords: ['remote', 'worldwide', 'anywhere', 'homeoffice', 'global', 'work from home'], sources: ['remotive', 'remoteok', 'arbeitnow', 'jobicy'] },
];

const ROLE_PATTERNS = {
  python: /\b(python|django|fastapi|flask)\b/i,
  odoo: /\b(odoo|erp)\b/i,
  fullstack: /(full[- ]?stack|fullstack|mern|mean|\bweb developer\b)/i,
  backend: /\b(backend|back-end|api|server|spring|node\.?js|express|golang|java|\.net|php)\b/i,
  frontend: /\b(frontend|front-end|react|angular|vue|ui developer)\b/i,
  ai: /\b(ai|ml|llm|generative|machine learning|deep learning|data science|data engineer|computer vision|snowflake)\b/i,
  mobile: /\b(flutter|android|ios|react native|mobile)\b/i,
  fresher: /\b(fresher|intern|internship|trainee|junior|jr\.?|graduate|entry)\b/i,
};

function jobRegions(j) {
  const loc = (j.location || '').toLowerCase();
  const src = (j.source || '').toLowerCase();
  const hits = [];
  for (const r of REGION_DEFS) {
    if (r.id === 'remote') {
      const isPark = src === 'infopark' || src === 'technopark' || src === 'cyberpark';
      if (!isPark && (r.sources.includes(src) || r.keywords.some(k => loc.includes(k)))) hits.push(r.id);
    } else if (r.sources.includes(src) || r.keywords.some(k => loc.includes(k))) {
      hits.push(r.id);
    }
  }
  return hits;
}

function toggleRegion(id) {
  if (STATE.regions.has(id)) STATE.regions.delete(id);
  else STATE.regions.add(id);
  renderQueue();
}

function clearRegions() {
  STATE.regions.clear();
  renderQueue();
}

function onRoleSelect() {
  renderQueue();
}

function clearRole() {
  document.getElementById('f-role').value = '';
  document.getElementById('f-role-custom').value = '';
  renderQueue();
}

function targetRoleFromJob(title) {
  let clean = (title || '').replace(/\([^)]*\)/g, ' ').replace(/\b(senior|sr\.?|junior|jr\.?|lead|intern|trainee|exp)\b/ig, ' ');
  clean = clean.replace(/[–—|-]+/g, ' ').replace(/\s+/g, ' ').trim();
  if (!clean) clean = (title || '').trim();
  document.getElementById('f-role').value = '';
  document.getElementById('f-role-custom').value = clean;
  STATE.filter = 'new';
  closeDrawer();
  switchView('queue');
  renderTabs();
  renderQueue();
  showBanner(`Targeted role "${clean}". Toggle regions above and click Apply Matching Jobs.`, 'ok');
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function fmtDate(iso) {
  return iso ? iso.replace('T', ' ').slice(0, 16) : '—';
}

let _BANNER_TIMER = null;
function showBanner(msg, kind='ok', actionLabel='', actionFn=null) {
  const el = document.getElementById('banner');
  el.innerHTML = '';
  const txt = document.createElement('div');
  txt.textContent = msg;
  el.appendChild(txt);
  const right = document.createElement('div');
  right.style.cssText = 'display:flex;gap:6px;flex-shrink:0;align-items:center;';
  if (actionLabel && actionFn) {
    const ab = document.createElement('button');
    ab.textContent = actionLabel;
    ab.style.cssText = 'padding:4px 9px;font-size:0.78rem;';
    ab.onclick = () => { el.classList.remove('show'); actionFn(); };
    right.appendChild(ab);
  }
  const xb = document.createElement('button');
  xb.textContent = '×';
  xb.style.cssText = 'padding:2px 8px;font-size:0.85rem;';
  xb.onclick = () => el.classList.remove('show');
  right.appendChild(xb);
  el.appendChild(right);
  el.className = 'banner show ' + kind;
  if (_BANNER_TIMER) clearTimeout(_BANNER_TIMER);
  if (kind === 'ok' && !actionLabel) {
    _BANNER_TIMER = setTimeout(() => el.classList.remove('show'), 5000);
  }
}

function togglePass(id, btn) {
  const inp = document.getElementById(id);
  if (!inp) return;
  const show = inp.type === 'password';
  inp.type = show ? 'text' : 'password';
  if (btn) btn.textContent = show ? 'Hide' : 'Show';
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { closeDrawer(); closeBatchModal(); }
});

function renderSetupCard() {
  const box = document.getElementById('gmail-setup');
  if (!box) return;
  const s = STATE.stats || {};
  if (s.password_set) {
    box.innerHTML = '';
    return;
  }
  box.innerHTML = `
    <div class="setup-card">
      <div style="flex:1;min-width:260px;">
        <strong>Connect your Gmail (${esc(s.smtp_user || 'configure in Settings')}) to send job applications</strong>
        <div class="hint">
          Paste your 16-letter <strong>Google App Password</strong> (not your regular Gmail password; kept in memory only).
          <a href="https://myaccount.google.com/apppasswords" target="_blank">Create one in Google Account ↗</a>
        </div>
      </div>
      <div class="pass-wrap" style="flex-wrap:wrap;">
        <input id="connect-smtp" type="password" placeholder="xxxx xxxx xxxx xxxx" style="width:210px;background:var(--bg);" onkeydown="if(event.key==='Enter') connectGmailQuick()" />
        <button class="eye-btn" type="button" onclick="togglePass('connect-smtp', this)">Show</button>
        <button class="primary" id="btn-connect-gmail" onclick="connectGmailQuick()">Connect &amp; Test Gmail</button>
      </div>
    </div>`;
}

async function connectGmailQuick() {
  const inp = document.getElementById('connect-smtp');
  const btn = document.getElementById('btn-connect-gmail');
  const pwd = (inp?.value || '').replace(/\s+/g, '');
  if (!pwd) { showBanner('Paste your 16-letter Gmail App Password first.', 'err'); inp?.focus(); return; }
  btn.disabled = true; btn.textContent = 'Connecting...';
  try {
    await fetch('/api/session-keys', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ smtp_password: pwd }) });
    const r = await fetch('/api/test-smtp', { method: 'POST' });
    const res = await r.json();
    if (!res.ok) { showBanner(res.error || 'Gmail login failed.', 'err'); return; }
    showBanner(`Gmail connected (${res.user})! You can now send applications & check replies.`, 'ok');
    await loadJobs();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Connect & Test Gmail'; }
  }
}

function goToSettings() {
  closeDrawer();
  closeBatchModal();
  switchView('settings');
  setTimeout(() => document.getElementById('key-smtp')?.focus(), 80);
}

let _AP_TIMER = null;
function switchView(view) {
  STATE.view = view;
  const titles = {
    queue: 'Job Queue & Apply',
    pipeline: 'Application Pipeline (Kanban)',
    replies: 'Gmail Replies Inbox',
    autopilot: '24/7 Autopilot & Deliverability Guard',
    profile: 'GitHub & Resume Profile',
    settings: 'Settings & Session Keys',
  };
  document.getElementById('view-title').textContent = titles[view] || view;
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  ['queue', 'pipeline', 'replies', 'autopilot', 'profile', 'settings'].forEach(v => {
    document.getElementById('view-' + v).style.display = v === view ? '' : 'none';
  });
  if (_AP_TIMER) { clearInterval(_AP_TIMER); _AP_TIMER = null; }
  if (view === 'queue') {
    const dr = document.getElementById('drawer');
    if (dr) dr.innerHTML = '';
    const bd = document.getElementById('backdrop');
    if (bd) bd.classList.remove('open');
    renderQueue();
  }
  if (view === 'pipeline') renderKanban();
  if (view === 'replies') renderReplies();
  if (view === 'autopilot') {
    loadAutopilot();
    _AP_TIMER = setInterval(() => { if (STATE.view === 'autopilot') loadAutopilot(true); }, 4000);
  }
  if (view === 'profile') loadProfile();
  if (view === 'settings') loadSettings();
}

async function loadJobs() {
  const r = await fetch('/api/jobs');
  const data = await r.json();
  STATE.jobs = data.jobs;
  STATE.stats = data.stats;
  const s = data.stats;
  document.getElementById('side-sub').textContent = `@${s.github_user || '—'} · ${s.ai_mode}`;
  document.getElementById('subtitle').innerHTML =
    `<span><strong>${s.new}</strong> Queued</span> · ` +
    `<span><strong>${s.applied_total}</strong> Applied</span> · ` +
    `<span><strong>${s.replied}</strong> Replies</span> · ` +
    `<span><strong>${s.applied_today}/${s.max_per_day}</strong> Today</span> · ` +
    `<span>Gmail: <strong>${esc(s.smtp_user || 'not set')}</strong></span>`;
  document.getElementById('nb-queue').textContent = s.new;
  document.getElementById('nb-pipe').textContent = s.applied_total;
  document.getElementById('nb-rep').textContent = s.replied;
  document.getElementById('nb-ap').textContent = s.autopilot_running ? 'ON' : 'OFF';
  document.getElementById('nb-gh').textContent = s.github_projects;
  document.getElementById('side-status').innerHTML = `
    <div><span class="dot ${s.password_set?'on':'off'}"></span>Gmail: <strong>${s.password_set?'Connected ✓':'Needs App Password'}</strong></div>
    <div><span class="dot ${s.autopilot_running?'on':'off'}"></span>24/7 Autopilot: <strong>${s.autopilot_running?'Running':'Paused'}</strong></div>
    <div><span class="dot ${s.gemini_set||s.claude_set?'on':'off'}"></span>Letter AI: <strong>${s.gemini_set?'Gemini':(s.claude_set?'Claude':'Smart GitHub+JD')}</strong></div>
  `;
  renderSetupCard();
  renderKpis();
  renderRadar();
  renderTabs();
  renderQueue();
  if (STATE.view === 'pipeline') renderKanban();
  if (STATE.view === 'replies') renderReplies();
}

function renderKpis() {
  const el = document.getElementById('kpis');
  if (!el) return;
  const s = STATE.stats;
  const rate = s.applied_total ? Math.round((s.replied / s.applied_total) * 100) : 0;
  el.innerHTML = `
    <div class="kpi"><div class="label">Queued (New)</div><div class="val">${s.new}</div><div class="sub">${s.total} total saved</div></div>
    <div class="kpi"><div class="label">Applied</div><div class="val">${s.applied_total}</div><div class="sub">${s.applied_today}/${s.max_per_day} today</div></div>
    <div class="kpi green"><div class="label">Replies</div><div class="val">${s.replied}</div><div class="sub">${rate}% response rate</div></div>
    <div class="kpi cyan"><div class="label">Interviews</div><div class="val">${s.interview}</div><div class="sub">${s.offer} offers</div></div>
    <div class="kpi amber"><div class="label">Bounced / Guarded</div><div class="val">${s.bounced || 0}</div><div class="sub">excluded from quota</div></div>
  `;
}

function renderRadar() {
  const box = document.getElementById('radar-strip');
  const hubs = (STATE.stats && STATE.stats.radar) || [];
  if (!box || !hubs.length) return;
  box.innerHTML = hubs.map(h => {
    const cls = h.is_morning ? 'morning' : (h.is_business ? 'business' : '');
    const dot = h.is_morning ? '🟢' : (h.is_business ? '🟡' : '🌙');
    return `<div class="tz-pill ${cls}" title="${esc(h.label)} — ${esc(h.badge)}">
      <span><strong>${esc(h.title)}</strong><br><span style="color:var(--muted)">${esc(h.local_time)}</span></span>
      <span>${dot} ${esc(h.badge)}</span>
    </div>`;
  }).join('');
}

function renderTabs() {
  const jobs = STATE.jobs;
  const counts = {
    new: jobs.filter(j => j.status === 'new').length,
    applied: jobs.filter(j => ['applied','interview','offer','rejected'].includes(j.status)).length,
    replied: jobs.filter(j => !!j.replied_at).length,
    interview: jobs.filter(j => j.status === 'interview').length,
    bounced: jobs.filter(j => j.status === 'bounced').length,
    skip: jobs.filter(j => j.status === 'skip').length,
    all: jobs.length,
  };
  const defs = [
    ['new', 'Queued'],
    ['applied', 'Applied'],
    ['replied', 'Replied'],
    ['interview', 'Interview'],
    ['bounced', 'Bounced'],
    ['skip', 'Skipped'],
    ['all', 'All'],
  ];
  document.getElementById('tabs').innerHTML = defs.map(([k, lbl]) =>
    `<button class="tab ${STATE.filter===k?'active':''}" onclick="setFilter('${k}')">${lbl} (${counts[k]})</button>`
  ).join('');
}

function setFilter(k) {
  STATE.filter = k;
  renderTabs();
  renderQueue();
}

function expBucket(expLabel) {
  const l = (expLabel || '').toLowerCase();
  if (l.includes('fresher') || l.includes('intern') || l.includes('0-2') || l.includes('1+ yr')) return 'early';
  if (l.includes('early/mid') || l.includes('2+') || l.includes('3+')) return 'mid';
  if (l.includes('senior') || l.includes('lead') || l.includes('4+') || l.includes('5+') || l.includes('6+') || l.includes('8+')) return 'senior';
  return 'unspec';
}

function jobMatchesRole(j, preset, custom) {
  const title = j.title || '';
  if (preset && ROLE_PATTERNS[preset] && !ROLE_PATTERNS[preset].test(title)) return false;
  if (custom) {
    const tLow = title.toLowerCase();
    const qLow = custom.toLowerCase();
    if (!tLow.includes(qLow)) {
      const words = qLow.split(/\s+/).filter(w => w.length >= 2);
      if (!words.length || !words.every(w => tLow.includes(w))) return false;
    }
  }
  return true;
}

function hasActiveFilters() {
  return Boolean(
    STATE.regions.size ||
    document.getElementById('f-role')?.value ||
    document.getElementById('f-role-custom')?.value.trim() ||
    document.getElementById('f-source')?.value ||
    document.getElementById('f-exp')?.value ||
    document.getElementById('f-method')?.value ||
    document.getElementById('search')?.value.trim()
  );
}

function filteredJobs() {
  const q = document.getElementById('search').value.trim().toLowerCase();
  const src = document.getElementById('f-source').value;
  const exp = document.getElementById('f-exp').value;
  const method = document.getElementById('f-method').value;
  const sort = document.getElementById('f-sort').value;
  const rolePreset = document.getElementById('f-role').value;
  const roleCustom = document.getElementById('f-role-custom').value.trim();

  const list = STATE.jobs.filter(j => {
    if (STATE.filter === 'new' && j.status !== 'new') return false;
    if (STATE.filter === 'applied' && !['applied','interview','offer','rejected'].includes(j.status)) return false;
    if (STATE.filter === 'replied' && !j.replied_at) return false;
    if (STATE.filter === 'interview' && j.status !== 'interview') return false;
    if (STATE.filter === 'bounced' && j.status !== 'bounced') return false;
    if (STATE.filter === 'skip' && j.status !== 'skip') return false;
    if (STATE.regions.size) {
      const jr = jobRegions(j);
      if (!jr.some(r => STATE.regions.has(r))) return false;
    }
    if (!jobMatchesRole(j, rolePreset, roleCustom)) return false;
    if (src && j.source !== src) return false;
    if (exp && expBucket(j.exp_label) !== exp) return false;
    if (method === 'email' && !j.email) return false;
    if (method === 'web' && j.email) return false;
    if (!q) return true;
    return [j.title, j.company, j.email, j.matched, j.fit_reason, j.location, j.reply_subject].some(v => (v || '').toLowerCase().includes(q));
  });

  list.sort((a, b) => {
    if (sort === 'applied') return (b.applied_at || '').localeCompare(a.applied_at || '') || (b.score - a.score);
    if (sort === 'company') return (a.company || '').localeCompare(b.company || '');
    return (b.score - a.score) || (b.id - a.id);
  });
  return list;
}

function renderRegionPills() {
  const el = document.getElementById('region-pills');
  if (!el) return;
  const rolePreset = document.getElementById('f-role')?.value || '';
  const roleCustom = document.getElementById('f-role-custom')?.value.trim() || '';
  const baseJobs = STATE.jobs.filter(j => j.status === 'new' && jobMatchesRole(j, rolePreset, roleCustom));
  const counts = {};
  for (const r of REGION_DEFS) counts[r.id] = 0;
  for (const j of baseJobs) {
    for (const rid of jobRegions(j)) counts[rid] = (counts[rid] || 0) + 1;
  }
  el.innerHTML = REGION_DEFS.map(r => `
    <button class="reg-pill ${STATE.regions.has(r.id) ? 'active' : ''}" onclick="toggleRegion('${r.id}')">
      ${esc(r.label)} (${counts[r.id] || 0})
    </button>
  `).join('');
}

function resetAllFilters() {
  STATE.regions.clear();
  document.getElementById('f-role').value = '';
  document.getElementById('f-role-custom').value = '';
  document.getElementById('f-source').value = '';
  document.getElementById('f-exp').value = '';
  document.getElementById('f-method').value = '';
  document.getElementById('search').value = '';
  renderQueue();
}

function selectTopEmail(n) {
  STATE.selected.clear();
  for (const j of filteredJobs().filter(x => x.status === 'new' && x.email).slice(0, n)) {
    STATE.selected.add(j.id);
  }
  renderQueue();
  showBanner(`Picked top ${STATE.selected.size} matching email job(s).`, 'ok');
}

function updateBulkUI() {
  const n = STATE.selected.size;
  const bar = document.getElementById('bulk-bar');
  bar.classList.toggle('show', n > 0);
  document.getElementById('bulk-count').textContent = `${n} selected`;
  const btn = document.getElementById('btn-apply-all');
  const rows = filteredJobs();
  const selEmail = STATE.jobs.filter(j => STATE.selected.has(j.id) && j.status === 'new' && j.email).length;
  const filtNew = rows.filter(j => j.status === 'new');
  const filtEmail = filtNew.filter(j => j.email).length;
  const allEmail = STATE.jobs.filter(j => j.status === 'new' && j.email).length;
  const activeFilt = hasActiveFilters();
  const resetBtn = document.getElementById('btn-reset-filters');
  if (resetBtn) resetBtn.style.display = activeFilt ? '' : 'none';
  if (btn) {
    btn.textContent = selEmail
      ? `Apply Selected (${selEmail})`
      : (activeFilt ? `Apply Filtered (${filtEmail})` : `Apply All Queued (${allEmail})`);
  }

  const regBtn = document.getElementById('reg-pop-btn');
  if (regBtn) {
    if (STATE.regions.size === 0) regBtn.textContent = 'Regions: All ▾';
    else if (STATE.regions.size === 1) {
      const only = REGION_DEFS.find(r => r.id === [...STATE.regions][0])?.label || [...STATE.regions][0];
      regBtn.textContent = `${only} ▾`;
    } else {
      regBtn.textContent = `Regions: ${STATE.regions.size} selected ▾`;
    }
  }

  const targetBtn = document.getElementById('btn-apply-target');
  const summaryEl = document.getElementById('target-summary');
  if (targetBtn) {
    targetBtn.textContent = `Review & Apply (${filtEmail})`;
    targetBtn.disabled = filtEmail === 0;
  }
  if (summaryEl) {
    summaryEl.innerHTML = `<strong>${rows.length}</strong> shown · <strong>${filtEmail}</strong> email`;
  }
}

function toggleAll(checked) {
  for (const j of filteredJobs()) {
    if (checked) STATE.selected.add(j.id);
    else STATE.selected.delete(j.id);
  }
  renderQueue();
}

function toggleOne(id, checked) {
  if (checked) STATE.selected.add(id);
  else STATE.selected.delete(id);
  updateBulkUI();
}

function clearSelection() {
  STATE.selected.clear();
  renderQueue();
}

function renderQueue() {
  renderRegionPills();
  const rows = filteredJobs();
  const tb = document.getElementById('tbody');
  updateBulkUI();
  const selAllEl = document.getElementById('sel-all');
  if (selAllEl) selAllEl.checked = rows.length > 0 && rows.every(j => STATE.selected.has(j.id));
  if (!rows.length) {
    STATE.activeId = null;
    tb.innerHTML = `<div class="empty">No jobs match these filters.</div>`;
    const dp = document.getElementById('detail-pane');
    if (dp) dp.innerHTML = `<div class="empty">No jobs match your current filters. Adjust Region, Role, or Search above.</div>`;
    return;
  }

  if (!STATE.activeId || !rows.some(r => r.id === STATE.activeId)) {
    STATE.activeId = rows[0].id;
  }

  tb.innerHTML = rows.map(j => {
    const scCls = j.score >= 80 ? 'high' : (j.score >= 50 ? 'mid' : 'low');
    const expCls = expBucket(j.exp_label) === 'senior' ? 'warn' : (expBucket(j.exp_label) === 'early' ? 'high' : 'low');
    const locShort = (j.location || '').split(',')[0] || j.source;
    const skillsHtml = (j.matched || '').split(',').filter(Boolean).slice(0, 3).map(sk => `<span class="skill-tag">${esc(sk)}</span>`).join('');
    let methodBadge = j.email
      ? `<span class="pill high">✉ Email</span>`
      : `<span class="pill warn">🌐 Web Form</span>`;
    if (j.replied_at) {
      const isBounce = (j.reply_subject || '').startsWith('[Delivery Notice]');
      methodBadge = `<span class="pill ${isBounce ? 'bounce' : 'high'}">${isBounce ? 'Delivery Notice' : 'Replied ✓'}</span>`;
    } else if (['applied','interview','offer','rejected'].includes(j.status)) {
      methodBadge = `<span class="pill mid">Applied ${esc(fmtDate(j.applied_at))}</span>`;
    }
    const isAct = STATE.activeId === j.id;
    return `
      <div class="job-card ${isAct ? 'active' : ''}" data-job-id="${j.id}" onclick="openJob(${j.id})">
        <input type="checkbox" ${STATE.selected.has(j.id)?'checked':''} onclick="event.stopPropagation()" onchange="toggleOne(${j.id}, this.checked)" style="margin-top:3px;" />
        <div style="flex:1;min-width:0;">
          <div class="job-card-title">
            <span style="overflow:hidden;text-overflow:ellipsis;">${esc(j.title)}</span>
            <span class="pill ${scCls}" style="flex-shrink:0;">${Math.round(j.score)}%</span>
          </div>
          <div class="job-card-sub">${esc(j.company)} · ${esc(locShort)} · ${esc(j.email || j.source)}</div>
          <div class="job-card-meta">
            ${methodBadge}
            <span class="pill ${expCls}">${esc(j.exp_label || 'Any Exp')}</span>
            ${skillsHtml}
          </div>
        </div>
      </div>`;
  }).join('');

  if (STATE.view === 'queue' && STATE.activeId) {
    const dp = document.getElementById('detail-pane');
    const renderedId = Number(dp?.querySelector('[data-detail-job]')?.dataset.detailJob || 0);
    if (renderedId !== STATE.activeId) {
      openJob(STATE.activeId);
    }
  }
}

function renderKanban() {
  const cols = [
    ['new', 'Queued (Top 25)', STATE.jobs.filter(j => j.status === 'new').slice(0, 25)],
    ['applied', 'Applied (Waiting)', STATE.jobs.filter(j => j.status === 'applied' && !j.replied_at)],
    ['replied', 'Replied', STATE.jobs.filter(j => !!j.replied_at && j.status === 'applied')],
    ['interview', 'Interview', STATE.jobs.filter(j => j.status === 'interview')],
    ['done', 'Offer / Rejected', STATE.jobs.filter(j => j.status === 'offer' || j.status === 'rejected')],
  ];
  document.getElementById('kanban').innerHTML = cols.map(([key, title, items]) => `
    <div class="k-col" ondragover="event.preventDefault();this.classList.add('drag-over')" ondragleave="this.classList.remove('drag-over')" ondrop="dropCard(event,'${key}',this)">
      <div class="k-head"><span>${title}</span><span class="nav-badge">${items.length}</span></div>
      ${items.map(j => `
        <div class="k-card" draggable="true" ondragstart="event.dataTransfer.setData('text/plain', '${j.id}')" onclick="openJob(${j.id})">
          <strong>[${j.id}] ${esc(j.title)}</strong>
          <div class="meta">${esc(j.company)} · Score ${j.score}</div>
          <div class="meta">${esc(j.exp_label || '')} ${j.replied_at ? '· Replied' : ''}</div>
        </div>
      `).join('') || '<div class="empty" style="padding:18px;font-size:0.8rem">Empty</div>'}
    </div>
  `).join('');
}

async function dropCard(ev, colKey, el) {
  el.classList.remove('drag-over');
  const id = Number(ev.dataTransfer.getData('text/plain'));
  if (!id) return;
  const map = { new: 'new', applied: 'applied', replied: 'applied', interview: 'interview', done: 'rejected' };
  await updateStatus(id, map[colKey] || 'applied');
}

function renderReplies() {
  const replied = STATE.jobs.filter(j => !!j.replied_at);
  const waiting = STATE.jobs.filter(j => ['applied','interview','offer','rejected'].includes(j.status) && !j.replied_at);
  const repHtml = replied.length ? replied.map(j => `
    <div class="card" style="border-color:rgba(16,185,129,0.5)">
      <div class="drawer-head">
        <div>
          <strong style="font-size:1rem">[${j.id}] ${esc(j.title)} @ ${esc(j.company)}</strong>
          <div class="meta">From: ${esc(j.reply_from)} · ${esc(fmtDate(j.reply_date))}</div>
          <div class="meta"><strong>Subject:</strong> ${esc(j.reply_subject)}</div>
        </div>
        <div class="actions">
          <button class="good" onclick="updateStatus(${j.id}, 'interview')">Move to Interview</button>
          <button onclick="openJob(${j.id})">Open</button>
        </div>
      </div>
      <pre>${esc(j.reply_snippet || '')}</pre>
    </div>`).join('') : '<div class="card"><div class="empty">No Gmail replies matched yet. Click "Check Gmail Replies" after setting your Gmail App Password in Settings & Keys.</div></div>';

  const waitHtml = waiting.map(j => `
    <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid var(--border);font-size:0.86rem;">
      <div><strong>[${j.id}] ${esc(j.title)}</strong> — ${esc(j.company)} <span style="color:var(--muted)">(${esc(j.email || j.url)})</span></div>
      <div style="display:flex;gap:8px;align-items:center;"><span style="color:var(--muted)">Sent ${esc(fmtDate(j.applied_at))}</span><button onclick="openJob(${j.id})">View</button></div>
    </div>`).join('');

  document.getElementById('replies-body').innerHTML = `
    <div class="card"><h3>Replies Received (${replied.length})</h3>${repHtml}</div>
    <div class="card"><h3>Waiting for Reply (${waiting.length})</h3>${waitHtml || '<div class="empty">None waiting.</div>'}</div>
  `;
}

async function loadProfile() {
  const r = await fetch('/api/profile');
  const p = await r.json();
  STATE.profile = p;
  const gh = p.github || {};
  const repoCards = (gh.projects || []).map(repo => `
    <div class="card" style="margin-bottom:0">
      <div class="drawer-head" style="margin-bottom:6px">
        <strong><a href="${esc(repo.url)}" target="_blank" style="color:var(--accent-2)">${esc(repo.name)} ↗</a></strong>
        <span class="pill low">${esc((repo.languages || []).join(', ') || 'Repo')}</span>
      </div>
      <div style="font-size:0.82rem;color:var(--muted);margin-bottom:8px">${esc(repo.description || 'No description')}</div>
      <div class="chips">${(repo.skills || []).map(s => `<span class="chip gh">${esc(s)}</span>`).join('')}</div>
    </div>`).join('');
  document.getElementById('profile-body').innerHTML = `
    <div class="card">
      <div class="drawer-head">
        <div>
          <h3 style="margin:0">Unified Skills (${p.all_skills.length})</h3>
          <div class="meta">GitHub @${esc(gh.username || '—')} synced ${esc(fmtDate(gh.synced_at))}</div>
        </div>
        <button id="btn-gh" onclick="syncGitHub()">Sync GitHub Now</button>
      </div>
      <div class="chips">${p.all_skills.map(s => `<span class="chip ${p.github_skills.includes(s)?'gh':''}">${esc(s)}</span>`).join('')}</div>
    </div>
    <div class="card">
      <h3>GitHub Projects Used in AI Matching (${(gh.projects || []).length})</h3>
      <div class="grid-2">${repoCards || '<div class="empty">No synced repos yet.</div>'}</div>
    </div>
    <div class="card">
      <h3>Extracted Resume Text (${esc(p.resume_path)})</h3>
      <pre style="max-height:280px;overflow-y:auto">${esc(p.resume_text)}</pre>
    </div>
  `;
}

async function loadSettings() {
  const r = await fetch('/api/config');
  const d = await r.json();
  STATE.config = d.config;
  const c = d.config;
  const keys = d.keys;
  const enabledSet = new Set((c.sources && c.sources.enabled) || []);
  const srcChecks = ['infopark','technopark','cyberpark','remotive','remoteok','arbeitnow','jobicy','adzuna'].map(s => `
    <label style="display:inline-flex;align-items:center;gap:6px;margin-right:12px;font-size:0.85rem;">
      <input type="checkbox" class="src-chk" value="${s}" ${enabledSet.has(s)?'checked':''} /> ${s}
    </label>`).join('');

  document.getElementById('settings-body').innerHTML = `
    <div class="grid-2">
      <div class="card">
        <h3>Session Credentials (In-Memory Only — Never Saved to Disk)</h3>
        <div class="field">
          <label>Gmail App Password (JOBBOT_SMTP_PASSWORD) — <span class="pill ${keys.smtp_password_set?'high':'warn'}">${keys.smtp_password_set?'Connected ✓':'Not Set'}</span></label>
          <div class="pass-wrap" style="width:100%;">
            <input id="key-smtp" type="password" placeholder="16-letter Gmail App Password (leave blank to keep current)" style="flex:1;" />
            <button class="eye-btn" type="button" onclick="togglePass('key-smtp', this)">Show</button>
          </div>
          <div style="font-size:0.76rem;color:var(--muted);margin-top:4px;">Create at <a href="https://myaccount.google.com/apppasswords" target="_blank" style="color:#a5b4fc">myaccount.google.com/apppasswords ↗</a></div>
        </div>
        <div class="field">
          <label>Gemini API Key (GEMINI_API_KEY) — <span class="pill ${keys.gemini_key_set?'high':'low'}">${keys.gemini_key_set?'Set ✓':'Not Set'}</span></label>
          <div class="pass-wrap" style="width:100%;">
            <input id="key-gemini" type="password" placeholder="Optional free key from aistudio.google.com" style="flex:1;" />
            <button class="eye-btn" type="button" onclick="togglePass('key-gemini', this)">Show</button>
          </div>
        </div>
        <div class="field">
          <label>Anthropic Claude Key (ANTHROPIC_API_KEY) — <span class="pill ${keys.anthropic_key_set?'high':'low'}">${keys.anthropic_key_set?'Set ✓':'Not Set'}</span></label>
          <div class="pass-wrap" style="width:100%;">
            <input id="key-claude" type="password" placeholder="Optional Anthropic API key" style="flex:1;" />
            <button class="eye-btn" type="button" onclick="togglePass('key-claude', this)">Show</button>
          </div>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
          <button class="primary" onclick="saveSessionKeys(true)">Save & Test Gmail Login</button>
          <button onclick="saveSessionKeys(false)">Apply Keys Only</button>
          <button id="btn-test-smtp" onclick="testSmtp()">Test Gmail SMTP</button>
        </div>
        <div id="smtp-test-msg" style="margin-top:10px"></div>
      </div>

      <div class="card">
        <h3>AI, Limits & Sources (config.toml)</h3>
        <div class="field"><label>Enabled Sources</label><div>${srcChecks}</div></div>
        <div class="grid-2" style="gap:10px">
          <div class="field"><label>Min Match Score</label><input id="cfg-min-score" type="number" value="${c.search.min_score ?? 25}" /></div>
          <div class="field"><label>Max Experience (Yrs)</label><input id="cfg-max-exp" type="number" value="${c.search.max_experience_years ?? 3}" /></div>
          <div class="field"><label>Max Emails / Day</label><input id="cfg-max-day" type="number" value="${c.apply.max_per_day ?? 25}" /></div>
          <div class="field"><label>AI Provider</label>
            <select id="cfg-ai-prov">
              ${['auto','gemini','claude','off'].map(p => `<option value="${p}" ${(c.ai.provider||'auto')===p?'selected':''}>${p}</option>`).join('')}
            </select>
          </div>
        </div>
        <div class="field"><label>SMTP Gmail User</label><input id="cfg-smtp-user" type="text" value="${esc(c.apply.smtp.user || '')}" /></div>
        <div class="field"><label>GitHub Username</label><input id="cfg-gh-user" type="text" value="${esc(c.profile.github_user || '')}" /></div>
      </div>
    </div>

    <div class="card">
      <h3>Search & Profile Rules (config.toml)</h3>
      <div class="grid-2">
        <div class="field"><label>Target Titles (comma-separated)</label><textarea id="cfg-titles" rows="3">${esc((c.search.titles||[]).join(', '))}</textarea></div>
        <div class="field"><label>Exclude Keywords (comma-separated)</label><textarea id="cfg-exclude" rows="3">${esc((c.search.exclude||[]).join(', '))}</textarea></div>
        <div class="field"><label>Locations (comma-separated)</label><textarea id="cfg-locations" rows="2">${esc((c.search.locations||[]).join(', '))}</textarea></div>
        <div class="field"><label>Profile Summary</label><textarea id="cfg-summary" rows="2">${esc(c.profile.summary || '')}</textarea></div>
      </div>
      <div class="actions">
        <button class="primary" onclick="saveConfig(false)">Save Config</button>
        <button class="good" onclick="saveConfig(true)">Save & Re-score Queued Jobs</button>
      </div>
    </div>
  `;
}

async function saveSessionKeys(andTest=true) {
  const smtpPass = document.getElementById('key-smtp').value.replace(/\s+/g, '');
  const payload = {
    smtp_password: smtpPass,
    gemini_key: document.getElementById('key-gemini').value.trim(),
    anthropic_key: document.getElementById('key-claude').value.trim(),
  };
  const r = await fetch('/api/session-keys', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
  const res = await r.json();
  if (!res.ok) { showBanner(res.error || 'Failed', 'err'); return; }
  await loadJobs();
  await loadSettings();
  if (andTest && (smtpPass || STATE.stats.password_set)) {
    await testSmtp();
  } else {
    showBanner('Session credentials updated in server memory.', 'ok');
  }
}

async function testSmtp() {
  const btn = document.getElementById('btn-test-smtp');
  const box = document.getElementById('smtp-test-msg');
  if (btn) { btn.disabled = true; btn.textContent = 'Testing Gmail...'; }
  try {
    const r = await fetch('/api/test-smtp', { method: 'POST' });
    const res = await r.json();
    if (res.ok) {
      const msg = `Gmail SMTP login verified for ${res.user} (${res.host}). Ready to send!`;
      if (box) box.innerHTML = `<div class="inline-alert ok">${esc(msg)}</div>`;
      showBanner(msg, 'ok');
    } else {
      const err = res.error || 'SMTP test failed.';
      if (box) box.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
      showBanner(err, 'err');
    }
  } catch (e) {
    showBanner('SMTP test request failed: ' + e, 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Test Gmail SMTP'; }
  }
}

async function saveConfig(andRescore) {
  const splitList = id => document.getElementById(id).value.split(',').map(s => s.trim()).filter(Boolean);
  const sources = [...document.querySelectorAll('.src-chk:checked')].map(el => el.value);
  const payload = {
    rescore: andRescore,
    profile: {
      github_user: document.getElementById('cfg-gh-user').value.trim(),
      summary: document.getElementById('cfg-summary').value.trim(),
    },
    search: {
      titles: splitList('cfg-titles'),
      exclude: splitList('cfg-exclude'),
      locations: splitList('cfg-locations'),
      min_score: Number(document.getElementById('cfg-min-score').value || 25),
      max_experience_years: Number(document.getElementById('cfg-max-exp').value || 3),
    },
    sources: { enabled: sources },
    apply: {
      max_per_day: Number(document.getElementById('cfg-max-day').value || 25),
      smtp_user: document.getElementById('cfg-smtp-user').value.trim(),
    },
    ai: { provider: document.getElementById('cfg-ai-prov').value },
  };
  const r = await fetch('/api/config', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
  const res = await r.json();
  if (!res.ok) { showBanner(res.error || 'Save failed', 'err'); return; }
  const extra = res.rescore ? ` Re-scored ${res.rescore.updated} job(s), skipped ${res.rescore.skipped}.` : '';
  showBanner('Saved config.toml.' + extra, 'ok');
  await loadJobs();
}

async function updateStatus(id, status) {
  await fetch('/api/mark', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id, status }) });
  await loadJobs();
}

async function bulkMark(status) {
  const ids = [...STATE.selected];
  if (!ids.length) return;
  await fetch('/api/mark-bulk', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ ids, status }) });
  STATE.selected.clear();
  showBanner(`Updated ${ids.length} job(s) to '${status}'.`, 'ok');
  await loadJobs();
}

async function bulkRedraft() {
  const ids = [...STATE.selected];
  if (!ids.length) return;
  showBanner(`Re-drafting ${ids.length} cover letter(s)...`, 'ok');
  const r = await fetch('/api/redraft', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ ids }) });
  const res = await r.json();
  showBanner(res.ok ? `Re-drafted ${res.count} cover letter(s).` : (res.error || 'Failed'), res.ok ? 'ok' : 'err');
  await loadJobs();
}

async function fetchJobsAI(targeted=false) {
  const btn = document.getElementById(targeted ? 'btn-fetch-target' : 'btn-fetch');
  const origTxt = btn.textContent;
  btn.disabled = true; btn.textContent = targeted ? 'Searching Regions...' : 'Finding Jobs...';
  try {
    const regions = targeted ? [...STATE.regions] : [];
    const customRole = document.getElementById('f-role-custom')?.value.trim() || '';
    const presetRole = document.getElementById('f-role')?.value || '';
    const role = targeted ? (customRole || presetRole) : '';
    const r = await fetch('/api/fetch', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ regions, role }),
    });
    const res = await r.json();
    const scope = regions.length || role ? ` for ${regions.length ? regions.join(', ') : 'all regions'}${role ? ' / ' + role : ''}` : '';
    showBanner(res.ok ? `Fetched jobs${scope} — ${res.added} new job(s) saved (${res.skills.length} skills).` : (res.error || 'Failed'), res.ok ? 'ok' : 'err');
    if (res.ok) await loadJobs();
  } finally {
    btn.disabled = false; btn.textContent = origTxt;
  }
}

async function syncGitHub() {
  const btn = document.getElementById('btn-gh');
  if (btn) { btn.disabled = true; btn.textContent = 'Syncing...'; }
  try {
    const r = await fetch('/api/sync-github', { method: 'POST' });
    const res = await r.json();
    showBanner(res.ok ? `Synced @${res.username}: ${res.projects.length} repos & ${res.skills.length} skills.` : (res.error || 'Failed'), res.ok ? 'ok' : 'err');
    if (res.ok) { await loadJobs(); if (STATE.view === 'profile') await loadProfile(); }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Sync GitHub Now'; }
  }
}

function _colorApLine(line) {
  let cls = '#cbd5e1';
  if (line.includes('[DISPATCH]')) cls = '#34d399';
  else if (line.includes('[MX-GUARD]') || line.includes('[ERROR]') || line.includes('[BOUNCE-GUARD]')) cls = '#f87171';
  else if (line.includes('[SLEEP]') || line.includes('[QUOTA]') || line.includes('[AUTH]')) cls = '#fbbf24';
  else if (line.includes('[TARGET]') || line.includes('[AUTOPILOT]')) cls = '#38bdf8';
  else if (line.includes('[SCOUT]')) cls = '#c084fc';
  return `<div style="color:${cls};margin-bottom:3px;">${esc(line)}</div>`;
}

async function loadAutopilot(quiet=false) {
  const r = await fetch('/api/autopilot');
  const d = await r.json();
  const ap = d.autopilot || {};
  const running = !!ap.running;
  const logsHtml = (ap.logs || []).length ? ap.logs.map(_colorApLine).join('') : '<div style="color:var(--muted)">Autopilot is waiting. Pick your regions/role and click Start 24/7 Autopilot or Run 1 Cycle Now.</div>';
  const bouncedHtml = (d.bounced || []).map(e => `<span class="chip">${esc(e)}</span>`).join('') || '<span style="color:var(--muted);font-size:0.82rem;">No bounced emails quarantined yet.</span>';

  if (quiet && document.getElementById('ap-terminal')) {
    const term = document.getElementById('ap-terminal');
    term.innerHTML = logsHtml;
    term.scrollTop = term.scrollHeight;
    const badge = document.getElementById('ap-status-badge');
    if (badge) {
      badge.className = 'ap-badge ' + (running ? 'on' : 'off');
      badge.textContent = running ? `ACTIVE · Next: ${ap.next_run || 'Soon'}` : 'PAUSED';
    }
    return;
  }

  const regOpts = REGION_DEFS.map(r => `
    <label style="display:inline-flex;align-items:center;gap:5px;margin-right:10px;font-size:0.82rem;">
      <input type="checkbox" class="ap-reg-chk" value="${r.id}" ${(ap.regions||[]).includes(r.id)?'checked':''} /> ${esc(r.label)}
    </label>`).join('');

  document.getElementById('autopilot-body').innerHTML = `
    <div class="card">
      <div class="drawer-head">
        <div>
          <h3 style="margin:0">24/7 Zero-Click Autopilot Worker</h3>
          <div class="meta">Scouts jobs, syncs Gmail bounces, checks DNS MX records, prioritizes HR morning hours, and applies with anti-spam jitter.</div>
        </div>
        <span id="ap-status-badge" class="ap-badge ${running?'on':'off'}">${running ? `ACTIVE · Next: ${esc(ap.next_run || 'Soon')}` : 'PAUSED'}</span>
      </div>
      <div class="field"><label>Autopilot Target Regions (leave unchecked for All Regions)</label><div>${regOpts}</div></div>
      <div class="grid-2" style="gap:10px;">
        <div class="field"><label>Target Job Role Filter (optional)</label><input id="ap-role" type="text" value="${esc(ap.role || '')}" placeholder="e.g. python, odoo, fullstack, or leave blank" /></div>
        <div class="grid-2" style="gap:10px;">
          <div class="field"><label>Scan Interval (mins)</label><input id="ap-interval" type="number" min="5" value="${ap.interval_min || 30}" /></div>
          <div class="field"><label>Emails / Cycle</label><input id="ap-batch" type="number" min="1" max="20" value="${ap.max_per_cycle || 3}" /></div>
        </div>
      </div>
      <div class="actions">
        ${running
          ? `<button class="danger" onclick="controlAutopilot('stop')">Pause Autopilot</button>`
          : `<button class="primary" onclick="controlAutopilot('start')">Start 24/7 Autopilot</button>`}
        <button onclick="controlAutopilot('run_once')">Run 1 Cycle Now</button>
        <button class="good" onclick="seedPartners()">Load Verified Odoo / IT Companies</button>
      </div>
    </div>

    <div class="card">
      <h3>Global HR Timezone Radar</h3>
      <div class="radar-strip" id="radar-strip"></div>
    </div>

    <div class="card">
      <h3>Live Autopilot Activity Stream</h3>
      <div id="ap-terminal" class="ap-term">${logsHtml}</div>
    </div>

    <div class="grid-2">
      <div class="card">
        <h3>DNS MX Deliverability Guard</h3>
        <div class="field">
          <label>Verify any HR email before sending</label>
          <div class="pass-wrap" style="width:100%;">
            <input id="mx-test-email" type="text" placeholder="careers@company.com" style="flex:1;background:var(--bg);" />
            <button onclick="verifyMxEmail()">Check MX</button>
          </div>
        </div>
        <div id="mx-test-out" style="margin-bottom:10px;"></div>
        <div class="actions">
          <button onclick="auditMxQueue()">Audit All Queued Emails (MX)</button>
          <button onclick="checkReplies()">Sync Gmail Bounces &amp; Replies</button>
        </div>
      </div>
      <div class="card">
        <h3>Quarantined / Bounced Emails (${(d.bounced || []).length})</h3>
        <div style="font-size:0.8rem;color:var(--muted);margin-bottom:8px;">Automatically blocked from future sends and excluded from your daily Gmail quota.</div>
        <div class="chips">${bouncedHtml}</div>
      </div>
    </div>
  `;
  const term = document.getElementById('ap-terminal');
  if (term) term.scrollTop = term.scrollHeight;
  renderRadar();
}

async function controlAutopilot(action) {
  const regions = [...document.querySelectorAll('.ap-reg-chk:checked')].map(el => el.value);
  const role = document.getElementById('ap-role')?.value.trim() || '';
  const interval_min = Number(document.getElementById('ap-interval')?.value || 30);
  const max_per_cycle = Number(document.getElementById('ap-batch')?.value || 3);
  const r = await fetch('/api/autopilot', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ action, regions, role, interval_min, max_per_cycle }),
  });
  const res = await r.json();
  showBanner(res.ok ? (res.message || `Autopilot ${action} updated.`) : (res.error || 'Failed'), res.ok ? 'ok' : 'err');
  await loadJobs();
  await loadAutopilot();
}

async function verifyMxEmail() {
  const email = document.getElementById('mx-test-email')?.value.trim() || '';
  const out = document.getElementById('mx-test-out');
  if (!email) return;
  const r = await fetch('/api/verify-mx', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ email }) });
  const res = await r.json();
  if (out) out.innerHTML = `<div class="inline-alert ${res.valid ? 'ok' : 'err'}">${esc(res.reason || res.error || '')}</div>`;
}

async function auditMxQueue() {
  showBanner('Running DNS MX check across queued jobs...', 'ok');
  const r = await fetch('/api/audit-mx', { method: 'POST' });
  const res = await r.json();
  showBanner(res.ok ? `MX Audit: ${res.valid} valid, ${res.quarantined} dead/invalid quarantined.` : (res.error || 'Failed'), res.ok ? 'ok' : 'err');
  await loadJobs();
  if (STATE.view === 'autopilot') await loadAutopilot();
}

async function seedPartners() {
  const regions = [...STATE.regions];
  showBanner('Loading MX-verified Odoo & IT partner directory...', 'ok');
  const r = await fetch('/api/seed-partners', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ regions }) });
  const res = await r.json();
  showBanner(res.ok ? `Added ${res.added} verified Odoo/IT consultancy lead(s) to queue.` : (res.error || 'Failed'), res.ok ? 'ok' : 'err');
  await loadJobs();
}

async function findEmailOnWebsite(id) {
  showBanner('Scanning company website (/careers, /contact) for HR email...', 'ok');
  const r = await fetch('/api/find-email', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id }) });
  const res = await r.json();
  if (res.ok && res.email) {
    showBanner(`Found deliverable HR email: ${res.email}`, 'ok');
    await openJob(id);
    await loadJobs();
  } else {
    showBanner(res.message || res.error || 'No public HR email found on site.', 'err');
  }
}

async function checkReplies() {
  const btn = document.getElementById('btn-replies');
  btn.disabled = true; btn.textContent = 'Checking Gmail...';
  try {
    const r = await fetch('/api/check-replies', { method: 'POST' });
    const res = await r.json();
    if (res.ok) {
      showBanner(`Checked ${res.checked} inbox messages — ${res.matched} matched (${res.new_replies} new).`, 'ok');
      await loadJobs();
    } else {
      const err = res.error || 'Could not check Gmail replies.';
      const needKey = err.toLowerCase().includes('missing') || err.toLowerCase().includes('app password') || err.toLowerCase().includes('not configured');
      showBanner(err, 'err', needKey ? 'Set App Password →' : '', needKey ? goToSettings : null);
    }
  } finally {
    btn.disabled = false; btn.textContent = 'Check Gmail Replies';
  }
}

let BATCH_CANDIDATES = [];
function getSelectedBatchIds() {
  return [...document.querySelectorAll('.batch-item-chk:checked')].map(el => Number(el.value));
}

function updateBatchSummary() {
  const checkedIds = getSelectedBatchIds();
  const rem = Math.max(0, (STATE.stats.max_per_day || 25) - (STATE.stats.applied_today || 0));
  const ignore = document.getElementById('ignore-limit')?.checked;
  const willSend = ignore ? checkedIds.length : Math.min(checkedIds.length, rem);
  const btn = document.getElementById('btn-confirm-batch');
  const info = document.getElementById('batch-pick-info');
  if (btn) {
    btn.textContent = willSend ? `Send ${willSend} Email(s) Now` : 'Select Jobs to Send';
    btn.disabled = willSend === 0;
  }
  if (info) {
    info.textContent = !ignore && checkedIds.length > rem
      ? `${checkedIds.length} checked — top ${willSend} will send now (daily limit: ${rem}), ${checkedIds.length - willSend} stay queued for tomorrow.`
      : `${willSend} email(s) ready to send with resume.pdf attached.`;
  }
}

function batchPickAll(checked) {
  document.querySelectorAll('.batch-item-chk').forEach(el => { el.checked = checked; });
  updateBatchSummary();
}

function batchPickLimit(n) {
  document.querySelectorAll('.batch-item-chk').forEach((el, idx) => { el.checked = idx < n; });
  updateBatchSummary();
}

async function toggleBatchPreview(id) {
  const box = document.getElementById('bp-' + id);
  if (!box) return;
  if (box.style.display === 'block') { box.style.display = 'none'; return; }
  box.style.display = 'block';
  box.textContent = 'Loading cover letter...';
  const r = await fetch('/api/job?id=' + id);
  const j = await r.json();
  box.textContent = j.letter || '(No letter drafted yet)';
}

function openBatchModal(mode='auto') {
  const sel = STATE.jobs.filter(j => STATE.selected.has(j.id) && j.status === 'new' && j.email);
  const filt = filteredJobs().filter(j => j.status === 'new' && j.email);
  const all = STATE.jobs.filter(j => j.status === 'new' && j.email);
  let candidates;
  if (mode === 'filtered') candidates = filt;
  else candidates = sel.length ? sel : (hasActiveFilters() ? filt : all);
  if (!candidates.length) { showBanner('No queued jobs with HR emails match your selected region / role / filters.', 'err'); return; }
  BATCH_CANDIDATES = candidates;
  const rem = Math.max(0, (STATE.stats.max_per_day || 25) - (STATE.stats.applied_today || 0));
  const regText = STATE.regions.size ? [...STATE.regions].map(id => REGION_DEFS.find(r => r.id === id)?.label || id).join(', ') : 'All Regions';
  const roleEl = document.getElementById('f-role');
  const roleText = document.getElementById('f-role-custom')?.value.trim() || (roleEl?.value ? roleEl.options[roleEl.selectedIndex].text : 'All IT Roles');
  document.getElementById('batch-meta').textContent = `${regText} · ${roleText} · Daily allowance left: ${rem} · Sender: ${STATE.stats.smtp_user || 'not set'}`;
  document.getElementById('batch-msg').innerHTML = '';
  document.getElementById('batch-smtp-box').innerHTML = STATE.stats.password_set ? '' : `
    <div class="inline-alert warn">
      <strong>Step 1: Enter your 16-letter Google App Password</strong> (not your regular Gmail password; stored in memory only).
      <a href="https://myaccount.google.com/apppasswords" target="_blank" style="color:#a5b4fc;text-decoration:underline;margin-left:4px;">Get App Password ↗</a>
      <div class="pass-wrap" style="width:100%;margin-top:8px;">
        <input id="batch-smtp-pass" type="password" placeholder="xxxx xxxx xxxx xxxx" style="flex:1;background:var(--bg);" />
        <button class="eye-btn" type="button" onclick="togglePass('batch-smtp-pass', this)">Show</button>
      </div>
    </div>`;
  document.getElementById('batch-list').innerHTML = candidates.map((j, idx) => `
    <div style="padding:8px 10px;border-bottom:1px solid var(--border);font-size:0.84rem;">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
        <label style="display:flex;align-items:flex-start;gap:8px;cursor:pointer;flex:1;">
          <input type="checkbox" class="batch-item-chk" value="${j.id}" ${idx < Math.max(rem, 1) ? 'checked' : ''} onchange="updateBatchSummary()" style="margin-top:3px;" />
          <div>
            <strong>${esc(j.title)}</strong> — ${esc(j.company)}
            <div style="color:var(--muted);font-size:0.78rem;">To: ${esc(j.email)} · ${Math.round(j.score)}% match · ${esc(j.exp_label || 'Any')}</div>
          </div>
        </label>
        <button class="mini-btn" type="button" onclick="toggleBatchPreview(${j.id})">Preview Letter</button>
      </div>
      <pre id="bp-${j.id}" style="display:none;margin-top:8px;padding:8px;background:var(--bg);border:1px solid var(--border);border-radius:7px;font-size:0.79rem;"></pre>
    </div>`).join('');
  updateBatchSummary();
  document.getElementById('batch-backdrop').classList.add('open');
}

function closeBatchModal() { document.getElementById('batch-backdrop').classList.remove('open'); }

async function confirmBatchApply() {
  const btn = document.getElementById('btn-confirm-batch');
  const msgEl = document.getElementById('batch-msg');
  const idsToSend = getSelectedBatchIds();
  if (!idsToSend.length) {
    msgEl.innerHTML = `<div class="inline-alert err">Check at least one job below to send.</div>`;
    return;
  }
  btn.disabled = true; btn.textContent = 'Sending emails...';
  msgEl.innerHTML = '';
  try {
    const inlinePassEl = document.getElementById('batch-smtp-pass');
    const inlinePass = inlinePassEl ? inlinePassEl.value.replace(/\s+/g, '') : '';
    if (!STATE.stats.password_set && !inlinePass) {
      msgEl.innerHTML = `<div class="inline-alert err">Paste your 16-letter Google App Password above before sending.</div>`;
      inlinePassEl?.focus();
      return;
    }
    if (inlinePass) {
      const kr = await fetch('/api/session-keys', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ smtp_password: inlinePass }) });
      const kres = await kr.json();
      if (!kres.ok) {
        msgEl.innerHTML = `<div class="inline-alert err">${esc(kres.error || 'Could not save Gmail App Password.')}</div>`;
        return;
      }
    }
    const ignore_limit = document.getElementById('ignore-limit').checked;
    const dedupe_domain = document.getElementById('dedupe-domain') ? document.getElementById('dedupe-domain').checked : false;
    const refresh_content = document.getElementById('refresh-content') ? document.getElementById('refresh-content').checked : true;
    const r = await fetch('/api/apply-batch', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ ids: idsToSend, ignore_limit, dedupe_domain, refresh_content }) });
    const res = await r.json();
    if (!res.ok) {
      const err = res.error || 'Batch send failed.';
      msgEl.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
      showBanner(err, 'err');
      await loadJobs();
      return;
    }
    if (res.errors && res.errors.length && !res.sent.length) {
      const err = res.errors[0].error || 'Batch send failed.';
      msgEl.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
      showBanner(err, 'err');
      await loadJobs();
      return;
    }
    closeBatchModal();
    showBanner(`Sent ${res.sent.length} application(s)` + (res.errors.length ? ` · Stopped: ${res.errors[0].error}` : '! Check Gmail Sent folder to confirm.'), res.errors.length ? 'err' : 'ok');
    STATE.selected.clear();
    await loadJobs();
  } catch (e) {
    const err = 'Send request failed: ' + e;
    msgEl.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
    showBanner(err, 'err');
  } finally {
    updateBatchSummary();
  }
}

function copyText(txt, label) {
  navigator.clipboard.writeText(txt || '');
  showBanner('Copied ' + label + ' to clipboard.', 'ok');
}

async function openJob(id) {
  STATE.activeId = id;
  document.querySelectorAll('.job-card').forEach(el => el.classList.toggle('active', Number(el.dataset.jobId) === id));
  const r = await fetch('/api/job?id=' + id);
  const j = await r.json();
  window._CURRENT_JOB = j;
  const inSplit = STATE.view === 'queue';
  const statusOpts = ['new','applied','interview','offer','rejected','bounced','skip'].map(s =>
    `<option value="${s}" ${j.status===s?'selected':''}>${s}</option>`
  ).join('');
  const replyCard = j.replied_at ? `
    <details class="detail-section" open style="border-color:rgba(16,185,129,0.5)">
      <summary>Reply Received (${esc(fmtDate(j.reply_date))})</summary>
      <p style="margin:8px 0 6px;font-size:0.84rem"><strong>From:</strong> ${esc(j.reply_from)}<br/><strong>Subject:</strong> ${esc(j.reply_subject)}</p>
      <pre>${esc(j.reply_snippet || '')}</pre>
    </details>` : '';
  const fitCard = j.fit_reason ? `
    <details class="detail-section" open>
      <summary>Match Fit &amp; Experience · ${esc(j.exp_label || 'Unspecified')}</summary>
      <pre style="margin-top:8px;">${esc(j.fit_reason)}</pre>
    </details>` : '';

  const html = `
    <div class="drawer-head" data-detail-job="${j.id}">
      <div style="min-width:0;">
        <h2>[${j.id}] ${esc(j.title)}</h2>
        <div class="meta">${esc(j.company)} · ${esc(j.location)} · Score ${Math.round(j.score)}%</div>
        <div class="meta">HR Email: <strong>${esc(j.email || 'None (Web Form)')}</strong> · Source: ${esc(j.source)}</div>
      </div>
      <div style="display:flex;gap:6px;align-items:center;flex-shrink:0;">
        <select style="padding:5px 8px;font-size:0.8rem;" onchange="updateStatus(${j.id}, this.value)">${statusOpts}</select>
        ${inSplit ? '' : '<button onclick="closeDrawer()">Close</button>'}
      </div>
    </div>
    <div id="drawer-msg"></div>
    ${j.email && j.status !== 'applied' && !STATE.stats.password_set ? `
      <div class="inline-alert warn">
        <strong>Gmail App Password not set.</strong> Paste your 16-letter App Password below to email directly (<a href="https://myaccount.google.com/apppasswords" target="_blank" style="text-decoration:underline;">get one ↗</a>).
        <div class="pass-wrap" style="width:100%;margin-top:8px;">
          <input id="drawer-smtp-pass" type="password" placeholder="xxxx xxxx xxxx xxxx" style="flex:1;background:var(--bg);" />
          <button class="eye-btn" type="button" onclick="togglePass('drawer-smtp-pass', this)">Show</button>
          <button onclick="goToSettings()">Settings &amp; Keys →</button>
        </div>
      </div>` : ''}
    <div class="card" style="background:var(--panel-2);">
      <h3>Email Subject &amp; Cover Letter</h3>
      <div class="field">
        <label>Email Subject</label>
        <input id="subject-box" type="text" value="${esc(j.email_subject || ('Application for ' + j.title))}" oninput="this.dataset.dirty='1'" style="width:100%;background:var(--bg);" />
      </div>
      <textarea id="letter-box" rows="10" oninput="this.dataset.dirty='1'" style="width:100%;background:var(--bg);margin-bottom:8px;">${esc(j.letter || '')}</textarea>
      <div style="display:flex;flex-wrap:wrap;gap:8px;">
        ${j.email && j.status !== 'applied' ? `<button class="primary" id="btn-send-single" onclick="sendSingle(${j.id})">Send Email Now</button>` : ''}
        <a class="btn" href="${esc(j.url)}" target="_blank">Open Apply Page ↗</a>
        <button onclick="redraftOne(${j.id})">Re-draft (AI / JD)</button>
        <button onclick="saveLetter(${j.id})">Save Letter</button>
        <button onclick="copyText(document.getElementById('letter-box').value, 'cover letter')">Copy Letter</button>
      </div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px;">
      <button class="mini-btn" onclick="targetRoleFromJob(window._CURRENT_JOB.title)">Target This Role</button>
      ${!j.email && j.url ? `<button class="mini-btn" onclick="findEmailOnWebsite(${j.id})">Find HR Email from Site</button>` : ''}
      ${j.status !== 'applied' ? `<button class="mini-btn good" onclick="updateStatus(${j.id}, 'applied'); closeDrawer();">Mark Applied ✓</button>` : ''}
      <button class="mini-btn" onclick="copyText(STATE.stats.profile_summary, 'summary')">Copy Summary</button>
      <button class="mini-btn" onclick="copyText(STATE.stats.github_url, 'GitHub URL')">Copy GitHub</button>
      <button class="mini-btn" onclick="copyText(STATE.stats.linkedin_url, 'LinkedIn URL')">Copy LinkedIn</button>
    </div>
    ${replyCard}
    ${fitCard}
    <details class="detail-section">
      <summary>Notes</summary>
      <textarea id="note-box" rows="3" placeholder="Interview date, recruiter name, follow-up notes..." style="width:100%;background:var(--bg);margin:8px 0;">${esc(j.notes || '')}</textarea>
      <button class="mini-btn" onclick="saveNote(${j.id})">Save Note</button>
    </details>
    <details class="detail-section">
      <summary>Job Description</summary>
      <pre style="margin-top:8px;">${esc(j.description || '')}</pre>
    </details>
  `;

  if (inSplit) {
    document.getElementById('drawer').innerHTML = '';
    document.getElementById('backdrop').classList.remove('open');
    document.getElementById('detail-pane').innerHTML = html;
  } else {
    document.getElementById('detail-pane').innerHTML = '<div class="empty">Select a job on the left to review and send your tailored email.</div>';
    document.getElementById('drawer').innerHTML = html;
    document.getElementById('backdrop').classList.add('open');
  }
}

function closeDrawer() {
  document.getElementById('backdrop').classList.remove('open');
  document.getElementById('drawer').innerHTML = '';
}

async function saveLetter(id, quiet=false) {
  const letter = document.getElementById('letter-box').value;
  const subject = document.getElementById('subject-box')?.value.trim() || '';
  await fetch('/api/letter', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id, letter, subject }) });
  if (!quiet) showBanner('Saved edited cover letter for #' + id, 'ok');
}

async function redraftOne(id) {
  showBanner('Generating fresh unique email for #' + id + '...', 'ok');
  const r = await fetch('/api/redraft', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ ids: [id] }) });
  const res = await r.json();
  if (res.ok) { await openJob(id); await loadJobs(); showBanner('Generated fresh subject & letter for #' + id, 'ok'); }
  else showBanner(res.error || 'Re-draft failed', 'err');
}

async function sendSingle(id) {
  const btn = document.getElementById('btn-send-single');
  const msgEl = document.getElementById('drawer-msg');
  if (btn) { btn.disabled = true; btn.textContent = 'Sending...'; }
  if (msgEl) msgEl.innerHTML = '';
  try {
    const inlinePassEl = document.getElementById('drawer-smtp-pass');
    const inlinePass = inlinePassEl ? inlinePassEl.value.replace(/\s+/g, '') : '';
    if (inlinePass) {
      const kr = await fetch('/api/session-keys', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ smtp_password: inlinePass }) });
      const kres = await kr.json();
      if (!kres.ok) {
        const err = kres.error || 'Could not save Gmail App Password.';
        if (msgEl) msgEl.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
        showBanner(err, 'err');
        return;
      }
    }
    const edited = document.getElementById('letter-box')?.dataset.dirty === '1' || document.getElementById('subject-box')?.dataset.dirty === '1';
    if (edited) await saveLetter(id, true);
    const r = await fetch('/api/apply-batch', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ ids: [id], ignore_limit: false, refresh_content: !edited }) });
    const res = await r.json();
    if (!res.ok || (res.errors && res.errors.length)) {
      const err = (res.errors && res.errors[0] && res.errors[0].error) || res.error || 'Send failed';
      if (msgEl) msgEl.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
      const needKey = err.toLowerCase().includes('app password') || err.toLowerCase().includes('not configured') || err.toLowerCase().includes('535');
      showBanner(err, 'err', needKey ? 'Settings & Keys →' : '', needKey ? goToSettings : null);
      await loadJobs();
    } else if (!res.sent || !res.sent.length) {
      const reason = (res.skipped && res.skipped[0] && res.skipped[0].reason) || 'Not sent';
      if (msgEl) msgEl.innerHTML = `<div class="inline-alert warn">${esc(reason)}</div>`;
      showBanner(reason, 'err');
    } else {
      showBanner('Sent application email for #' + id + ' -> ' + res.sent[0].email, 'ok');
      STATE.activeId = null;
      closeDrawer();
      await loadJobs();
    }
  } catch (e) {
    const err = 'Send failed: ' + e;
    if (msgEl) msgEl.innerHTML = `<div class="inline-alert err">${esc(err)}</div>`;
    showBanner(err, 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Send Email Now'; }
  }
}

async function saveNote(id) {
  const notes = document.getElementById('note-box').value;
  await fetch('/api/note', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id, notes }) });
  showBanner('Saved note for job #' + id, 'ok');
  await loadJobs();
}

loadJobs();
</script>
</body>
</html>
"""


def _build_stats(cfg, jobs):
    sm = cfg.get("apply", {}).get("smtp", {})
    prof = cfg.get("profile", {})
    pwd_env = sm.get("password_env", "JOBBOT_SMTP_PASSWORD")
    con = jobbot.db()
    applied_today_cnt = jobbot.applied_today(con)
    applied_statuses = {"applied", "interview", "offer", "rejected"}
    applied_rows = [j for j in jobs if j["status"] in applied_statuses]
    replied_cnt = sum(1 for j in jobs if j.get("replied_at"))
    gh = jobbot.load_github_profile(cfg) if jobbot.GITHUB_CACHE.exists() else {"projects": []}
    gemini_set = bool(os.environ.get("GEMINI_API_KEY"))
    claude_set = bool(os.environ.get("ANTHROPIC_API_KEY"))
    ai_mode = "Gemini API" if gemini_set else ("Claude API" if claude_set else "Smart GitHub+JD")
    links = prof.get("links", [])
    gh_url = next((l for l in links if "github.com" in l.lower()), f"https://github.com/{prof.get('github_user', '')}")
    li_url = next((l for l in links if "linkedin.com" in l.lower()), "")
    return {
        "total": len(jobs),
        "new": sum(1 for j in jobs if j["status"] == "new"),
        "applied_total": len(applied_rows),
        "applied_today": applied_today_cnt,
        "max_per_day": cfg.get("apply", {}).get("max_per_day", 25),
        "replied": replied_cnt,
        "waiting": sum(1 for j in applied_rows if not j.get("replied_at")),
        "interview": sum(1 for j in jobs if j["status"] == "interview"),
        "offer": sum(1 for j in jobs if j["status"] == "offer"),
        "bounced": sum(1 for j in jobs if j["status"] == "bounced"),
        "autopilot_running": outreach_guard.get_autopilot().status().get("running", False),
        "radar": outreach_guard.get_radar_hubs(),
        "smtp_user": sm.get("user", ""),
        "password_set": bool(os.environ.get(pwd_env)),
        "gemini_set": gemini_set,
        "claude_set": claude_set,
        "github_user": prof.get("github_user", ""),
        "github_projects": len(gh.get("projects", [])),
        "ai_mode": ai_mode,
        "profile_summary": prof.get("summary", ""),
        "github_url": gh_url,
        "linkedin_url": li_url,
    }


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if parsed.path == "/api/jobs":
            cfg = jobbot.load_config()
            con = jobbot.db()
            rows = [
                {
                    "id": r["id"], "source": r["source"], "title": r["title"], "company": r["company"],
                    "location": r["location"], "url": r["url"], "email": r["email"], "score": r["score"],
                    "matched": r["matched"], "status": r["status"], "applied_at": r["applied_at"],
                    "reply_from": r["reply_from"], "reply_subject": r["reply_subject"],
                    "reply_date": r["reply_date"], "replied_at": r["replied_at"],
                    "notes": r["notes"], "exp_label": r["exp_label"], "fit_reason": r["fit_reason"],
                }
                for r in con.execute(
                    "SELECT * FROM jobs ORDER BY (applied_at IS NULL), applied_at DESC, score DESC"
                ).fetchall()
            ]
            self._send_json({"jobs": rows, "stats": _build_stats(cfg, rows)})
            return

        if parsed.path == "/api/job":
            qs = urllib.parse.parse_qs(parsed.query)
            jid = int(qs.get("id", ["0"])[0])
            con = jobbot.db()
            row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not row:
                self._send_json({"error": "Job not found"}, status=404)
                return
            data = dict(row)
            lf = jobbot.OUT_DIR / f"{jid}.txt"
            data["letter"] = lf.read_text(encoding="utf-8", errors="replace") if lf.exists() else ""
            self._send_json(data)
            return

        if parsed.path == "/api/profile":
            cfg = jobbot.load_config()
            resume_path = cfg["profile"]["resume_path"]
            resume_text = jobbot.read_resume(resume_path)
            gh = jobbot.load_github_profile(cfg) if jobbot.GITHUB_CACHE.exists() else {"projects": [], "skills": []}
            res_skills = jobbot.find_skills(resume_text)
            gh_skills = [sk for sk in (gh.get("skills") or []) if sk in jobbot.SKILLS]
            self._send_json({
                "resume_path": resume_path,
                "resume_text": resume_text,
                "resume_skills": res_skills,
                "github_skills": gh_skills,
                "all_skills": sorted(set(res_skills) | set(gh_skills)),
                "github": gh,
            })
            return

        if parsed.path == "/api/autopilot":
            self._send_json({
                "autopilot": outreach_guard.get_autopilot().status(),
                "bounced": sorted(outreach_guard.load_bounced_emails()),
                "radar": outreach_guard.get_radar_hubs(),
            })
            return

        if parsed.path == "/api/config":
            cfg = jobbot.load_config()
            pwd_env = cfg.get("apply", {}).get("smtp", {}).get("password_env", "JOBBOT_SMTP_PASSWORD")
            self._send_json({
                "config": cfg,
                "keys": {
                    "smtp_password_set": bool(os.environ.get(pwd_env)),
                    "gemini_key_set": bool(os.environ.get("GEMINI_API_KEY")),
                    "anthropic_key_set": bool(os.environ.get("ANTHROPIC_API_KEY")),
                },
            })
            return

        if parsed.path == "/api/export.csv":
            con = jobbot.db()
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow([
                "id", "title", "company", "location", "email", "score", "status",
                "applied_at", "replied_at", "reply_from", "reply_subject", "notes", "url",
            ])
            for r in con.execute("SELECT * FROM jobs ORDER BY score DESC"):
                w.writerow([
                    r["id"], r["title"], r["company"], r["location"], r["email"], r["score"],
                    r["status"], r["applied_at"], r["replied_at"], r["reply_from"],
                    r["reply_subject"], r["notes"], r["url"],
                ])
            raw = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="applications.csv"')
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/mark":
            body = self._read_json()
            jid = int(body["id"])
            status = body.get("status", "")
            if status not in VALID_STATUSES:
                self._send_json({"ok": False, "error": "Invalid status"}, status=400)
                return
            con = jobbot.db()
            if status == "applied":
                con.execute(
                    "UPDATE jobs SET status=?, applied_at=COALESCE(applied_at, ?) WHERE id=?",
                    (status, datetime.now().isoformat(timespec="seconds"), jid),
                )
            else:
                con.execute("UPDATE jobs SET status=? WHERE id=?", (status, jid))
            con.commit()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/mark-bulk":
            body = self._read_json()
            ids = [int(x) for x in body.get("ids", [])]
            status = body.get("status", "")
            if status not in VALID_STATUSES:
                self._send_json({"ok": False, "error": "Invalid status"}, status=400)
                return
            con = jobbot.db()
            for jid in ids:
                con.execute("UPDATE jobs SET status=? WHERE id=?", (status, jid))
            con.commit()
            self._send_json({"ok": True, "count": len(ids)})
            return

        if parsed.path == "/api/note":
            body = self._read_json()
            jid = int(body["id"])
            con = jobbot.db()
            con.execute("UPDATE jobs SET notes=? WHERE id=?", (body.get("notes", ""), jid))
            con.commit()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/letter":
            body = self._read_json()
            jid = int(body["id"])
            jobbot.OUT_DIR.mkdir(exist_ok=True)
            (jobbot.OUT_DIR / f"{jid}.txt").write_text(body.get("letter", ""), encoding="utf-8")
            if body.get("subject"):
                con = jobbot.db()
                con.execute("UPDATE jobs SET email_subject=? WHERE id=?", (body["subject"].strip(), jid))
                con.commit()
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/redraft":
            body = self._read_json()
            ids = [int(x) for x in body.get("ids", [])]
            cfg = jobbot.load_config()
            con = jobbot.db()
            resume_text = jobbot.read_resume(cfg["profile"]["resume_path"])
            gh = jobbot.load_github_profile(cfg)
            cnt = 0
            try:
                for jid in ids:
                    j = jobbot.get_job(con, jid)
                    matched = [m for m in (j.get("matched") or "").split(",") if m]
                    jobbot.make_letter(cfg, j, resume_text, matched, gh, fresh=True)
                    cnt += 1
                self._send_json({"ok": True, "count": cnt})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        if parsed.path == "/api/check-replies":
            cfg = jobbot.load_config()
            try:
                res = jobbot.check_replies(cfg)
                self._send_json({"ok": True, **res})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        if parsed.path == "/api/apply-batch":
            body = self._read_json()
            ids = [int(x) for x in body.get("ids", [])]
            ignore_limit = bool(body.get("ignore_limit", False))
            dedupe_domain = bool(body.get("dedupe_domain", False))
            refresh_content = bool(body.get("refresh_content", True))
            cfg = jobbot.load_config()
            try:
                res = jobbot.apply_jobs_batch(cfg, ids, ignore_limit=ignore_limit, dedupe_domain=dedupe_domain, refresh_content=refresh_content)
                self._send_json({"ok": True, **res})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        if parsed.path == "/api/autopilot":
            body = self._read_json()
            action = body.get("action", "status")
            ap = outreach_guard.get_autopilot()
            if action == "start":
                st = ap.start(
                    interval_min=body.get("interval_min", 30),
                    max_per_cycle=body.get("max_per_cycle", 3),
                    regions=body.get("regions") or [],
                    role=body.get("role") or "",
                )
                self._send_json({"ok": True, "message": "24/7 Autopilot started.", "autopilot": st})
            elif action == "stop":
                st = ap.stop()
                self._send_json({"ok": True, "message": "Autopilot paused.", "autopilot": st})
            elif action == "run_once":
                res = ap.run_once_async(
                    regions=body.get("regions"),
                    role=body.get("role"),
                    max_per_cycle=body.get("max_per_cycle"),
                )
                self._send_json({"ok": True, **res, "autopilot": ap.status()})
            else:
                self._send_json({"ok": True, "autopilot": ap.status()})
            return

        if parsed.path == "/api/verify-mx":
            body = self._read_json()
            cfg = jobbot.load_config()
            excluded = cfg.get("safety", {}).get("excluded_domains", [])
            ok, reason = outreach_guard.verify_email_deliverability(body.get("email", ""), excluded_domains=excluded, check_mx=True)
            self._send_json({"ok": True, "valid": ok, "reason": reason})
            return

        if parsed.path == "/api/audit-mx":
            cfg = jobbot.load_config()
            res = jobbot.audit_mx_queue(cfg)
            self._send_json({"ok": True, **res})
            return

        if parsed.path == "/api/seed-partners":
            body = self._read_json()
            cfg = jobbot.load_config()
            res = jobbot.seed_partner_directory(cfg, regions=body.get("regions"))
            self._send_json({"ok": True, **res})
            return

        if parsed.path == "/api/find-email":
            body = self._read_json()
            jid = int(body.get("id", 0))
            con = jobbot.db()
            j = jobbot.get_job(con, jid)
            url = j.get("url") or ""
            cfg = jobbot.load_config()
            excluded = cfg.get("safety", {}).get("excluded_domains", [])
            found = outreach_guard.find_emails_for_website(url)
            picked = ""
            for cand in found:
                ok, _ = outreach_guard.verify_email_deliverability(cand, excluded_domains=excluded, check_mx=True)
                if ok:
                    picked = cand
                    break
            if picked:
                con.execute("UPDATE jobs SET email=? WHERE id=?", (picked, jid))
                con.commit()
                self._send_json({"ok": True, "email": picked})
            else:
                self._send_json({"ok": False, "message": "No deliverable HR email found on company site."})
            return

        if parsed.path == "/api/fetch":
            body = self._read_json()
            regions = body.get("regions") or []
            role = body.get("role") or ""
            cfg = jobbot.load_config()
            try:
                res = jobbot.run_fetch(cfg, demo=False, sync_gh=False, verbose=False, regions=regions, role=role)
                self._send_json({"ok": True, **res})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        if parsed.path == "/api/sync-github":
            cfg = jobbot.load_config()
            try:
                res = jobbot.sync_github_profile(cfg)
                self._send_json({"ok": True, **res})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        if parsed.path == "/api/test-smtp":
            cfg = jobbot.load_config()
            try:
                res = jobbot.test_smtp(cfg)
                self._send_json({"ok": True, **res})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=400)
            return

        if parsed.path == "/api/session-keys":
            body = self._read_json()
            cfg = jobbot.load_config()
            pwd_env = cfg.get("apply", {}).get("smtp", {}).get("password_env", "JOBBOT_SMTP_PASSWORD")
            if body.get("smtp_password"):
                os.environ[pwd_env] = body["smtp_password"].replace(" ", "").strip()
            if body.get("gemini_key"):
                os.environ["GEMINI_API_KEY"] = body["gemini_key"]
            if body.get("anthropic_key"):
                os.environ["ANTHROPIC_API_KEY"] = body["anthropic_key"]
            self._send_json({"ok": True})
            return

        if parsed.path == "/api/autopilot":
            self._send_json({
                "autopilot": outreach_guard.get_autopilot().status(),
                "bounced": sorted(outreach_guard.load_bounced_emails()),
                "radar": outreach_guard.get_radar_hubs(),
            })
            return

        if parsed.path == "/api/config":
            body = self._read_json()
            cfg = jobbot.load_config()
            if "profile" in body:
                cfg.setdefault("profile", {}).update(body["profile"])
            if "search" in body:
                cfg.setdefault("search", {}).update(body["search"])
            if "sources" in body:
                cfg.setdefault("sources", {})["enabled"] = [s for s in body["sources"].get("enabled", []) if s in ALL_SOURCES]
            if "apply" in body:
                if "max_per_day" in body["apply"]:
                    cfg.setdefault("apply", {})["max_per_day"] = int(body["apply"]["max_per_day"])
                if "smtp_user" in body["apply"]:
                    cfg.setdefault("apply", {}).setdefault("smtp", {})["user"] = body["apply"]["smtp_user"]
            if "ai" in body:
                cfg.setdefault("ai", {}).update(body["ai"])
            cfg = jobbot.save_config(cfg)
            rescore_res = jobbot.rescore_jobs(cfg) if body.get("rescore") else None
            self._send_json({"ok": True, "rescore": rescore_res})
            return

        self.send_error(404)


class _DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"


def serve(port=8765, open_browser=True):
    server = _DashboardServer(("127.0.0.1", port), DashboardHandler)
    url = f"http://127.0.0.1:{port}/"
    print(f"jobbot dashboard running at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    serve()
