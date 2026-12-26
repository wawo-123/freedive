# Freedive for Windows (`freedive-win`) — User Guide

A **Windows community port (`freedive-win`)** built on [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall), featuring a native Windows desktop client (system tray, control panel, click-through companion overlay, voice hotkeys, and local SAPI5 TTS) plus the Python Brain / CLI / MCP server.

[English Home](README.md) · [中文首页](README_ZH.md) · [中文使用手册](README_WINDOWS.md) · [License](LICENSE) · [Commercial Licensing](COMMERCIAL.md)

## Quick Start

> [!IMPORTANT]
> **Using cloud speech models requires configuring MORE THAN ONE model API!**
> 1. **Main Brain (Planner, required · Vision LLM API)** — under **Settings → General** (e.g., `deepseek:deepseek-flash`, `GPT-6.1 Terra`, `openai:*`, `gemini:*`).
> 2. **Cloud Speech-to-Text (STT, required 2nd API for cloud voice)** — under **Settings → Voice** (top pick: Doubao Seed-ASR 2.0 `DOUBAO_ASR_TOKEN`; or Groq / OpenAI / Gemini / SenseVoiceSmall). A Planner key alone does not cover cloud STT. Only local Whisper / Qwen3-ASR (NVIDIA GPU recommended) works without a 2nd key.
> 3. **Text-to-Speech (TTS, free & no key by default)** — v0.2.1 defaults to **Microsoft Neural Edge TTS** (`zh-CN-XiaoxiaoNeural`, plus Xiaoyi/Yunxi/Yunjian/Yunyang/Aria/Guy) with automatic SAPI5 offline fallback. Only OpenAI-compatible cloud TTS requires a key.
> 4. **(Optional) Painting / Image API** — under **Settings → Painting** (leave blank to reuse Main Brain).

1. **Desktop App (Recommended)**: Double-click `start_freedive.bat` (or install `Freedive-Windows-0.2.2-x64.msi`), or run:
   ```powershell
   uv run freedive-app
   ```
   On launch it starts and manages a local Brain (`ws://127.0.0.1:8765/v1/session`) defaulting to offline `fake:demo` + `Dry-run` (no real clicks). Open **Settings → General** to switch to **DeepSeek** (`deepseek:deepseek-flash` multimodal vision / `deepseek-chat` / `deepseek-reasoner`), `chatgpt:` (local Codex login), OpenRouter, OpenAI, Anthropic, Gemini, Ollama, LM Studio, or any OpenAI-compatible endpoint. API keys are encrypted via Windows DPAPI in `%APPDATA%\Freedive\secrets.dpapi` (legacy `%APPDATA%\Freefall` data migrates automatically).

   > **Recommended Setup for Best Experience**: (1) **Speech Recognition**: prioritize **Doubao Seed-ASR 2.0** (`doubao:volc.seedasr.sauc.duration`) — highest Chinese / CN-EN accuracy (~300–500 ms, see step-by-step key guide below; local Whisper/Qwen3-ASR works best with an NVIDIA GPU); (2) **Main Planner ("Brain")**: our live tests and demos primarily used **`GPT-6.1 Terra`** and **`DeepSeek V4.1 Flash`** (`deepseek:deepseek-flash`) with `reasoning_effort=none`.

2. **CLI**:
   ```powershell
   uv run freedive doctor
   uv run freedive run --dry-run --provider fake:demo --text "demo"
   uv run freedive run --live --provider openrouter:anthropic/claude-3.5-haiku --text "open notepad"
   ```

3. **MCP Server (for Claude Code / Cursor / Codex)**:
   ```powershell
   uv run freedive mcp
   ```

## Desktop Controls & Defaults

- **Top-center draggable floating bar**: Starts in compact translucent mode (`compact_bar=True`, `368px` wide; expands to `512px`) at the **top-center** of the screen (matching Skydive). The **Live** (`实时`) button stays visible even while compact. Grab the left `⋮⋮` drag grip or any non-button bar surface to **drag it anywhere freely** (position is preserved across fold/expand and language switches; double-click `⋮⋮` to snap back to top-center). Stale task feedback is cleared when a new task starts or enters `Listening`/`Done`/`Paused`, and persistent feedback automatically resets after ~`4.5s`.
- **Scrollable, resizable Settings window**: All four Settings tabs scroll cleanly with **Save / Cancel** pinned at the bottom, sized to fit within 80% of the screen's available height and freely resizable.
- **Confirmations default to Off**: `confirmations` defaults to `False` so common actions run without modal prompts. Toggle **Confirm / No-confirm** (`需确认 / 免确认`) in the main popover or **Settings → General**. Hard-coded dangerous command blocks remain active.
- **Chinese / English UI switch**: Click **EN / 中** in the main popover or change **Settings → General → UI Language** (defaults to `zh`). Updates the bar, popover, tray menu, and confirmation pill immediately.
- **Single instance & exit**: Launching again brings up the existing console. Closing the window hides it to the tray; use **Quit** in the popover or **Quit Freedive** in the tray menu to stop both the client and managed Brain.
- **Brain startup & logs**: Check `%APPDATA%\Freedive\brain.log` if the Brain fails to start. Save settings to retry. Disable auto-start if connecting to an external Brain.
- **Voice hotkeys & emergency stop**: Hold `F8` or `Ctrl+Space` to talk and release to send. Press `Esc` twice quickly to abort. Real clicks/typing require **Drive** mode with explicit authorization.

## General Settings: Language, Browser & Reasoning Effort

Under **Settings → General**:

- **UI Language**: `中文` (`zh`) or `English` (`en`).
- **Default Browser**: **Auto (Edge / Chrome / Firefox)**, **Microsoft Edge**, **Google Chrome**, **Mozilla Firefox**, or a custom browser `.exe` path (env var: `FREEFALL_DEFAULT_BROWSER`). Used directly for "open browser", web searches, and built-in site shortcuts (`bilibili`/`b站`/`哔哩哔哩`/`比利比利`, `github`, `baidu`/`百度`, `bing`/`必应`, `google`/`谷歌`, `youtube`/`油管`, `zhihu`/`知乎`, `weibo`/`微博`, `douyin`/`抖音`, `taobao`/`淘宝`, `jd`/`京东`). Direct `open http(s)://...` commands bypass the LLM risk decider for speed while keeping hard deny rules intact.
- **Reasoning Effort (`reasoning_effort`)**: Defaults to **Off (`none`)**, with options `none` / `minimal` / `low` / `medium` / `high` / `auto` (env var: `FREEFALL_REASONING_EFFORT`). Displayed live in the main popover and compact bar metadata (e.g., `Thinking: Off`). For OpenAI Responses endpoints, `reasoning.effort` is sent explicitly and automatically omitted if the gateway/model rejects it.

## Custom Vocabulary & Accent Aliases

If an accent or recognizer quirk repeatedly turns a word into something else (e.g., `"Edge"` → `"erjie"`), open **Settings → Vocabulary**:

1. **Type or record**: Enter the misheard phrase under **Spoken phrase**, or click **Record** (`录一下`, up to 6 seconds) and let the current STT fill it in.
2. **Choose target**: Select a preset (`Edge`, `Chrome`, `Firefox`, `浏览器`, `bilibili`, `记事本`, `画图`, `计算器`, `资源管理器`, `任务管理器`, `设置`, `剪映`, `DeepSeek Harness`, `ChatGPT`, `Antigravity`) or type any target app name or URL.
3. **Save**: Saved to `custom_vocab.json` and applied immediately using single-pass longest-match replacement.
4. **Scope**: Applied to voice and typed commands, skipped for literal dictation payloads (current-input dictation, Notepad text, and messages sent to Antigravity).
5. **Built-in aliases**: Includes common Mandarin/English homophones such as `erjie` / `鹅捷` / `爱捷` → `Edge浏览器` and `比利比利` / `B站` → `Bilibili`.

## Speech Recognition Presets (Local & Cloud)

Configure under **Settings → Voice**, with an optional custom endpoint URL (`FREEFALL_STT_BASE_URL`):

| Preset | Value | Notes |
|---|---|---|
| Local Whisper small (default) | `whisper:small` | Fast on local GPU; supports partial captions and warm reuse |
| Local Qwen3-ASR 0.6B (open-source high accuracy) | `qwen3-asr:0.6b` | Alibaba Qwen open-source ASR; strong CN/EN & 22 Chinese dialects, ~2 GB VRAM, offline |
| Local Qwen3-ASR 1.7B (open-source flagship) | `qwen3-asr:1.7b` | Flagship open-source accuracy, ~5 GB VRAM (auto-offloads if tight), offline |
| Local Whisper large-v3-turbo | `whisper:large-v3-turbo` | Higher accuracy; requires more VRAM |
| Local Whisper medium | `whisper:medium` | Balanced speed and accuracy |
| Doubao Seed-ASR 2.0 (recommended · single API Key) | `doubao:volc.seedasr.sauc.duration` | Put your Doubao API key in `DOUBAO_ASR_TOKEN` and leave `DOUBAO_ASR_APP_ID` blank (sends `X-Api-Key` with 16kHz audio) |
| Doubao Flash ASR (`auc_turbo`) | `doubao:volc.bigasr.auc_turbo` | Supports single `X-Api-Key` or legacy `DOUBAO_ASR_APP_ID` + `DOUBAO_ASR_TOKEN` |
| Groq Whisper Turbo | `groq:whisper-large-v3-turbo` | Very fast cloud STT; requires `GROQ_API_KEY` |
| OpenAI gpt-4o-mini-transcribe | `openai:gpt-4o-mini-transcribe` | Cloud STT; requires `OPENAI_API_KEY` |
| SenseVoiceSmall (OpenAI-compatible) | `openai-compatible:FunAudioLLM/SenseVoiceSmall` | Works with compatible hosts (e.g., SiliconFlow) via `stt_base_url` + API key |
| Google Gemini audio STT | `gemini:gemini-2.5-flash` | Cloud STT; requires `GEMINI_API_KEY` |
| Windows offline speech | `windows:zh-CN` | Built-in OS recognition, no model download needed |

### Audio Hygiene, Captions & Hallucination Guards

- **Trial button (`试音`)**: Transcribes without executing commands; disables Live voice while active.
- **Echo cancellation**: **Filter system audio** is enabled by default using WASAPI loopback + WebRTC AEC so you can speak while audio plays on a physical microphone.
- **Live voice & partial captions**: Detects speech via local VAD to ignore fans/bumps, keeps short-sentence waiting for incomplete commands, and supports Mandarin/English captions with live volume feedback.
- **Repetition-loop & outro guards**: Drops hallucinated video outros (e.g., "thanks for watching, like and subscribe") and repetition loops (1–6 non-digit characters repeated ≥5× back-to-back, or ≥75% one non-digit character for length ≥8), plus Whisper segments with `compression_ratio > 2.4`. Pure numeric sequences are allowed.
- **No false `paint` routing**: Descriptive sentences containing "画" such as `画面中间偏右…` are no longer hijacked into the painting flow.

## Performance & Reliability Optimizations

- **Already-open app fast path**: Skips `EnumWindows` and sleep when the target window is already in the foreground.
- **Adaptive loop cadence**: Active capture delay `0.06s` (JPEG quality `60`). Fast actions (`click`, `double`, `press`, `type`, `scroll`, `el_press`, `el_type`) use a `0.22s` settle wait; others use `0.55s`. Pure `wait` turns wait up to `0.6s` for a frame change if unchanged.
- **Anti-duplicate rule**: Compact system prompts explicitly avoid repeating actions on already-completed targets.
- **Harness behavior prompting & context compaction**: Context includes `Last action: … (N ms before this request)`. If the screen is unchanged right after an action, the planner is told to use `wait 300` while an app/page may still be loading instead of repeating the click; only after a wait with no change is it told to verify focus or switch controls. Repeated Feedback/Notes entries are collapsed and length-capped to cut wasted tokens. See [docs/HARNESS.md](docs/HARNESS.md).
- **Offline harness-only benchmark**: `uv run python scripts/harness_benchmark.py` measures only local orchestration (prompt size, instant routing, streamed parse/dispatch overlap, thumbnail diff, zero-model-latency loop). It excludes provider inference and task accuracy; GPU-only inference tricks are not part of this cloud-VLM harness, and the limitations are printed with the report.
- **Calculator follow-ups**: Cold launches wait `0.20s` and poll `CalculatorResults` up to `2.2s`. When Calculator is already open, follow-up expressions like `"subtract 90"` / `"再减去个90"` / `"再加500"` take a fast path (~`0.02s`) and verify the displayed result.

## Dictation in the Current Foreground Window

With local Whisper and the managed Brain, say `"type in this page, <text>"` / `"在当前界面输入，<text>"` or `"type in Codex, <text>"`.

- **Auto-focus when no caret is placed**: When binding `editor == "current"`, if no editable control is focused, Freefall searches for the best editable control in the foreground window (favoring chat/composer inputs, larger lower-half controls, and avoiding search/address bars), calls `SetFocus()`, and falls back to clicking if needed. You can still click a target input first for exact placement.
- **Draft safety**: Inserts text without pressing Enter unless you explicitly confirm. Reads back the control value/text range to verify insertion; stops if focus changes or content conflicts.
- **Fast short dictation**: Enabled by default under **Settings → Voice** (`fast_dictation=True`), starting final decode early during quiet tails. Timing details are logged to `%APPDATA%\Freefall\voice_timings.log`.

## Built-in Windows Utilities & Shortcuts

- **Calculator**: Open and calculate expressions, plus fast follow-up operations while open.
- **Everything**: `"Search FPGA with Everything"`, followed by `"change to radio"` within 2 minutes on the same foreground search box.
- **Task Manager**: Inspect active processes (explains Windows privilege limits if switching tabs is blocked).
- **Local shortcuts**: Copy, select all, paste, switch window, focus address bar, new tab, relative scrolling, and unique navigation buttons (`Settings`, `Search`, `Help`, `Back`).
- **Screen tracking & OCR**: Optional in-memory recent frame history (`voice_screens=True`) and optional pre-look (`voice_prelook=False`). WinRT OCR assists short label recognition on CPython 3.11–3.13.
- **App aliases**: Add shortcut aliases in `%APPDATA%\Freefall\app_aliases.json`, e.g. `{"Freefall Pro": ["FF"]}` (refreshes every ~20s).
- **Transient error retry**: Retries once after HTTP 429/500/502/503/504 or disconnect when no desktop action has been sent in the current turn (`1s` default, up to `5s` via numeric `Retry-After`).

## Jianying (CapCut CN) Voice Editing

With local Whisper, managed Brain, and authorized **Drive** mode, focus Jianying and speak editing commands (hold `F8` for longer multi-step commands).

- Reads the active Jianying Pro 10.1 shortcut map without modifying settings (max 10 frames per step, max 16 keys per combo).
- Supports short navigation macros saved explicitly to `%APPDATA%\Freefall\routines\navigation.json` (up to 32 routines, max 16 keys each).
- Visual edits (e.g., scale/subtitle adjustments) send foreground screenshots to your configured vision planner and support follow-up corrections within ~90s on the same window.
- CapCut, Premiere Pro, DaVinci Resolve, Shotcut, and Kdenlive are recognized for visual planning (not individually shortcut-mapped).

## Painting in Microsoft Paint

Configure under **Settings → Painting**:

- **Art Design Model**: There is no hardcoded model shortcut button. Enter **any vision-capable model** (`vendor:model`), or leave blank to follow the General Planner. Examples: `openai:gpt-4o`, `gemini:gemini-2.5-flash`, `anthropic:claude-3-5-sonnet-latest`, `ollama:qwen2.5vl:7b`. Uses the General `reasoning_effort` setting.
- **Reference Base Image (`paint_reference_image`)**: Use **Choose image** / **Clear** (`选择底图` / `清除`) to supply a local base image for new paintings (local add-on edits, diagrams, and direct image-path commands keep their own inputs).
- **Modes**: `auto`, freehand strokes, reference image (`image_model` defaults to `minimax-code/MiniMax-Image`; clear to disable online generation), or geometric template. Optional fallback image model can be set if the primary service fails.
- **Preview & verification**: Review up to 1–5 vision-critique rounds in the **Painting Preview** tab (latest saved to `%APPDATA%\Freefall\last_painting_plan.png`). Unsaved canvas prompts pause cleanly and allow resuming within 15 minutes after you save manually. Blank-canvas verification (`paint_watch_canvas`) checks that the first visible stroke actually drew on the canvas.

## Desktop App Handoff

In **Drive** mode, hand tasks directly to installed desktop AI apps without using Freefall's own LLM key:

- **Supported targets**: **ChatGPT** (`OpenAI.Codex`), **Antigravity**, and **DeepSeek Harness**.
- **Draft vs. submit**: Phrases like `"fill in ChatGPT: ..."` or `"tell Antigravity, ..."` only enter a draft. Explicit handoff/send phrases submit when verified.
- **Safety checks**: Verifies foreground app, input box, existing draft conflicts, and full text without using the clipboard.

## Verification & Self-Tests

```powershell
# Unit & regression suite
uv run --locked --extra dev python -m pytest

# Dictation latency benchmark (dry-run)
python scripts/voice_latency.py --dictation

# Live desktop UI probe (moves the mouse on a temporary window)
python scripts/windows_probe.py
```

## Native Windows Architecture

| Capability | Implementation |
|---|---|
| Screen capture | `mss` + DPI-aware Win32 multi-monitor (`displays_win.py`) + change gating |
| Input injection | Win32 `SendInput` (`windows.py`) tagged with `OUR_TAG` to detect user takeover |
| App & URL launch | `win_open.py` (default browser, site aliases, Start menu shortcuts, foreground fast path) |
| Global hotkeys & e-stop | `WH_KEYBOARD_LL` + `WH_MOUSE_LL` (`F8` / `Ctrl+Space` PTT, double-`Esc` e-stop, takeover detection) |
| Companion overlay | PySide6 click-through overlay (state pill, captions, Guide highlights, confirmation pill; uses `WDA_EXCLUDEFROMCAPTURE` by default to prevent self-capture — set `FREEDIVE_ALLOW_CAPTURE=1` to include it in screen recordings) |
| Speech output (TTS) | Switchable local Windows SAPI5 voices (`tts.py`) with rate & preview, plus OpenAI-compatible neural TTS with automatic offline fallback; instant voice barge-in |
| Secrets | Windows DPAPI (`CryptProtectData`), passed to the Brain only via subprocess env vars |

### v0.2.0 Reliability & Hardening
- **Speech reliability**: Typed Doubao Seed-ASR 2.0 errors (key/quota/rate-limit/timeout/network/server), one silent retry on transient failures, accurate user-facing messages instead of blaming keys; sanitized timing diagnostics without user text or secrets.
- **Desktop action safety**: Fixed browser URL open stealing focus from another browser; UIA buttons prefer native `InvokePattern` and fall back to mouse clicks only when unsupported, verifying foreground window and cancellation; pre-bound input checks no longer steal focus and password fields are never auto-clicked.
- **Safer local routing & privacy**: Blocks sensitive/incomplete search phrases from hitting a web engine or model; adds verified native Calculator square-root/power; conditional append-to-Notepad only fires when Notepad is foreground; painting commands no longer hijack Notepad.
- **Model & visual guards**: DeepSeek circuit breaker cools down on 402/429/repeated network failures; sensitive modal dialogs (pay/delete/verification/allow) are hard-stopped before execution; reusable thumbnails with stale-screen hints.
- **Self-contained**: Ported the Skydive-CUA ASR correction dictionaries, English app-name fuzzy matching, and pinyin short-command repair in-tree with no external directory or `SKYDIVE_CUA_ROOT` dependency; corrections apply only to explicit desktop commands, never dictation payloads, quoted text, or URLs. Restored Whisper preview cadence and small-shape validation; silent playback preserves original microphone bytes.

### v0.1.2 Highlights
- **Browser Input Autofocus & Visual Fallback**: Recognizes deep editable web `ComboBoxControl` search boxes (e.g. Google Search homepage) while ignoring top address bars; automatically falls back to visual click-and-type when a browser `WebView` does not expose inner DOM nodes to UIA; routes live weather/stock/exchange queries out of offline Q&A.
- **Calculator Spoken Corrections & Turn Flood Guard**: Handles spoken fillers and corrections while Calculator is open via deterministic UIA clear + input + readback verification (auto-switching to Scientific mode for mixed precedence), with tightened per-turn action caps.
- **Paint Foreground Context & Wider VAD Pre-Roll**: Expands `SpeechGate.preroll` to 640 ms to preserve soft utterance onsets, and routes bare shape names spoken inside Windows Paint directly to the Painting Studio.

### Doubao Seed-ASR 2.0 API Key Walkthrough (Recommended)
1. Open https://console.volcengine.com/speech/app and complete account registration/verification.
2. Under **Speech Recognition → Doubao Streaming ASR 2.0**, enable the service / claim the trial quota (`volc.seedasr.sauc.duration`).
3. Create an app and copy its **API Key** from the credentials page.
4. In Freedive **Settings → Voice**, select **`豆包语音 Seed-ASR 2.0`**, paste the key into **`DOUBAO_ASR_TOKEN`**, leave **`DOUBAO_ASR_APP_ID` blank**, and save.

## Related Links
Independent sites maintained by `@wawo-123` (optional, not required to run Freedive):
- **Online Utilities**: [veryusefultools.com](https://veryusefultools.com)
- **Queqiao AI API Relay**: [queqiaozhongzhuan.top](https://queqiaozhongzhuan.top) *(OpenAI-compatible relay; check the site for currently available models — does not yet carry every provider such as the full DeepSeek lineup)*
