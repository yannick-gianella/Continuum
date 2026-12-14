<p align="center">
  <img src="assets/logo.jpg" alt="Continuum Logo" width="132" />
</p>

<h1 align="center">Continuum</h1>

<p align="center">
  <strong>Automatic operational continuity between AI agents &mdash; a lightweight, local, vendor-independent desktop app.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/App-Desktop%20Window-0f766e.svg" alt="Desktop App" />
  <img src="https://img.shields.io/badge/License-MIT-green.svg" alt="License: MIT" />
</p>

---

**Continuum** is not another chat client and does not replace the tools you already use: it is a local desktop application for operational continuity. When the AI environment you are working in hits a quota limit, gets interrupted, or you want to switch models, Continuum automatically captures your **workstate** (Git repository, modified files, active session, tests, and artifacts), saves a **SHA-256** verified checkpoint, and transfers the work to the target environment without redoing completed steps.

<p align="center">
  <img src="assets/dashboard_preview.png" alt="Continuum Desktop App" width="900" />
</p>

> [!TIP]
> **100% local and secure:** no tokens, cookies, or API keys are ever included in checkpoints. Secrets are automatically redacted before saving and before compiling context for the target environment.

---

## Key Features

- **Lightweight Desktop App:** launches in a dedicated window (`launch_app.py` / `start_continuum.bat`) without browser tabs or address bars, or runs quietly in the Windows System Tray (`--tray`).
- **Environment &rarr; Environment Handoff:** select your current environment/chat (with live **Pick conversation** and local Codex/Claude session discovery) and your target environment (with **Start in a new conversation** option).
- **Web Chat Clipboard Handoff (`v1.1.0`):** transfer sanitized workstate prompts with one click (**Copy Handoff Prompt**) directly into **DeepSeek Web**, **ChatGPT**, **Claude**, or **Gemini** in your browser.
- **Auto-Watch &amp; Context Preview (`v1.1.0`):** optional background watcher that detects limits automatically, plus a live preview of the exact compiled context in **6. Ready** before you approve.
- **Automatic Workstate Capture:** no manual prompt box; automatically reads Git status, branch, modified files, workspace lock, and checkpoint metadata.
- **Live Console &amp; 8-Stage LED Stepper:** real-time LED pipeline (`1. Active → ... → 8. Verified`), animated pulse bridge, live SSE **Live Console** with log filtering, **JSON Checkpoint Status**, and **Light / Dark** theme toggle.
- **Auto-Discovered Local Projects:** scans local Git repositories (Desktop, Documents, current folder) and lists them ready to select.
- **Integrity &amp; Safety:** atomic SQLite checkpoints, **SHA-256** artifact verification, workspace write-lock protection, explicit approval gates for remote actions, and **Windows DPAPI** local encryption.

---

## Quick Start

### Option A — Windows Standalone Executable (No Python Required)
1. Download **`Continuum.exe`** from the latest [GitHub Release](https://github.com/yannick-gianella/Continuum/releases).
2. Double-click `Continuum.exe` to open the desktop app.

### Option B — Run from Source
1. **Requirements:** **Python 3.11+** and **Git**
   ```powershell
   pip install fastapi uvicorn pydantic pytest httpx
   ```
2. **Launch Continuum:**
   - **1-click on Windows:** double-click `start_continuum.bat`
   - **From terminal (opens dedicated desktop window):**
     ```powershell
     python launch_app.py
     ```
   - **In background via Windows System Tray:**
     ```powershell
     python launch_app.py --tray
     ```

---

## Architecture &amp; State Machine

```mermaid
flowchart LR
    SRC["Current Environment<br/>(Codex / Claude / Ollama / Antigravity)"] --> SUP["Supervisor + Policy<br/>State Machine &amp; Git Lock"]
    SUP --> CP["Checkpoint Store<br/>SQLite + Manifest v0.1 (SHA-256)"]
    SUP --> TGT["Target Environment<br/>(Antigravity / Ollama / Cloud API / Web Chat)"]
    SUP --> UI["Control Center App<br/>FastAPI + SSE (127.0.0.1:8765)"]
```

Continuum supports handoffs across **local models, CLI agents, cloud APIs, and browser Web Chats** (DeepSeek, ChatGPT, Claude, Gemini). Every handoff follows a deterministic, single-transition state machine:

`RUNNING` &rarr; `LIMIT_REACHED` &rarr; `QUIESCING` &rarr; `SNAPSHOTTING` &rarr; `VALIDATING` &rarr; `HANDOFF_READY` &rarr; `TARGET_STARTING` &rarr; `TARGET_VERIFIED` &rarr; `RUNNING`

---

## Supported Environments &amp; Providers

| Environment / Provider | Mode | Configuration |
| :--- | :--- | :--- |
| **Local Ollama** (`ollama/<model>`) | Local HTTP (`127.0.0.1:11434` / `OLLAMA_MODELS`) | No API key required |
| **OpenAI Codex** (`codex`) | CLI / App Server JSON-RPC + simulated fallback | `codex` in `PATH` (optional) |
| **Google Antigravity** (`antigravity`, `antigravity-conv`) | `agy` CLI / `ConversationService` | `agy` in `PATH` or Antigravity session |
| **Anthropic** (`claude-code`, `anthropic-api`) | `claude` CLI / Messages API | `ANTHROPIC_API_KEY` (optional) |
| **OpenAI** (`openai-api`) | Chat Completions API | `OPENAI_API_KEY` (optional) |
| **Google Gemini** (`gemini-api`) | Gemini `generateContent` API | `GEMINI_API_KEY` (optional) |
| **DeepSeek** (`deepseek-api`) | Chat Completions API | `DEEPSEEK_API_KEY` (optional) |
| **Mistral** (`mistral-api`) | Chat Completions API | `MISTRAL_API_KEY` (optional) |
| **Web Chat** (`web-chat`) | Clipboard Handoff (`Copy Handoff Prompt` + quick links) | Browser (`DeepSeek` / `ChatGPT` / `Claude` / `Gemini`) |

<details>
<summary><strong>CLI commands, automated tests &amp; standalone .exe build (click to expand)</strong></summary>

```powershell
# Environment & provider diagnostics
$env:PYTHONPATH="src"; python -m continuum.cli diagnostics

# Experiment: credit-limited source (X=2) -> local Qwen 7B on Ollama
$env:PYTHONPATH="src"; python -m continuum.cli experiment -x 2 --model qwen2.5:7b

# Reverse experiment: Qwen 7B hits 45-token limit -> new Antigravity conversation
$env:PYTHONPATH="src"; python -m continuum.cli reverse-experiment -t 45 --source-model qwen2.5:7b

# Run test suite
pytest -v

# Build standalone Windows executable (dist\Continuum.exe)
.\build_exe.ps1
```

</details>

---

## License
Distributed free under the [MIT](LICENSE) License.
