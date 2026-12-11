"""FastAPI Dashboard API on loopback + SSE event stream + Control Center Web UI."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from continuum.config import (
    BridgeConfig,
    build_adapter,
    discover_local_workspaces,
    list_available_providers,
    load_config,
    save_config,
)
from continuum.diagnostics import run_diagnostics
from continuum.models import InterruptReason
from continuum.supervisor import Supervisor


class TriggerRequest(BaseModel):
    reason: InterruptReason = InterruptReason.MANUAL_STOP
    auto_approve: bool = False
    source_session_id: str | None = None


class FailoverToggleRequest(BaseModel):
    enabled: bool


class ConfigUpdateRequest(BaseModel):
    source_provider: str
    target_provider: str
    credit_limit: int = 2
    max_tokens: int = 45
    auto_approve: bool = False
    workspace_path: str | None = None


class RunTaskRequest(BaseModel):
    goal: str
    auto_approve: bool = True


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="theme-color" content="#0b1322" />
  <title>Continuum</title>
  <link rel="icon" type="image/jpeg" href="/assets/logo.jpg" />
  <style>
    :root {
      --bg: #f8fafc;
      --surface: #f8fafc;
      --card-bg: #ffffff;
      --navy: #0f172a;
      --teal: #0d9488;
      --teal-soft: rgba(13, 148, 136, 0.12);
      --warn: #d97706;
      --warn-bg: rgba(245, 158, 11, 0.12);
      --err: #dc2626;
      --err-bg: rgba(220, 38, 38, 0.12);
      --border: rgba(15, 23, 42, 0.08);
      --text: #0f172a;
      --muted: #64748b;
      --input-bg: #f1f5f9;
      --shadow: 0 2px 12px rgba(15, 23, 42, 0.04);
    }
    body.dark {
      --bg: #0b1120;
      --surface: #0b1120;
      --card-bg: #111827;
      --border: rgba(255, 255, 255, 0.08);
      --text: #f1f5f9;
      --muted: #94a3b8;
      --input-bg: #1e293b;
      --shadow: 0 4px 20px rgba(0, 0, 0, 0.35);
    }
    * { box-sizing: border-box; font-family: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, sans-serif; }
    body { margin: 0; background: var(--bg); color: var(--text); min-height: 100vh; overflow-x: hidden; transition: background 0.2s ease, color 0.2s ease; }
    .container { width: 100%; margin: 0; padding: 0; }
    .shell { background: var(--surface); min-height: 100vh; display: flex; flex-direction: column; }
    .topbar { background: linear-gradient(135deg, #0b1322 0%, #111c33 100%); color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid rgba(255,255,255,0.06); }
    .brand { display: flex; align-items: center; gap: 14px; }
    .brand-logo-wrap { width: 42px; height: 42px; border-radius: 11px; overflow: hidden; border: 1px solid rgba(94,234,212,0.35); box-shadow: 0 0 16px rgba(56,189,248,0.28); flex-shrink: 0; background: #142b3b; }
    .brand-logo { width: 100%; height: 100%; object-fit: cover; transform: scale(1.36); display: block; }
    .topbar h1 { margin: 0; font-size: 15px; letter-spacing: 0.05em; font-weight: 700; }
    .subtitle { font-size: 12px; color: #94a3b8; margin-top: 2px; }
    .top-right { display: flex; align-items: center; gap: 10px; }
    .theme-btn { background: rgba(255,255,255,0.09); border: 1px solid rgba(255,255,255,0.14); color: #fff; padding: 5px 11px; border-radius: 999px; font-size: 13px; cursor: pointer; transition: background 0.15s ease; }
    .theme-btn:hover { background: rgba(255,255,255,0.18); }
    .badge { font-size: 11px; font-weight: 700; padding: 5px 12px; border-radius: 999px; background: rgba(20,184,166,0.2); color: #5eead4; border: 1px solid rgba(94,234,212,0.25); }
    .stepper { display: flex; align-items: center; justify-content: space-between; gap: 4px; padding: 10px 24px; background: #0f172a; border-bottom: 1px solid rgba(255,255,255,0.06); }
    .step { display: inline-flex; align-items: center; gap: 6px; font-size: 10.5px; font-weight: 600; color: #64748b; padding: 4px 10px; border-radius: 999px; background: rgba(255,255,255,0.04); white-space: nowrap; transition: all 0.2s ease; }
    .step .led { width: 7px; height: 7px; border-radius: 50%; background: #334155; }
    .step.done { color: #99f6e4; background: rgba(13,148,136,0.18); }
    .step.done .led { background: #14b8a6; box-shadow: 0 0 6px #14b8a6; }
    .step.active { background: #0d9488; color: #fff; box-shadow: 0 0 14px rgba(20,184,166,0.4); }
    .step.active .led { background: #5eead4; box-shadow: 0 0 8px #5eead4; }
    .step.warn { background: #92400e; color: #fef3c7; }
    .step.warn .led { background: #fbbf24; box-shadow: 0 0 8px #fbbf24; }
    .step.blocked { background: #991b1b; color: #fee2e2; box-shadow: 0 0 14px rgba(239,68,68,0.55); }
    .step.blocked .led { background: #ff3b3b; box-shadow: 0 0 8px #ff3b3b; }
    .step-arrow { color: #334155; font-weight: 900; font-size: 12px; }
    .step-arrow.lit { color: #2dd4bf; }
    .tabs { display: flex; gap: 6px; padding: 0 24px; background: var(--card-bg); border-bottom: 1px solid var(--border); }
    .tab-btn { border: none; background: transparent; padding: 12px 16px; font-size: 13px; font-weight: 600; color: var(--muted); cursor: pointer; border-bottom: 2px solid transparent; border-radius: 0; }
    .tab-btn.active { color: #0d9488; border-bottom-color: #0d9488; }
    .tab-panel { display: none; padding: 20px 24px 24px; flex: 1; }
    .tab-panel.active { display: flex; flex-direction: column; }
    .banner { padding: 10px 24px; background: var(--warn-bg); color: var(--warn); font-size: 13px; font-weight: 600; display: none; }
    .toast { padding: 9px 24px; background: var(--teal-soft); color: var(--teal); font-size: 13px; font-weight: 600; display: none; }
    .mission-grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 18px; align-items: stretch; flex: 1; }
    .step-box { border: 1px solid var(--border); border-radius: 14px; padding: 18px; background: var(--card-bg); box-shadow: var(--shadow); margin-bottom: 16px; }
    .step-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: #0d9488; font-weight: 700; margin-bottom: 12px; }
    .bridge-pair { display: grid; grid-template-columns: 1fr 84px 1fr; gap: 8px; align-items: center; }
    .env-card { border: 1px solid var(--border); border-radius: 12px; padding: 12px; background: var(--bg); }
    .pulse-bridge { display: flex; flex-direction: column; align-items: center; justify-content: center; }
    @keyframes flowDash { to { stroke-dashoffset: -28; } }
    .pulse-line { stroke-dasharray: 6 8; animation: flowDash 1.2s linear infinite; }
    .field { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--muted); font-weight: 600; }
    .field select, .field input[type="text"] { padding: 9px 11px; border: 1px solid var(--border); border-radius: 10px; background: var(--card-bg); color: var(--text); font-size: 13px; width: 100%; outline: none; transition: border-color 0.15s ease, box-shadow 0.15s ease; }
    .field select:focus, .field input[type="text"]:focus { border-color: #0d9488; box-shadow: 0 0 0 3px rgba(13,148,136,0.15); }
    .actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 14px; }
    button { border: 1px solid var(--border); background: var(--card-bg); color: var(--text); padding: 9px 16px; border-radius: 10px; font-size: 13px; font-weight: 600; cursor: pointer; transition: transform 0.1s ease, background 0.15s ease, box-shadow 0.15s ease; }
    button:hover { opacity: 0.92; }
    button:active { transform: scale(0.98); }
    button.primary { background: linear-gradient(135deg, #0d9488 0%, #0f766e 100%); color: #fff; border: none; box-shadow: 0 4px 12px rgba(13,148,136,0.28); }
    button.danger { color: #ef4444; border-color: rgba(239,68,68,0.25); background: rgba(239,68,68,0.05); }
    .console-panel { background: #0b1322; color: #e2e8f0; border: 1px solid rgba(255,255,255,0.07); border-radius: 14px; padding: 16px 18px; display: flex; flex-direction: column; justify-content: space-between; box-shadow: var(--shadow); }
    .console-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 8px; }
    .console-title { display: flex; align-items: center; gap: 8px; font-size: 12px; font-weight: 700; letter-spacing: 0.05em; color: #f8fafc; }
    .live-dot { width: 8px; height: 8px; border-radius: 50%; background: #22c55e; box-shadow: 0 0 8px #22c55e; }
    .live-tag { font-size: 10px; padding: 2px 8px; border-radius: 999px; background: rgba(34,197,94,0.16); color: #4ade80; border: 1px solid rgba(34,197,94,0.35); }
    .console-filter { background: #111c2e; border: 1px solid rgba(255,255,255,0.08); color: #e2e8f0; border-radius: 8px; padding: 5px 10px; font-size: 12px; width: 150px; outline: none; }
    .timeline { list-style: none; margin: 0; padding: 0; max-height: 225px; overflow-y: auto; font-family: Consolas, monospace; font-size: 12px; }
    .timeline li { display: grid; grid-template-columns: 62px 1fr; gap: 8px; padding: 5px 0; border-bottom: 1px dashed rgba(148,163,184,0.12); }
    .timeline .ts { color: #64748b; }
    .tag-ok { color: #34d399; font-weight: 700; }
    .tag-warn { color: #fbbf24; font-weight: 700; }
    .tag-info { color: #38bdf8; font-weight: 700; }
    .cp-json-box { margin-top: 12px; background: #060b14; border: 1px solid rgba(255,255,255,0.06); border-radius: 10px; padding: 12px 14px; font-family: Consolas, monospace; font-size: 11.5px; color: #93c5fd; }
    .cp-json-title { font-family: "Segoe UI", sans-serif; font-size: 11px; font-weight: 700; color: #94a3b8; margin-bottom: 6px; text-transform: uppercase; letter-spacing: 0.05em; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
    th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); }
    th { font-size: 11px; text-transform: uppercase; color: var(--muted); }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; }
    .pill-ok { background: var(--teal-soft); color: var(--teal); }
    .pill-warn { background: var(--warn-bg); color: var(--warn); }
    .pill-err { background: var(--err-bg); color: var(--err); }
    pre { background: #0b1322; color: #e2e8f0; padding: 14px; border-radius: 10px; font-size: 12px; overflow-x: auto; margin-top: 12px; display: none; }
    @media (max-width: 920px) { .mission-grid, .bridge-pair { grid-template-columns: 1fr; } .pulse-bridge { display: none; } }
  </style>
</head>
<body>
  <div class="container">
    <div class="shell">
      <div class="topbar">
        <div class="brand">
          <div class="brand-logo-wrap">
            <img class="brand-logo" src="/assets/logo.jpg" alt="Logo" />
          </div>
          <div>
            <h1>CONTINUUM / CONTROL CENTER</h1>
            <div class="subtitle">Automatic workstate continuity between AI agents without losing context</div>
          </div>
        </div>
        <div class="top-right">
          <button class="theme-btn" id="theme-toggle" onclick="toggleTheme()" title="Toggle Light/Dark theme">&#9788; / &#9790;</button>
          <span class="badge" id="bridge-state">LOADING...</span>
        </div>
      </div>

      <div class="stepper" id="state-stepper">
        <span class="step" data-st="RUNNING" title="Agent active"><span class="led"></span>1. Active</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="LIMIT_REACHED" title="Limit or stop detected"><span class="led"></span>2. Stop/Limit</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="QUIESCING" title="Locking source writes"><span class="led"></span>3. Lock</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="SNAPSHOTTING" title="Saving state and files"><span class="led"></span>4. Snapshot</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="VALIDATING" title="Checking security and hashes"><span class="led"></span>5. Validate</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="HANDOFF_READY" title="Ready for approval"><span class="led"></span>6. Ready</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="TARGET_STARTING" title="Starting target agent"><span class="led"></span>7. Target Start</span>
        <span class="step-arrow">&rarr;</span>
        <span class="step" data-st="TARGET_VERIFIED" title="Takeover verified"><span class="led"></span>8. Verified</span>
      </div>

      <div class="banner" id="ux-warning"></div>
      <div class="toast" id="toast-msg"></div>

      <div class="tabs">
        <button class="tab-btn active" onclick="switchTab('tab-main', this)">Launch &amp; Transfer</button>
        <button class="tab-btn" onclick="switchTab('tab-advanced', this)">Project, Providers &amp; History</button>
      </div>

      <!-- TAB 1: ENVIRONMENT -> ENVIRONMENT + WORKSTATE + LIVE CONSOLE -->
      <div class="tab-panel active" id="tab-main">
        <div class="mission-grid">
          <!-- LEFT COLUMN -->
          <div>
            <div class="step-box">
              <div class="step-title">1. Current Environment &rarr; Target Environment</div>
              <div class="bridge-pair">
                <div class="env-card">
                  <label class="field">
                    Current Environment / Chat
                    <select id="cfg-source" onchange="saveModelConfig()"></select>
                  </label>
                  <label style="font-size:12px;color:var(--text);display:flex;align-items:center;gap:6px;margin-top:8px;">
                    <input id="cfg-pick-conv" type="checkbox" onchange="onPickConvToggle()" /> Pick conversation
                  </label>
                  <div id="source-conv-wrap" style="display:none;margin-top:6px;gap:6px;align-items:center;">
                    <select id="cfg-source-conv" style="padding:6px 8px;border:1px solid var(--border);border-radius:7px;background:var(--input-bg);color:var(--text);font-size:12px;width:100%;"></select>
                    <button type="button" onclick="loadConversations()" title="Refresh list" style="padding:6px 9px;font-size:12px;">&#8635;</button>
                  </div>
                </div>
                <div class="pulse-bridge" title="Operational continuity active">
                  <svg width="86" height="28" viewBox="0 0 86 28" fill="none">
                    <defs>
                      <linearGradient id="bridgeGrad" x1="0" y1="0" x2="86" y2="0" gradientUnits="userSpaceOnUse">
                        <stop offset="0%" stop-color="#38bdf8"/>
                        <stop offset="55%" stop-color="#f59e0b"/>
                        <stop offset="100%" stop-color="#a855f7"/>
                      </linearGradient>
                    </defs>
                    <path d="M6 14 H76" stroke="url(#bridgeGrad)" stroke-width="3" stroke-linecap="round" opacity="0.35"/>
                    <path class="pulse-line" d="M6 14 H76" stroke="url(#bridgeGrad)" stroke-width="3" stroke-linecap="round"/>
                    <circle cx="6" cy="14" r="4" fill="#38bdf8"/>
                    <path d="M72 8 L80 14 L72 20" stroke="#a855f7" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
                  </svg>
                </div>
                <div class="env-card">
                  <label class="field">
                    Target Environment
                    <select id="cfg-target" onchange="saveModelConfig()"></select>
                  </label>
                  <label style="font-size:12px;color:var(--text);display:flex;align-items:center;gap:6px;margin-top:8px;">
                    <input id="cfg-new-conv" type="checkbox" onchange="onNewConvToggle()" /> Start in a new conversation
                  </label>
                </div>
              </div>
            </div>

            <div class="step-box" style="margin-bottom:0">
              <div class="step-title">2. Detected Workstate &amp; Transfer</div>
              <div style="font-size:13px;line-height:1.85;margin-bottom:10px;">
                <div><strong>Active project:</strong> <span id="proj-name">—</span> (<span id="ws-branch">—</span>) &mdash; <span id="ws-path" style="color:var(--muted);font-size:12px;">—</span></div>
                <div><strong>Modified files:</strong> <span id="ws-modified">0</span> | <strong>Workspace lock:</strong> <span id="ws-lock">none</span> | <strong>Last checkpoint:</strong> <span id="cp-id">None</span></div>
                <div><strong>Auto-failover:</strong> <span id="failover-label">Enabled</span> (<a href="#" onclick="toggleFailover();return false;" style="color:#14b8a6;">toggle</a>) | <strong>Auto-watch:</strong> <span id="watch-label">Off</span> (<a href="#" onclick="toggleWatch();return false;" style="color:#14b8a6;">toggle</a>)</div>
              </div>
              <div id="pending-preview-wrap" style="display:none;margin:10px 0;padding:10px 12px;border-radius:10px;background:var(--warn-bg);border:1px solid rgba(245,158,11,0.35);">
                <div style="font-size:11px;font-weight:700;text-transform:uppercase;color:var(--warn);margin-bottom:6px;">Preview: Context to be sent to target</div>
                <pre id="pending-preview-text" style="display:block;margin:0;max-height:140px;overflow-y:auto;font-size:11px;"></pre>
              </div>
              <div class="actions">
                <button class="primary" id="btn-transfer" onclick="transferWorkstate()">&#8644; Transfer workstate now</button>
                <button id="btn-approve" onclick="approveHandoff()" style="display:none;">&#10003; Approve handoff</button>
                <button id="btn-copy-prompt" onclick="copyHandoffPrompt()" style="display:none;">&#128203; Copy Handoff Prompt</button>
                <button onclick="suspendBridge()" class="danger" style="margin-left:auto;">Suspend</button>
              </div>
              <div id="web-links-wrap" style="display:none;margin-top:10px;font-size:12px;color:var(--muted);">
                Open web chat &amp; paste (<code>Ctrl+V</code>):
                <a href="https://chat.deepseek.com" target="_blank" style="color:#14b8a6;margin-left:6px;">DeepSeek</a> &middot;
                <a href="https://chatgpt.com" target="_blank" style="color:#14b8a6;">ChatGPT</a> &middot;
                <a href="https://claude.ai" target="_blank" style="color:#14b8a6;">Claude</a> &middot;
                <a href="https://gemini.google.com" target="_blank" style="color:#14b8a6;">Gemini</a>
              </div>
            </div>
          </div>

          <!-- RIGHT COLUMN: LIVE CONSOLE + JSON CHECKPOINT STATUS -->
          <div class="console-panel">
            <div>
              <div class="console-head">
                <div class="console-title">
                  <span class="live-dot"></span>
                  <span>LIVE CONSOLE</span>
                  <span class="live-tag">LIVE STREAMING</span>
                </div>
                <input class="console-filter" id="console-filter" type="text" placeholder="Filter logs..." oninput="renderConsole()" />
              </div>
              <ul class="timeline" id="timeline"></ul>
            </div>
            <div class="cp-json-box">
              <div class="cp-json-title">JSON Checkpoint Status</div>
              <div id="cp-json-status" style="white-space:pre-wrap;">{
  "status": "ready",
  "checkpoint_id": null,
  "integrity": "pending"
}</div>
            </div>
          </div>
        </div>
      </div>

      <!-- TAB 2: PROJECT, PROVIDERS & HISTORY -->
      <div class="tab-panel" id="tab-advanced">
        <div class="step-box">
          <div class="step-title">Auto-Discovered Project &amp; Approval</div>
          <label class="field" style="margin-bottom:10px;">
            Local project (auto-discovered on your machine)
            <select id="cfg-workspace-select" onchange="onWorkspaceSelect()"></select>
          </label>
          <label class="field" id="custom-ws-wrap" style="margin-bottom:10px;display:none;">
            Custom path
            <input id="cfg-workspace" type="text" placeholder="e.g. C:\Users\User\Desktop\my-project" />
          </label>
          <div class="actions" style="margin-top:0">
            <label style="font-size:13px;display:flex;align-items:center;gap:6px;">
              <input id="cfg-auto" type="checkbox" /> Auto-approve handoffs without confirmation
            </label>
            <button class="primary" onclick="saveModelConfig()" style="margin-left:auto;">Save settings</button>
          </div>
        </div>

        <div class="step-box">
          <div class="step-title">Real Provider &amp; Model Status</div>
          <table>
            <thead><tr><th>Provider / Model</th><th>Status</th><th>Details</th></tr></thead>
            <tbody id="providers-table"></tbody>
          </table>
        </div>

        <div class="step-box">
          <div class="step-title">Checkpoint History &amp; Diagnostics</div>
          <div class="actions" style="margin-top:0;margin-bottom:10px;">
            <button onclick="showDiagnostics()">System diagnostics</button>
            <button onclick="downloadAudit()">Download audit.json</button>
          </div>
          <table>
            <thead><tr><th>ID</th><th>Handoff</th><th>Date</th><th>Actions</th></tr></thead>
            <tbody id="checkpoints-table"></tbody>
          </table>
          <pre id="inspector"></pre>
        </div>
      </div>
    </div>
  </div>

  <script>
    let currentFailover = true;
    let currentWatching = false;
    let cachedEvents = [];

    function toggleTheme() {
      const dark = document.body.classList.toggle('dark');
      localStorage.setItem('bridge_theme', dark ? 'dark' : 'light');
    }
    if (localStorage.getItem('bridge_theme') === 'dark') {
      document.body.classList.add('dark');
    }

    function renderConsole() {
      const q = (document.getElementById('console-filter').value || '').toLowerCase();
      const tl = document.getElementById('timeline');
      tl.innerHTML = '';
      const filtered = cachedEvents.filter(e => !q || `${e.event_type} ${e.message}`.toLowerCase().includes(q));
      if (!filtered.length) {
        tl.innerHTML = '<li style="grid-template-columns:1fr;color:#64748b">[INFO] Waiting for events. Click "Transfer workstate now" to start.</li>';
        return;
      }
      for (const e of filtered.slice().reverse()) {
        const li = document.createElement('li');
        const timePart = (e.timestamp || '').split('T')[1]?.slice(0, 8) || '';
        const isWarn = /block|fail|warn|limit|suspend/i.test(e.event_type);
        const isOk = /complete|approve|verify|config/i.test(e.event_type);
        const tag = isWarn ? '<span class="tag-warn">[WARN]</span>' : (isOk ? '<span class="tag-ok">[OK]</span>' : '<span class="tag-info">[INFO]</span>');
        li.innerHTML = `<span class="ts">${timePart}</span><span>${tag} ${e.event_type}: ${e.message}</span>`;
        tl.appendChild(li);
      }
    }

    function switchTab(tabId, btn) {
      document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.getElementById(tabId).classList.add('active');
      btn.classList.add('active');
    }

    function showToast(msg) {
      const el = document.getElementById('toast-msg');
      el.textContent = msg;
      el.style.display = 'block';
      setTimeout(() => { el.style.display = 'none'; }, 3500);
    }

    async function loadModels() {
      const [res, wsRes] = await Promise.all([fetch('/api/models'), fetch('/api/workspaces')]);
      const data = await res.json();
      const wsData = await wsRes.json();
      const srcSel = document.getElementById('cfg-source');
      const tgtSel = document.getElementById('cfg-target');
      const wsSel = document.getElementById('cfg-workspace-select');
      const tbody = document.getElementById('providers-table');
      srcSel.innerHTML = '';
      tgtSel.innerHTML = '';
      wsSel.innerHTML = '';
      tbody.innerHTML = '';
      for (const w of (wsData.workspaces || [])) {
        wsSel.add(new Option(`${w.name} (${w.path})`, w.path));
      }
      wsSel.add(new Option('Custom path...', '__custom__'));
      for (const p of data.providers) {
        if (!p.target_only) {
          srcSel.add(new Option(p.label, p.id));
        }
        tgtSel.add(new Option(p.label, p.id));
        const tr = document.createElement('tr');
        const h = p.health || {};
        const ok = h.available && h.authenticated === true;
        const badgeCls = ok ? 'pill-ok' : (h.available ? 'pill-warn' : 'pill-err');
        const statusTxt = ok ? `READY (${h.mode || 'ok'})` : (h.mode || 'check auth');
        tr.innerHTML = `<td><strong>${p.label}</strong></td><td><span class="pill ${badgeCls}">${statusTxt}</span></td><td style="font-size:12px;color:var(--muted)">${h.message || ''}</td>`;
        tbody.appendChild(tr);
      }
      if (data.config) {
        srcSel.value = data.config.source_provider;
        tgtSel.value = data.config.target_provider;
        document.getElementById('cfg-new-conv').checked = data.config.target_provider === 'antigravity-conv';
        document.getElementById('cfg-auto').checked = !!data.config.auto_approve;
        if (data.config.workspace_path) {
          document.getElementById('cfg-workspace').value = data.config.workspace_path;
          wsSel.value = data.config.workspace_path;
        }
      }
    }

    async function onNewConvToggle() {
      const checked = document.getElementById('cfg-new-conv').checked;
      const tgtSel = document.getElementById('cfg-target');
      if (checked) {
        tgtSel.value = 'antigravity-conv';
      } else if (tgtSel.value === 'antigravity-conv') {
        tgtSel.value = 'antigravity';
      }
      await saveModelConfig();
    }

    async function onPickConvToggle() {
      const checked = document.getElementById('cfg-pick-conv').checked;
      const wrap = document.getElementById('source-conv-wrap');
      wrap.style.display = checked ? 'flex' : 'none';
      if (checked) {
        await loadConversations();
      }
    }

    async function loadConversations() {
      const sel = document.getElementById('cfg-source-conv');
      sel.innerHTML = '<option value="">Loading...</option>';
      try {
        const res = await fetch('/api/conversations');
        const data = await res.json();
        sel.innerHTML = '';
        const items = data.conversations || [];
        if (!items.length) {
          sel.add(new Option('No conversations found', ''));
          return;
        }
        for (const c of items) {
          sel.add(new Option(`${c.title} (${c.id.slice(0, 8)})`, c.id));
        }
      } catch (e) {
        sel.innerHTML = '<option value="">Failed to load</option>';
      }
    }

    function onWorkspaceSelect() {
      const val = document.getElementById('cfg-workspace-select').value;
      const wrap = document.getElementById('custom-ws-wrap');
      if (val === '__custom__') {
        wrap.style.display = 'flex';
      } else {
        wrap.style.display = 'none';
        document.getElementById('cfg-workspace').value = val;
      }
    }

    async function saveModelConfig() {
      const res = await fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_provider: document.getElementById('cfg-source').value,
          target_provider: document.getElementById('cfg-target').value,
          auto_approve: document.getElementById('cfg-auto').checked,
          workspace_path: document.getElementById('cfg-workspace').value.trim() || null
        })
      });
      if (!res.ok) {
        const err = await res.json();
        showToast('Error: ' + (err.detail || 'invalid configuration'));
        return;
      }
      showToast('Configuration saved.');
      await refresh();
    }

    async function transferWorkstate() {
      const pickConv = document.getElementById('cfg-pick-conv').checked;
      const chosenConv = pickConv ? document.getElementById('cfg-source-conv').value : null;
      const res = await fetch('/api/handoff/trigger', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          reason: 'manual_stop',
          auto_approve: document.getElementById('cfg-auto').checked,
          source_session_id: chosenConv || null
        })
      });
      const data = await res.json();
      if (!res.ok) {
        showToast('Error: ' + (data.detail || 'Unable to transfer workstate'));
      } else if (data.awaiting_approval) {
        showToast(`Checkpoint ${data.checkpoint_id} ready: click "Approve handoff".`);
      } else {
        showToast(`Workstate transferred (${data.checkpoint_id}).`);
      }
      await refresh();
    }

    async function refresh() {
      const [statusRes, eventsRes, cpsRes] = await Promise.all([
        fetch('/api/status'),
        fetch('/api/events?limit=25'),
        fetch('/api/checkpoints')
      ]);
      const st = await statusRes.json();
      const evs = await eventsRes.json();
      const cps = await cpsRes.json();

      currentFailover = !!st.failover_enabled;
      currentWatching = !!st.watching;
      document.getElementById('failover-label').textContent = currentFailover ? 'Enabled' : 'Disabled';
      document.getElementById('watch-label').textContent = currentWatching ? 'On' : 'Off';
      document.getElementById('bridge-state').textContent = st.state;

      const prevWrap = document.getElementById('pending-preview-wrap');
      if (st.pending_context_preview) {
        prevWrap.style.display = 'block';
        document.getElementById('pending-preview-text').textContent = st.pending_context_preview;
      } else {
        prevWrap.style.display = 'none';
      }

      const stepEls = Array.from(document.querySelectorAll('#state-stepper .step'));
      const arrowEls = Array.from(document.querySelectorAll('#state-stepper .step-arrow'));
      const order = stepEls.map(el => el.dataset.st);
      const activeIdx = order.indexOf(st.state);
      stepEls.forEach((el, idx) => {
        el.classList.remove('done', 'active', 'warn', 'blocked');
        if (st.state === 'BLOCKED' || st.state === 'PAUSED') {
          if (idx === 0) el.classList.add('done');
          if (el.dataset.st === 'VALIDATING' && st.state === 'BLOCKED') el.classList.add('blocked');
          if (el.dataset.st === 'RUNNING' && st.state === 'PAUSED') el.classList.add('warn');
        } else if (activeIdx >= 0) {
          if (idx < activeIdx) el.classList.add('done');
          else if (idx === activeIdx) el.classList.add(st.state === 'HANDOFF_READY' && st.pending_approval_checkpoint ? 'warn' : 'active');
        }
      });
      arrowEls.forEach((arr, idx) => arr.classList.toggle('lit', activeIdx > idx));

      document.getElementById('proj-name').textContent = st.project_id;
      document.getElementById('ws-path').textContent = st.workspace.path;
      document.getElementById('ws-branch').textContent = st.workspace.branch;
      document.getElementById('ws-modified').textContent = (st.workspace.modified_files || []).length;
      document.getElementById('ws-lock').textContent = st.workspace.lock_owner || 'none';
      document.getElementById('cp-id').textContent = st.last_checkpoint_id || 'None';
      document.getElementById('cfg-new-conv').checked = st.target_provider === 'antigravity-conv';
      if (!document.getElementById('cfg-workspace').value && st.workspace.path) {
        document.getElementById('cfg-workspace').value = st.workspace.path;
      }

      const btnApprove = document.getElementById('btn-approve');
      btnApprove.style.display = st.pending_approval_checkpoint ? 'inline-block' : 'none';
      if (st.pending_approval_checkpoint) btnApprove.classList.add('primary');

      const btnCopy = document.getElementById('btn-copy-prompt');
      const webLinks = document.getElementById('web-links-wrap');
      const hasCp = !!st.last_checkpoint_id;
      btnCopy.style.display = hasCp ? 'inline-block' : 'none';
      webLinks.style.display = (hasCp && st.target_provider === 'web-chat') ? 'block' : 'none';

      const tgtAgent = st.agents[st.target_provider] || {};
      const warnings = [];
      if (tgtAgent.authenticated !== true) warnings.push(`Target (${st.target_provider}) not yet authenticated: will run in simulated fallback.`);
      if (st.pending_approval_checkpoint) warnings.push(`Checkpoint ${st.pending_approval_checkpoint} ready: click "Approve handoff" to continue.`);
      const banner = document.getElementById('ux-warning');
      banner.style.display = warnings.length ? 'block' : 'none';
      banner.textContent = warnings.join(' ');

      cachedEvents = evs.events || [];
      renderConsole();

      const cpStatusEl = document.getElementById('cp-json-status');
      cpStatusEl.textContent = JSON.stringify({
        status: st.state,
        checkpoint_id: st.last_checkpoint_id || null,
        integrity: st.last_checkpoint_id ? 'sha256_verified' : 'pending',
        branch: st.workspace?.branch || 'unknown',
        modified_files: (st.workspace?.modified_files || []).length,
        target: st.target_provider
      }, null, 2);

      const cpBody = document.getElementById('checkpoints-table');
      cpBody.innerHTML = '';
      for (const c of (cps.checkpoints || [])) {
        const tr = document.createElement('tr');
        tr.innerHTML = `<td><strong>${c.checkpoint_id}</strong></td><td>${c.source} &rarr; ${c.target}</td><td>${(c.created_at || '').slice(0, 19).replace('T', ' ')}</td><td><button onclick="inspectById('${c.checkpoint_id}')">Details</button> <button onclick="resumeCheckpoint('${c.checkpoint_id}')">Resume</button></td>`;
        cpBody.appendChild(tr);
      }
    }

    async function approveHandoff() {
      await fetch('/api/handoff/approve', { method: 'POST' });
      showToast('Handoff approved!');
      await refresh();
    }

    async function copyHandoffPrompt() {
      const st = await (await fetch('/api/status')).json();
      if (!st.last_checkpoint_id) {
        showToast('No checkpoint available yet.');
        return;
      }
      const data = await (await fetch(`/api/checkpoints/${st.last_checkpoint_id}/prompt`)).json();
      await navigator.clipboard.writeText(data.prompt || '');
      showToast(`Handoff prompt (${st.last_checkpoint_id}) copied to clipboard!`);
    }

    async function toggleFailover() {
      await fetch('/api/control/failover', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !currentFailover })
      });
      await refresh();
    }

    async function toggleWatch() {
      await fetch('/api/control/watch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !currentWatching })
      });
      showToast(!currentWatching ? 'Auto-watch enabled.' : 'Auto-watch stopped.');
      await refresh();
    }

    async function suspendBridge() {
      await fetch('/api/control/suspend', { method: 'POST' });
      showToast('Continuum suspended.');
      await refresh();
    }

    async function inspectById(cpId) {
      const data = await (await fetch(`/api/checkpoints/${cpId}`)).json();
      const pre = document.getElementById('inspector');
      pre.style.display = 'block';
      pre.textContent = JSON.stringify(data, null, 2);
    }

    async function showDiagnostics() {
      const data = await (await fetch('/api/diagnostics')).json();
      const pre = document.getElementById('inspector');
      pre.style.display = 'block';
      pre.textContent = JSON.stringify(data, null, 2);
    }

    async function resumeCheckpoint(cpId) {
      await fetch(`/api/checkpoints/${cpId}/resume`, { method: 'POST' });
      showToast(`Resumed from ${cpId}.`);
      await refresh();
    }

    async function downloadAudit() {
      const data = await (await fetch('/api/audit/export')).json();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'bridge_audit.json';
      a.click();
    }

    loadModels().then(refresh);
    const evtSource = new EventSource('/api/events/stream');
    evtSource.onmessage = () => refresh();
  </script>
</body>
</html>
"""


def create_app(supervisor: Supervisor) -> FastAPI:
    app = FastAPI(title="Continuum", version="1.0.0")
    event_queues: list[asyncio.Queue[str]] = []

    def _on_event(ev: Any) -> None:
        payload = ev.model_dump_json()
        for q in list(event_queues):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                pass

    supervisor.subscribe(_on_event)

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(DASHBOARD_HTML)

    @app.get("/assets/logo.jpg")
    @app.get("/favicon.ico")
    def get_logo() -> FileResponse:
        meipass = getattr(sys, "_MEIPASS", None)
        candidates = [
            Path(meipass) / "assets" / "logo.jpg" if meipass else None,
            Path(__file__).resolve().parents[2] / "assets" / "logo.jpg",
        ]
        logo_path = next((p for p in candidates if p and p.is_file()), None)
        if not logo_path:
            raise HTTPException(status_code=404, detail="Logo not found")
        return FileResponse(logo_path, media_type="image/jpeg")

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        st = supervisor.get_status()
        st["config"] = load_config(supervisor.store.base_dir).model_dump()
        return st

    @app.get("/api/models")
    def get_models() -> dict[str, Any]:
        cfg = load_config(supervisor.store.base_dir)
        providers = list_available_providers(cfg.ollama_url)
        for p in providers:
            try:
                adapter = build_adapter(p["id"], supervisor.ctx.workspace_path, config=cfg)
                p["health"] = adapter.health().model_dump()  # type: ignore[assignment]
            except Exception as exc:
                p["health"] = {"available": False, "authenticated": None, "mode": "error", "message": str(exc)}  # type: ignore[assignment]
        return {
            "providers": providers,
            "config": cfg.model_dump(),
        }

    @app.get("/api/workspaces")
    def get_workspaces() -> dict[str, Any]:
        return {"workspaces": discover_local_workspaces(supervisor.ctx.workspace_path)}

    @app.get("/api/conversations")
    def get_conversations() -> dict[str, Any]:
        convs: list[dict[str, str]] = []
        ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
        csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
        if ls_addr and csrf:
            try:
                req = urllib.request.Request(
                    f"http://{ls_addr}/product.v1.ConversationService/ListConversations",
                    data=json.dumps({"pageSize": 20, "includeArchived": False}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Connect-Protocol-Version": "1",
                        "x-antigravity-csrf-token": csrf,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                for c in data.get("conversations", []):
                    ann = c.get("annotations") or {}
                    st = c.get("state") or {}
                    title = ann.get("title") or st.get("summary") or c.get("id", "Conversazione")
                    convs.append({"id": str(c.get("id", "")), "title": str(title), "source": "antigravity"})
            except Exception:
                pass

        src = supervisor.adapters.get(supervisor.ctx.source_provider)
        if src:
            try:
                for sid in src.discover(str(supervisor.ctx.workspace_path)):
                    if not any(x["id"] == sid for x in convs):
                        convs.append({"id": sid, "title": f"{supervisor.ctx.source_provider}: {sid}", "source": supervisor.ctx.source_provider})
            except Exception:
                pass
        return {"conversations": convs}

    @app.post("/api/config")
    def update_config(req: ConfigUpdateRequest) -> dict[str, Any]:
        ws_path = Path(req.workspace_path).resolve() if req.workspace_path else supervisor.ctx.workspace_path
        if req.workspace_path and not ws_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Workspace directory not found: {req.workspace_path}")
        cfg = BridgeConfig(
            source_provider=req.source_provider,
            target_provider=req.target_provider,
            credit_limit=req.credit_limit,
            max_tokens=req.max_tokens,
            auto_approve=req.auto_approve,
            workspace_path=str(ws_path),
        )
        save_config(supervisor.store.base_dir, cfg)
        new_adapters = {
            req.source_provider: build_adapter(
                req.source_provider,
                ws_path,
                session_id=supervisor.ctx.source_session_id,
                config=cfg,
            ),
            req.target_provider: build_adapter(
                req.target_provider,
                ws_path,
                config=cfg,
            ),
        }
        supervisor.reconfigure(
            source_provider=req.source_provider,
            target_provider=req.target_provider,
            adapters=new_adapters,
            workspace_path=ws_path,
        )
        return {"status": "ok", "config": cfg.model_dump()}

    @app.get("/api/diagnostics")
    def get_diagnostics() -> dict[str, Any]:
        return run_diagnostics()

    @app.get("/api/checkpoints")
    def list_checkpoints() -> dict[str, Any]:
        return {"checkpoints": supervisor.store.list_checkpoints()}

    @app.get("/api/checkpoints/{checkpoint_id}")
    def get_checkpoint(checkpoint_id: str) -> dict[str, Any]:
        manifest = supervisor.store.load_manifest(checkpoint_id)
        if not manifest:
            raise HTTPException(status_code=404, detail="Checkpoint not found")
        return manifest.model_dump()

    @app.get("/api/checkpoints/{checkpoint_id}/prompt")
    def get_checkpoint_prompt(checkpoint_id: str) -> dict[str, str]:
        manifest = supervisor.store.load_manifest(checkpoint_id)
        if not manifest:
            raise HTTPException(status_code=404, detail="Checkpoint not found")
        return {
            "checkpoint_id": checkpoint_id,
            "prompt": supervisor.compiler.compile_handoff_context(manifest),
        }

    @app.post("/api/checkpoints/{checkpoint_id}/resume")
    def resume_checkpoint(checkpoint_id: str) -> dict[str, Any]:
        res = supervisor.resume_from_checkpoint(checkpoint_id)
        if res.error and not res.target_session_id:
            raise HTTPException(status_code=400, detail=res.error)
        return {
            "checkpoint_id": res.checkpoint_id,
            "state": res.state.value,
            "target_session_id": res.target_session_id,
            "latency_ms": round(res.latency_ms, 2),
        }

    @app.get("/api/events")
    def get_events(limit: int = 100) -> dict[str, Any]:
        events = supervisor.store.list_events(limit=limit)
        return {"events": [e.model_dump() for e in events]}

    @app.get("/api/events/stream")
    async def stream_events() -> StreamingResponse:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        event_queues.append(q)

        async def generator():
            try:
                yield "data: {\"event_type\": \"connected\"}\n\n"
                while True:
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {msg}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                if q in event_queues:
                    event_queues.remove(q)

        return StreamingResponse(generator(), media_type="text/event-stream")

    @app.get("/api/audit/export")
    def export_audit() -> JSONResponse:
        events = supervisor.store.list_events(limit=1000)
        checkpoints = supervisor.store.list_checkpoints()
        return JSONResponse(
            content={
                "project_id": supervisor.ctx.project_id,
                "checkpoints": checkpoints,
                "events": [e.model_dump() for e in events],
            }
        )

    @app.post("/api/handoff/trigger")
    def trigger_handoff(req: TriggerRequest) -> dict[str, Any]:
        if req.source_session_id:
            supervisor.ctx.source_session_id = req.source_session_id
            src = supervisor.adapters.get(supervisor.ctx.source_provider)
            if src and hasattr(src, "sessions") and req.source_session_id not in src.sessions:  # type: ignore[attr-defined]
                from continuum.adapters.mock_adapter import MockSessionState
                src.register_session(  # type: ignore[attr-defined]
                    MockSessionState(
                        session_id=req.source_session_id,
                        workspace_path=str(supervisor.ctx.workspace_path),
                    )
                )
        res = supervisor.handle_interrupt(req.reason, auto_approve=req.auto_approve)
        return {
            "checkpoint_id": res.checkpoint_id,
            "state": res.state.value,
            "awaiting_approval": res.awaiting_approval,
            "target_session_id": res.target_session_id,
            "error": res.error,
            "latency_ms": round(res.latency_ms, 2),
        }

    @app.post("/api/task/run")
    def run_task_and_handoff(req: RunTaskRequest) -> dict[str, Any]:
        src = supervisor.adapters.get(supervisor.ctx.source_provider)
        if src and hasattr(src, "sessions") and supervisor.ctx.source_session_id in src.sessions:  # type: ignore[attr-defined]
            sess = src.sessions[supervisor.ctx.source_session_id]  # type: ignore[attr-defined]
            sess.goal = req.goal
            sess.pending = [req.goal]
        res = supervisor.handle_interrupt(InterruptReason.MANUAL_STOP, auto_approve=req.auto_approve)
        target_output = ""
        tgt = supervisor.adapters.get(supervisor.ctx.target_provider)
        if res.target_session_id and tgt and hasattr(tgt, "get_response"):
            target_output = tgt.get_response(res.target_session_id)  # type: ignore[attr-defined]
        return {
            "checkpoint_id": res.checkpoint_id,
            "state": res.state.value,
            "awaiting_approval": res.awaiting_approval,
            "target_session_id": res.target_session_id,
            "target_output": target_output,
            "error": res.error,
        }

    @app.post("/api/handoff/approve")
    def approve_handoff(checkpoint_id: str | None = None) -> dict[str, Any]:
        res = supervisor.approve_handoff(checkpoint_id)
        return {
            "checkpoint_id": res.checkpoint_id,
            "state": res.state.value,
            "target_session_id": res.target_session_id,
            "error": res.error,
            "latency_ms": round(res.latency_ms, 2),
        }

    @app.post("/api/control/suspend")
    def suspend() -> dict[str, str]:
        st = supervisor.suspend()
        return {"state": st.value}

    @app.post("/api/control/failover")
    def toggle_failover(req: FailoverToggleRequest) -> dict[str, bool]:
        enabled = supervisor.set_failover(req.enabled)
        return {"failover_enabled": enabled}

    @app.post("/api/control/watch")
    def toggle_watch(req: FailoverToggleRequest) -> dict[str, bool]:
        watching = supervisor.start_watcher() if req.enabled else supervisor.stop_watcher()
        return {"watching": watching}

    return app
