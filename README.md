# AgentHotkey

A small Autohotkey library that adds an `Agent()` command that allows you to ask a vision capable LLM to do some automation tasks for you in Autohotkey V1.1 syntax.

Mix fast, deterministic AutoHotkey steps (`Click`, `WinActivate`, `Send`, `Sleep`) with resilient vision-powered steps (`Agent(...)`) so your daily desktop automations survive UI redesigns and website updates.

```ahk
Agent_Config({on_error: "return"})
answer := Agent("Which window is active? Reply with only the application name.")
if (Agent_LastResult().ok)
    MsgBox, %answer%
```

For a multi-step workflow see `examples/whatsapp_calendar_demo.ahk`. Check the window, recipient and result before sending anything.

---

## Features

- **Drop-in `Agent()` function for AHK v1.1**: Install into your AutoHotkey `Lib` folder once and call `Agent("...")` from any script with **zero `#Include` lines**.
- **100% Standalone**: Ships with its own lightweight local vision-agent daemon (only **one** Python dependency: `httpx`).
- **Works with any OpenAI-compatible Vision LLM**: Point it at local `llama-server` (`--mmproj`), Ollama, LM Studio, vLLM, OpenAI, or OpenRouter.
- **Hybrid OCR + Visual Clicking**: Uses Windows 10/11 built-in OCR (`Windows.Media.Ocr`, zero extra installs) for labeled text elements (`e1`, `e2`, ...) **and** normalized `box_2d` visual coordinates for icon-only buttons or empty input fields (like *"press the typing area"*).
- **Lossless UTF-8 / International Text**: Handles Unicode characters (e.g., Turkish `Oğuz Bey`, `ğ`, `ş`, `İ`, `ö`, `ü`, `ç`) safely across Windows locales.
- **Action + Value Return**: Use `Agent(...)` both to perform UI actions and to extract clean strings back into AHK variables.
- **Safe-by-Default Approval Modes**: Auto-approves normal UI navigation (`ui` mode) while prompting via a native Windows `MsgBox` for high-risk actions (closing windows, unknown executables, destructive key combos like `Alt+F4`/`Delete`).
- **Auto-Starting Local Daemon**: Calling `Agent(...)` automatically starts the background daemon if it is not already running, or you can keep `run_daemon.bat` running for instant response.

---

## Architecture

```text
Your AHK v1.1 Script
  └─ Agent("Press the family groupchat")
       │  HTTP JSON (127.0.0.1:18765, auto-started on demand)
       ▼
AgentHotkey Local Daemon (agenthotkey/daemon.py)
  ├─ Vision + Tool Loop (agenthotkey/agent_engine.py)
  │    └─ OpenAI-compatible Vision LLM (/v1/chat/completions)
  └─ Windows Desktop Tools (agenthotkey/desktop_tools.py)
       ├─ DPI-aware Screenshot + Windows OCR (screen_capture.ps1)
       ├─ Win32 Window Inspection & Clipboard
       └─ AHK v1.1 Mouse / Keyboard / Window Helpers (ahk/helpers/)
```

---

## Prerequisites

- **Windows 10 / 11**
- **AutoHotkey v1.1** (Unicode 64-bit `AutoHotkeyU64.exe`)
- **Python 3.10+**
- An **OpenAI-compatible vision-capable LLM** (for example, `llama-server` started with `--mmproj`, Ollama, LM Studio, or an OpenAI API key)

---

## Quick Start

### 1. Install the Python dependency

```bat
pip install -r requirements.txt
```

### 2. Configure your Vision LLM

Copy `config.example.json` to `config.json` and edit your endpoint/model:

```json
{
  "llm_base_url": "http://127.0.0.1:34501/v1",
  "llm_model": "llama-server",
  "llm_api_key": "local",
  "enable_thinking": true,
  "host": "127.0.0.1",
  "port": 18765,
  "auto_approve": "ui",
  "send_mode": "Input",
  "human_typing": false,
  "ahk_path": ""
}
```

You can also configure via environment variables (which override `config.json`):

| Variable | Default | Description |
| --- | --- | --- |
| `AGENTHOTKEY_LLM_URL` | `http://127.0.0.1:34501/v1` | OpenAI-compatible base URL |
| `AGENTHOTKEY_LLM_MODEL` | `llama-server` | Model name sent to `/chat/completions` |
| `AGENTHOTKEY_LLM_API_KEY` | `local` | Bearer token / API key |
| `AGENTHOTKEY_ENABLE_THINKING` | `true` | Send thinking flag for reasoning models |
| `AGENTHOTKEY_PORT` | `18765` | Local daemon loopback port |
| `AGENTHOTKEY_AUTO_APPROVE` | `ui` | Default approval mode (`ui`, `all`, `none`) |
| `AGENTHOTKEY_AHK_PATH` | *(auto-detected)* | Explicit path to `AutoHotkeyU64.exe` (v1.1) |

### 3. Install the AutoHotkey Library

Choose either a **Standard Install** or an **Editable (Experimental / Dev) Install**:

- **Standard Install** (copies `Agent.ahk` into your AutoHotkey `Lib` folder):
  ```bat
  install_lib.bat
  ```
- **Editable / Experimental Install** (similar to `pip install -e .` — live edits to this repo apply immediately without re-installing and without needing Admin rights):
  ```bat
  install_lib_editable.bat
  ```
  *(Equivalent to `install_lib.bat -e` or `install_lib.bat --editable`.)*

  In editable mode, `%USERPROFILE%\Documents\AutoHotkey\Lib\Agent.ahk` is written as a lightweight `#Include <repo>\ahk\Agent.ahk` shim:
  - Changes to `ahk\Agent.ahk` take effect **immediately** on the next script run.
  - Changes to Python files under `agenthotkey\` take effect as soon as the local daemon restarts (e.g., after calling `Agent_StopDaemon()` or restarting `run_daemon.bat`).

Both modes also write `AgentHotkey.ini` next to `Agent.ahk` so AutoHotkey v1.1 auto-includes `Agent(...)` in any script on your machine (no `#Include` needed) and knows where to auto-start the daemon from.

*(Prefer not to install globally? You can also `#Include C:\path\to\AgentHotkey\ahk\Agent.ahk` directly in any script.)*

### 4. Test It

Run `examples\quick_test.ahk` and press **`Ctrl+Alt+T`**, or test directly from a terminal:

```bat
python -m agenthotkey run "What application window is currently active? Reply with only the app name."
```

---

## Running the Daemon

`Agent.ahk` talks to a lightweight local HTTP server bound strictly to **`127.0.0.1:18765`** (loopback only — never exposed to your LAN).

### Option A: Auto-Start (Default)

You do **not** need to start anything manually. The first time an AHK script calls `Agent(...)`, if `127.0.0.1:18765` is not responding and `auto_start` is enabled (the default), `Agent.ahk` launches `python -m agenthotkey serve` silently in the background and waits until `/health` is ready.

### Option B: Manual / Always-On Daemon

For zero cold-start delay (or to view live tool logs in a console window), start the daemon once with:

```bat
run_daemon.bat
```

or via CLI:

```bat
python -m agenthotkey serve --port 18765
```

Use `Agent_StopDaemon()` to stop the server.

### Upgrading to 0.2.0

Stop the previous daemon before updating. Refresh copied installations with `install_lib.bat`, reload AHK scripts and restart the daemon. Editable installs only need the reload and restart.

Every endpoint requires `Authorization: Bearer <token>`. The daemon rotates the token on startup and stores it in `%LOCALAPPDATA%\AgentHotkey\daemon-<port>.token`. The AHK client reads it automatically. Keep this file private. Other processes running as your Windows user may also read it. Use an explicit loopback HTTP URL and port. Browser-origin requests are rejected.

Direct clients must send JSON with a unique `request_id` (16–80 ASCII letters, digits, underscore or hyphen) and reuse it for confirmation and cancellation. Pass `approved` as a JSON boolean. One workflow owns the desktop until completion, cancellation or deadline, including while awaiting approval. Busy requests fail. Idle sessions expire after 30 minutes.

The deadline includes model calls, tools and approval time. Cancellation interrupts helper processes and discards late model replies. Already dispatched input cannot be undone. The provider may finish a request already in transit. A failed action stops the batch. Check the desktop manually on `observation_failed` before retrying. Empty replies, exhausted budgets and rejections are failures.

The model receives window data, images and any clipboard data read by tools. Use a trusted provider. Switching endpoints requires a separate key and changing provider, model or key clears conversation history. Remote content may influence the model. Keep sensitive applications closed and supervise consequential actions. The window capture uses PrintWindow. Some accelerated or protected applications may return blank images. Verify capture before relying on automation. The tool `type_into_element` types single-line literal text. Use `send_keys` for key commands.

### Daemon HTTP Endpoints

| Endpoint | Method | Description |
| --- | --- | --- |
| `/health` | `GET` | Health check and active LLM/config metadata |
| `/v1/agent` | `POST` | Run an agent prompt (`prompt`, `auto_approve`, `session_id`, `window_hint`, optional LLM overrides) |
| `/v1/agent/confirm` | `POST` | Approve or reject a gated tool call (`session_id`, `confirmation_id`, `approved`, `rejection_reason`) |
| `/v1/agent/cancel` | `POST` | Cancel by `request_id` |
| `/v1/shutdown` | `POST` | Gracefully shut down the loopback daemon |

---

## AutoHotkey API Reference

### `reply := Agent(prompt, opts := "")`

Runs a vision-agent step or screen query and returns the clean reply string.

- `prompt` *(String)*: Instruction or question (e.g., `"Press the family groupchat"`, `"Reply with the latest message"`).
- `opts` *(Object, optional)*: Per-call overrides for any option supported by `Agent_Config` plus:
  - `window`: Window title or exe hint to focus/inspect first (e.g., `"WhatsApp"`).
  - `session_id`: Explicit session ID to continue.

```ahk
Agent("Click the Search box", {window: "WhatsApp"})
msg := Agent("Read the latest message from Oğuz Bey")
```

### `Agent_Config(opts := "")`

Sets script-wide defaults (or returns a copy of the current configuration if called with no arguments).

| Option | Default | Description |
| --- | --- | --- |
| `daemon_url` | `"http://127.0.0.1:18765"` | Local AgentHotkey daemon URL |
| `auto_start` | `true` | Automatically start the daemon hidden if not running |
| `approve` | Inherit daemon | Approval mode: `"ui"`, `"all"`, or `"ask"` |
| `on_confirm` | `"ask"` | When a gated action is hit: `"ask"` (Yes/No `MsgBox`) or `"reject"` |
| `on_error` | `"throw"` | Error behavior: `"throw"`, `"return"` (returns `""`), or `"msgbox"` |
| `keep_session` | `false` | `false` = fresh session per call (recommended); `true` = keep multi-turn memory |
| `timeout_s` | `120` | Turn deadline in seconds (1–3600) |
| `show_tray_tip` | `true` | Show running status in the script's tray icon hover text |
| `llm_url` | `""` | Optional per-script LLM base URL override |
| `model` | `""` | Optional per-script LLM model override |
| `api_key` | `""` | Optional per-script LLM API key override |
| `repo_dir` | *(auto)* | Path to the `AgentHotkey` repo for auto-starting the daemon |
| `python_exe` | `"pythonw.exe"` | Python executable used for hidden auto-start |

```ahk
Agent_Config({approve: "ui", timeout_s: 90, on_error: "msgbox"})
```

### Helper Functions

- `Agent_NewSession()` — Clears the saved session ID when `keep_session: true`.
- `Agent_LastResult()` — Returns `{ok, status, reply, error, session_id, tool_calls, thinking, http_status}` from the most recent `Agent()` call.
- `Agent_Cancel()` — Aborts an in-flight `Agent()` request (can be bound to an emergency hotkey like `Esc::Agent_Cancel()`).
- `Agent_Health()` — Returns `{ok, version, llm_base_url, llm_model, error}` from the daemon.
- `Agent_StopDaemon()` — Cleanly stops the background daemon.

---

## Approval & Safety Modes

The daemon sets the highest permitted level of automation. Clients may request a stricter mode. Configure the daemon itself for `all` to permit unrestricted automation.

- **ui** allows routine UI actions. It gates closing windows, unfamiliar launches and non-routine keyboard commands. After reading desktop data it also gates URL opens, clipboard writes and launches.
- **all** permits all tools without confirmation. Use only for trusted workflows.
- **ask** (server `none`) confirms mutations, named window inspection and clipboard reads. The active window and window list may still be read.

For fully unattended scripts that should abort rather than pop up a `MsgBox` if a high-risk action is attempted, set:

```ahk
Agent_Config({approve: "ui", on_confirm: "reject"})
```

---

## Running Tests

```bat
python -m pip install -r requirements-dev.txt
python -m pytest tests/
AutoHotkeyU64.exe /CP65001 tests\test_agent_lib.ahk
```

---

### Native verification

On Windows use a disposable Notepad window with a recognizable line of text. Set `AGENTHOTKEY_TEST_CAPTURE=1` for an opt-in screenshot test with a non-sensitive window in focus. The test runs locally without a model. Verify the quick test on each display at its usual scale. Check that moving or closing the target prevents stale clicks. Test Escape during a delayed model reply, then verify no subsequent input occurs. Use a test clipboard value for Unicode read/write checks. Use a separate profile for live-provider tests.

## Troubleshooting

- **"Could not reach LLM"**: Ensure your vision LLM server (e.g., `llama-server` with `--mmproj`) is running and matches `llm_base_url` in `config.json`.
- **Auto-start fails to launch daemon**: Verify `python` is on your `PATH` (or set `python_exe` in `Agent_Config`), and run `run_daemon.bat` once to see console output.
- **Clicks slightly offset on HiDPI / multi-monitor setups**: `AgentHotkey` is per-monitor DPI aware across Win32, PowerShell capture, and `mouse_action.ahk`. Ensure you are using AutoHotkey v1.1 Unicode (`AutoHotkeyU64.exe`).
- **OCR returns empty text**: Windows 10/11 OCR requires at least one Windows OCR language pack (installed by default for your system language). Even if OCR is unavailable, visual `box_2d` clicking still works using the screenshot.
