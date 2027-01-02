<div align="center">

# Freedive for Windows

**Low-Latency Full-Duplex Voice & Real-Time Desktop AI Agent for Windows**

<p>
  <a href="README.md"><img alt="English (Current)" src="https://img.shields.io/badge/Language-English%20(Current)-0284c7?style=for-the-badge"></a>
  <a href="README_ZH.md"><img alt="简体中文" src="https://img.shields.io/badge/%E5%88%87%E6%8D%A2%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-16a34a?style=for-the-badge"></a>
</p>

**English** · [简体中文](README_ZH.md) · [English Guide](README_WINDOWS_EN.md) · [中文使用手册](README_WINDOWS.md) · [Releases](https://github.com/wawo-123/freedive/releases) · [License](LICENSE) · [Commercial](COMMERCIAL.md)

<p>
  <a href="https://github.com/wawo-123/freedive/releases"><img alt="Windows x64 MSI" src="https://img.shields.io/badge/Windows%2010%2F11-x64%20MSI-0284c7?style=for-the-badge"></a>
  <img alt="Full-Duplex Voice" src="https://img.shields.io/badge/Voice-Full--Duplex%20AEC-059669?style=for-the-badge">
  <img alt="Voice TTS" src="https://img.shields.io/badge/Voice-Edge%20Neural%20TTS%20%7C%20Whisper%20%7C%20Qwen3--ASR-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/License-AGPL--3.0%20%7C%20Commercial-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive floating bar showing live full-duplex listening, mic meter, and verified results">

</div>

---

## Overview

**Freedive** is a native **Windows desktop AI agent** developed by **@wawo-123** — a full Windows 10/11 port and engineering upgrade of [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) (macOS-first, with Windows & Linux in preview since v0.3.0) (also sought as **Freefall for Windows** / **Skydive** / **OpenSky** desktop voice-agent alternative). It combines **2–9 ms deterministic local fast paths**, **full-duplex voice interaction (WASAPI loopback + WebRTC AEC + barge-in + mid-task `run.steer`)**, **dynamic installed-app ASR hotwords + 3-tier Mandarin phonetic repair**, **12 local/cloud speech recognition presets**, **Microsoft Edge Neural TTS with SAPI5 offline fallback**, **general UIA control (`press #N` / `rclick #N` / `[selected]` / auto popup injection)**, **Before/After 2-frame comparison + prefix-cache telemetry**, **multi-window `close "App"` (`WM_CLOSE`) with protected-window safety**, **read-only screen Q&A (no phantom pointers on pure chat)**, a **multi-mode Painting Studio**, **resumable multi-step execution**, **configurable local file search**, and **40+ direct Windows Settings shortcuts** in a standalone x64 MSI installer.

| Live Captions & Intent Preview | Verified Execution Receipt |
| --- | --- |
| ![Live voice captions](docs/listening.png) | ![Verified calculator receipt](docs/receipt.png) |

### What changed in v0.2.8

- **Fixed `RunGuard` wipe & repeated `drag`/`stroke` loops in drawing tasks (`brain/guard.py`, `brain/loop.py`)**: Replaced `self._guard = RunGuard()` (which wiped cross-turn `_recent_turn_sigs` and `_no_change_turns` on every `drag` when the task contained `画`) with `reset_after_stroke()`, and recorded `drag`/`stroke` inside `_turn_cmds` so 3× repeated multi-step drawing cycles now trip automatically instead of looping forever.
- **Blocked manual canvas squiggles after `paint` & `inspect` (`brain/loop.py`)**: Added explicit feedback on `paint` failure forbidding fallback manual `drag`/`click`/`stroke` loops, skipped same-turn canvas `click`/`double`/`drag`/`stroke` emitted right after `paint`, and extended `skip_after_inspect` to cover `stroke` and `paint`.
- **Cross-task state hygiene (`brain/loop.py`)**: Reset `self._opened = None` in `Brain._run()` (preventing stale `done_check` refusals across sequential tasks on the same `Brain` instance) and initialized `_turn_paint_called`, `_refused_protected_closes`, and `_closed_targets` in `__init__`.

### What changed in v0.2.7

- **Eliminated accidental mouse/key task aborts (`winapp/main.py`, `winapp/hotkey.py`, `winapp/client.py`)**: Mined 689 real desktop runs and found passive cursor drift (`user_input:mouse_move`, 66 runs) and modifier/post-speech key taps (`key_down`, 7 runs) accounted for >54% of stopped tasks. Passive `mouse_move` no longer hard-kills running tasks; user takeover now triggers on deliberate clicks (`mouse_down`), wheel scroll (`scroll`), `Double-Esc`, voice `"停/取消"`, or non-modifier key presses after a `300 ms` start-of-task grace window (ignoring `Shift/Ctrl/Alt/Win/CapsLock/Volume/Media` keys), and input takeover hooks only arm in `Drive` mode.
- **Provider resilience & auto-recovery (`providers/breaker.py`, `brain/loop.py`, `painter/studio.py`)**: Shortened `ProviderCircuitBreaker` default cooldowns from `45s / 60s` to `5s / 8s` (preventing minute-long lockouts after a brief local proxy hiccup), added single-shot anti-repetition retry when a non-game planner turn aborts with `"模型的正文陷入了循环"` before dispatching actions, and added transport/timeout/loop retry inside `Studio._json` art requests.
- **Accurate multi-turn recovery status & window routing (`winapp/client.py`, `brain/guard.py`, `instant.py`, `act/win_open.py`, `audio/utterance_guard.py`)**: Multi-turn Brain tasks that recover from an intermediate `stale_target` and finish `done` now report clean `submitted / done` instead of false `partial`; excluded compound browser+site & page phrases (`打开浏览器进入Bilibili`, `关掉这个页面`) from `simple_window_task`, wired `关掉这个页面` → `Ctrl+W`, handled UAC-elevated launches (`winerror=740`, e.g. `打开进程管理器`), guarded clipped non-command fragments (`要去成都。`), synced `run.steer` across the v1 JSON Schema & Swift protocol spec, and passed all **1,854** tests (`0 failed`).

### What changed in v0.2.6

- **Fixed 100% dropped UIA `#N` elements (`elements.py:152`)**: A walrus variable collision (`w := _clean_text(x)` while building `open_windows`) overwrote frame width `w = 960` with the last window title string, causing `ElementTable.fits(960, 540)` to return `False` on every frame (55/55 recent turns saw `elements: 0`, forcing a `420 ms` dead wait per turn, `41.8%` `inspect` turns, and disabling `#N` clicks, popup/modal checks, and `close_targets_arrived()`). Renamed to `win :=` and added a regression test.
- **Faster UIA reuse (`brain/loop.py`)**: Bumped `UIA_FAST_REUSE_S` from `0.25` to `0.85` to match the client's `0.32s / 1.2s` refresh cadence without needless `wait_for` stalls.
- **Instant app close & `<Name>浏览器` switching (`instant.py`, `act/win_close.py`)**: Added standalone Chinese app-close fast paths (measured `关闭浏览器。` `11.76 s → 0.09 ms`; tab/save-dialog phrases stay untouched), stripped trailing `浏览器` as a fallback in `open` / `切换到` (measured `切换到 Ego 浏览器。` `10.51 s → 52.53 ms`), and added `ego` / `ego浏览器` aliases in `win_close.py`.

### What changed in v0.2.5

- **Silero VAD for cloud STT (fixes stuck "已收到声音，正在识别…")**: Enabled bundled Silero VAD (`check_onset` + `check_tail`) for Doubao / OpenAI / Groq / cloud STT whenever `faster_whisper` + `onnxruntime` are available, and pre-warmed Silero off the audio/GUI thread so the first utterance skips the 640 ms cold-start timeout. Tuned `background_only()` from `24× / threshold=0.18 / min_ms=0` to `4× / threshold=0.38 / min_ms=80` (rejects fluctuating Realtek ambient noise while keeping `0.04×` soft speech) and relaxed `check_tail()` (`quiet <= 2`, `mean <= 650`, `0.55–1.60×`).
- **Instant media `playpause` control**: Added Windows media keys (`playpause` `0xB3`, `nexttrack` `0xB0`, `prevtrack` `0xB1`, `mediastop` `0xB2`) to `act/keys.py` and `act/windows.py` (`EXTENDED_VKS`), routed standalone Chinese pause/play phrases (`暂停` / `暂停视频` / `继续播放` / `恢复播放`, etc.) directly to `press playpause` (and fixed `volume_mute` → `mute`), added `暂停` / `暂停一下` / `先暂停` to busy-task stop phrases so running tasks pause instead of toggling media, and instructed the planner not to repeatedly click moving video players.

### What changed in v0.2.4

- **Security fix (`GHSA-8r7c-h8gg-9gw6`)**: Authenticated the POSIX Unix-domain control socket (`control-<port>.token`, `0600` mode, `SO_PEERCRED`/`getpeereid` peer-UID check, fail-closed `Hub.control()`) and closed the `SafetyGate` `control+m` / terminal submit bypass (`control+m`, split `hold` combos, and terminal-scoped `return` / `shift+return` / `control+j` require confirmation). Thanks to **Yiheng Sun (Xi'an Jiaotong University)** (`@Silakge`) for reporting and verifying commit `ca131f7`.
- **No guessing on cut-off or ambiguous speech**: Tightened `utterance_guard.py` (compound fillers, trailing math operators even after `输入`, bare single-operand math, truncated app prefixes, incomplete follow-ups) and `speech_guard.py` outro filtering; added strict non-speculation guidance in `prompt.py` and fixed `Drive` mode direct Q&A not claiming `Guide` mode or drawing phantom pointers. Real-audio partial/noisy/ambiguous suite: **50/50** (no fabricated actions; valid controls intact).
- **Calculator, Notepad context & Qwen3-ASR VAD**: Expanded ASR homophones (`资本器` / `机算器` / `记算器` / `计算及` / `鸡算器` → `计算器`), spoken calc follow-ups (`剪去` / `成以` / `除于` / `把 … 算一下`), and `开计算器` shorthand; blocked literal fast-path typing of deictic phrases (`这个计算结果`, `刚才那个`) into Notepad; added rolling 5-entry calculator history & recent `chain_results` injection across turns; fixed `use_vad` in `client.py` to check `local_neural_stt` so `qwen3-asr` gets onset VAD again.
- **Docs**: Added the local painting engine overview and `gpt-6.3-astra` / `gpt-6.1-sol` / `gpt-6.1-terra` side-by-side comparison.

### What changed in v0.2.3

Spent the last round running real audio through everyday workflows and fixing the rough edges that kept showing up:

- **Voice stop actually stops now**: Saying "stop", "cancel", or the Chinese equivalents mid-task used to get queued behind the running task instead of interrupting it. It cancels immediately now, and the brief race where a finished task still looked busy for the next command is gone.
- **Fewer false triggers on streaming voice**: Hooked filler filtering, incomplete-fragment checks, and command homophone repair into the streaming WebSocket ASR path, and blocked `Amara` / community subtitle hallucinations.
- **Honest window closing & save prompts**: Unsaved Paint/Notepad windows check UIA buttons and wait for you unless you explicitly say not to save. Elevated windows like Task Manager report the real permission limit instead of faking a save dialog or claiming an already-open app never appeared.
- **Windows 11 Paint, saving, and Office/PowerShell**: Fixed `capture_artwork()` comparing `ImageGrab` `ClientRect` sizes against `GetWindowRect` on maximized Win11 Paint so pixel checks actually run again. Added more instant shapes, retry handling when a model loops on freehand strokes, proper `CREATE_NEW_CONSOLE` launches for PowerShell/cmd, `Word`/`Excel`/`PPT`/`WPS` aliases, and `Downloads`/`.txt` support for voice saving.
- **Overlay ink on live screens**: Stopped `stale_target` from silently dropping non-mutating overlay shapes (`heart`, `star`, `circle`, `arrow`, `highlight`) when the desktop has animations or live graphs.

Local silent PCM16 verification on Windows 11 before tagging: core scenarios 42/42, browser 30/30, complex vision QA (charts, geometry + 18px fine print, IDE tracebacks, diagram counting) 15/15, save/art/guards/barge-in 12/12, task/process (non-elevated foreground) 13/14, PowerShell coding + Office 11/12, and 444 pytest passing.

---

## Live Demos & Painting Showcase

### 1. Full End-to-End Voice Showcase (3m55s Live Recording with Audio)

> Continuous end-to-end live walkthrough on Windows 11: full-duplex voice Q&A, instant browser search & scrolling, Notepad launch & multi-turn dictation, sub-second verified Windows Calculator calculations & follow-up corrections, cross-app DeepSeek Harness task handoff, and instant Windows Paint drawing (10× timelapse GIF below). [Watch/download full 3m55s 1080p MP4 with audio](docs/demos/full-showcase.mp4)
>
> **Note on why the floating top bar is invisible in the recording**: By default, Freedive marks its floating command bar and live caption overlay with Windows native `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` so Freedive's own vision loop never captures its own UI or obscures underlying windows. As a result, standard screen recorders (Bandicam, OBS display capture, etc.) **cannot capture the floating bar at the top of the screen**, even though it is always visible live to the user during operation. (To include the floating bar in a demo recording, launch with `FREEDIVE_ALLOW_CAPTURE=1`.)

<p align="center">
  <img src="docs/demos/full-showcase.gif" width="760" alt="Freedive full end-to-end Windows 11 voice automation showcase (10x timelapse)">
</p>

### 2. Real-Time Screen Understanding & On-Screen Annotation

> Voice command: *"Circle '8秒后' on this page"* — Freedive locates the on-screen target and draws a click-through overlay circle directly above the live desktop window without modifying the underlying app (1.8 s end-to-end). [View original MP4](docs/demos/screen-annotation.mp4)

<p align="center">
  <img src="docs/demos/screen-annotation.gif" width="760" alt="Freedive real-time on-screen Q&A and overlay circle annotation demo">
</p>

### 3. Sub-Second Voice Automation · Notepad Launch & Continuous Dictation

> Voice command: *"Open Notepad and write down that I'm getting roast chicken tomorrow"* — launches Notepad, focuses the editor, and types the text in **0.7 s**, immediately followed by a natural voice follow-up (*"Add another line, I also want roast duck"*) for seamless multi-turn execution. [View original MP4](docs/demos/voice-notepad.mp4)

<p align="center">
  <img src="docs/demos/voice-notepad.gif" width="760" alt="Freedive 0.7s voice Notepad automation and continuous dictation demo">
</p>

### 4. Painting Studio · Live Windows Paint Execution ("Great Wall at Sunset")

> Prompt: *"Open Paint and draw a beautiful Great Wall at sunset"* — planner routing → `gpt-6.3-astra` composition & palette design → multi-round visual review → live automated execution of **189 strokes** inside Windows 11 Paint (5× canvas timelapse). [View full 5-minute thinking & live painting MP4](docs/demos/great-wall-sunset-full.mp4)

<p align="center">
  <img src="docs/demos/great-wall-sunset.gif" width="760" alt="Freedive live Windows 11 Paint execution of the Great Wall at sunset (189 strokes timelapse)">
</p>

### 5. Painting Studio · Rose Dual-Path Playback

> Side-by-side playback of Freedive's dual-path painting engine: **Freehand Vector Curves (33 strokes)** on the left and **Reference Underlay Layered Decomposition (687 brush strokes)** on the right, executed stroke by stroke inside Windows Paint with multi-round visual review and in-place recoloring. [View original MP4](docs/demos/rose-drawing.mp4)

<p align="center">
  <img src="docs/demos/rose-drawing.gif" width="780" alt="Freedive rose stroke-by-stroke painting process demo">
</p>

| Great Wall at Sunset | Rose | Vintage Road Bicycle | Tabby Cat |
| :---: | :---: | :---: | :---: |
| <img src="docs/drawings/great-wall-sunset.png" width="195" alt="Great Wall at sunset painted live in Windows Paint by Freedive"> | <img src="docs/drawings/rose.png" width="195" alt="Rose painted by Freedive"> | <img src="docs/drawings/bicycle.png" width="195" alt="Vintage bicycle painted by Freedive"> | <img src="docs/drawings/cat.png" width="195" alt="Tabby cat painted by Freedive"> |

### 6. Local Painting Engine & Choosing a Painting Model

The painting pipeline in [`src/freedive/painter/`](src/freedive/painter/) (11 modules, 4,089 lines) is built specifically for this repo — upstream `freefall` does not include it, and it does not simply paste a generated PNG onto the canvas. **The local engine handles execution**: the model never touches mouse coordinates and only returns bounded JSON (`#RRGGBB`, width, and `0..1000` `line` / cubic `curve` / `ellipse` primitives); locally we merge palettes, validate bounds, render previews, and feed them back for atomic `remove / replace / add` edits. Reference mode uses Sobel edges to split images into sketch/wash/shading/detail layers driven over UIA across 8 Windows 11 Paint brushes and native layers, while basic shapes (sun, smiley, checkmark, etc.) render locally in `<1 ms` with zero LLM calls. **Composition, color choices, and how hard the model pushes detail still come from the model you pick.**

Same `Studio` freehand pipeline (`paint_mode="direct"`, `paint_rounds=3`, `paint_review=True`, each model acting as both designer and visual reviewer) across three models:

<p align="center">
  <img src="docs/drawings/model-compare-final.png" width="780" alt="Side-by-side final comparison of gpt-6.3-astra, gpt-6.1-sol, and gpt-6.1-terra">
</p>

<p align="center"><sub>Round-1 initial drafts: <a href="docs/drawings/model-compare-init.png">docs/drawings/model-compare-init.png</a></sub></p>

| Prompt | Model | Time | Strokes (init → final) | Colors | Visual review |
| --- | --- | ---: | :---: | ---: | --- |
| Cute bunny holding a carrot | `auto/gpt-6.3-astra` | 123.0s | `42 → 81` | 10 | 2 rounds (recovered from 1 `JSONDecodeError`): +47 / ~6 / -3 |
| Cute bunny holding a carrot | `auto/gpt-6.1-sol` | 42.5s | `46 → 46` | 10 | Approved round 1 (no edits) |
| Cute bunny holding a carrot | `auto/gpt-6.1-terra` | 27.0s | `28 → 28` | 8 | Approved round 1 (no edits) |
| Orange tabby cat with red scarf | `auto/gpt-6.3-astra` | 113.9s | `50 → 114` | 9 | 2 rounds: +64 / ~4 / -0 |
| Orange tabby cat with red scarf | `auto/gpt-6.1-sol` | 85.9s | `46 → 46` | 10 | 2 rounds: fixed 1 tail-root stroke |
| Orange tabby cat with red scarf | `auto/gpt-6.1-terra` | 123.5s | `46 → 46` | 8 | Approved round 1 (no edits) |

**How to pick a model:**
- **Best overall split**: Keep the main planner (**Settings → General**) fast and cheap (`deepseek:deepseek-flash`), and point **`paint_provider`** (**Settings → Painting**) specifically at **`gpt-6.3-astra`**. The biggest gap is self-critique — it adds paw pads, leaf veins, and ground shadows to the bunny, and drops 64 extra strokes to fill the tabby's fur, blush, and scarf weave.
- **Fast, clean line art**: **`gpt-6.1-sol`** finishes in 42–86s with steady proportions and expressions, though it tends to sign off early instead of adding broad color fills.
- **Skip `gpt-6.1-terra` for dedicated drawing**: Acceptable for quick simple shapes, but on the scarf cat it spent longer than `6.3-astra` (123.5s), left unclosed ears and tangled paws, and still approved its own round-1 draft. It remains fine as a fast desktop planner.
- **Keep `paint_mode=auto`**: Uses your `/v1/images/generations` model when configured and healthy, and falls back to freehand strokes automatically if the image endpoint fails or returns `502`.

---

## Freedive vs. Upstream Freefall

| Capability | Upstream Freefall | Freedive for Windows |
| --- | --- | --- |
| **Platform** | macOS 14+ primary (Windows & Linux in preview since v0.3.0) | **Windows-first native architecture** (Windows 10/11, PySide6 + Win32 + UIA + WinRT OCR + DPAPI + standalone x64 MSI) |
| **Latency** | Multi-turn VLM round trips for most tasks (3–15 s) | **Zero-LLM local fast paths (2–9 ms measured)** + warm GPU speculative decoding (**320 ms** short dictation) + 0.06 s active capture |
| **Full-Duplex Voice** | Half-duplex (mutes mic during TTS; drops speech when busy) | **Full-duplex**: WASAPI loopback + WebRTC AEC; keeps mic open during TTS, instant speech barge-in, intent-gated preemption immune to sneezes/chatter |
| **Speech Input (STT)** | Single STT pipeline | **12 presets**: built-in offline **Faster-Whisper** & **Qwen3-ASR (`0.6B`/`1.7B`)**, Doubao Seed-ASR 2.0, Groq, OpenAI, Gemini, SenseVoiceSmall, Windows offline speech |
| **Speech Output (TTS)** | Fixed default voice | **Switchable multi-engine TTS**: select any installed Windows SAPI5 voice, tune speech rate, live preview, or switch to **OpenAI-compatible neural TTS** with automatic offline fallback |
| **Desktop Grounding** | Screenshot-first | **Screenshot + UIA tree (120 controls, `rclick #N`, `[selected]`, auto popup injection) + `open_windows` + WinRT OCR**, **Before/After 2-frame comparison**, auto ROI crop, and optional `FREEFALL_FRAME_GRID=1` ruler |
| **Q&A Experience** | Questions risk accidental desktop clicks | **Read-only Q&A mode** with `inspect` zoom, 6-turn conversation context, copyable **Assistant Reply Card**, and no phantom pointers on pure chat/jokes |
| **Custom Vocabulary & Phonetics** | None | **Dynamic installed-app ASR hotwords** (Whisper + Doubao `corpus.context`) + **3-tier Mandarin fuzzy phonetic matcher** + suffix stripping + **Interactive Vocabulary Manager** |
| **Window Safety** | Blind `alt+f4` clicks | General **`close "App"` (`WM_CLOSE`)** across multiple windows + protected IDE/assistant guard (`Antigravity`/`Freedive`) + live foreground check + single `alt+f4` per turn |
| **Painting Engine** | Raw mouse drags only | **Multi-mode Painting Studio**: freehand, generated reference, **local image underlay**, diagrams, multi-round visual review, auto coloring & symmetric eye recoloring |
| **Multi-Step Execution** | Rigid 5-click aborts | Event-driven `_settle()` & popup wakeup (`~21 ms`), full-duplex **`run.steer`**, prefix-cache telemetry (`cached_tokens` / `cache_hit_ratio`), **checkpoint resume**, and native Calculator verification |
| **Files & System** | Minimal `open` | Drives, shell folders & nested paths; **configurable File Search** (Auto / Everything / Explorer / Built-in local directory search); **40+ Windows Settings**, admin tools & volume controls |

---

## Latency Architecture

1. **Deterministic Local Fast Paths (2–9 ms measured)**: App launches, drives & local folders, 40+ Windows Settings pages, web search, Windows Calculator (native UIA button input + result readback verification), local file search, system volume/hotkeys, focused dictation (with automatic browser combobox focusing & visual fallback), and in-place Paint recoloring all execute locally with zero LLM round trips.
2. **Warm GPU Voice Inference & Speculative Pre-Decoding**: Local Whisper / Qwen3-ASR models stay resident in VRAM; speculative pre-decoding triggers at 40 ms / 120 ms silence so short dictation finishes endpointing in as little as **320 ms** while pre-verifying the target input box.
3. **Fast Window Grounding & Tight Vision Loop**: Skips `EnumWindows` when the target window is already focused; active screenshot cadence drops to **0.06 s**; standard action settle wait is **0.22 s**; action completion immediately triggers fresh frame capture & UIA sync; planner defaults to `reasoning_effort=none` for minimal TTFT.

> **Measured End-to-End Local Routing Latency (Windows 11 + DeepSeek Flash)**: Open Downloads **2 ms** · Recolor Eyes **3 ms** · Open Bluetooth Settings / Local File Search **4 ms** · Calculator `38×5` **9 ms** (verified `190`) · Read-Only Screen Q&A **1,087 ms** (zero accidental clicks).

---

## Quick Start (3-Minute Setup)

> [!IMPORTANT]
> **Read this first: using cloud speech requires configuring MORE THAN ONE model API!**
> Freedive splits screen reasoning and speech recognition into separate modules — **a single chat LLM API key is NOT enough for cloud voice**:
>
> | Role | Required? | Where to Set | Recommended Option |
> | --- | --- | --- | --- |
> | **1. Main Brain (Planner · Vision LLM API)** | **Yes** | **Settings → General** | Sees your screen and plans actions. Recommended: **`DeepSeek V4.1 Flash`** (`deepseek:deepseek-flash`) or **`GPT-6.1 Terra`** with `reasoning_effort=none`. |
> | **2. Speech-to-Text (STT · Cloud Voice API)** | **Yes (for voice)** | **Settings → Voice** | **Must be configured with a 2nd separate API key when using cloud STT!** Top pick: **Doubao Seed-ASR 2.0** (`DOUBAO_ASR_TOKEN`, ~300–500 ms). Alternatives: Groq / OpenAI / Gemini / SenseVoiceSmall. (NVIDIA GPU users can switch to local Whisper / Qwen3-ASR with no 2nd key.) |
> | **3. Text-to-Speech (TTS · Voice Reply)** | **No key needed** | **Settings → Voice** | Upgraded in v0.2.1 to **Microsoft Neural Edge TTS** (default `zh-CN-XiaoxiaoNeural`, plus Yunxi/Xiaoyi/Aria/Guy), **free with no API key** and automatic SAPI5 offline fallback. Only OpenAI-compatible cloud TTS requires a key. |
> | **4. Painting / Image API** | Optional | **Settings → Painting** | Leave blank to reuse the Main Brain; set **`gpt-6.3-astra`** here while keeping `deepseek-flash` as the main planner for the best freehand art (see comparison in section 6 above). |
>
> **Easiest recommended combo (2 API keys total)**: `Main Brain = DeepSeek V4.1 Flash key` + `Cloud STT = Doubao Seed-ASR 2.0 key` + `TTS = free Microsoft Neural Voice`.

### 1. Install & Launch
- **Standalone MSI Installer (Recommended)**: Download `Freedive-Windows-0.2.8-x64.msi` from [Releases](https://github.com/wawo-123/freedive/releases) and run it (CPython 3.13 + Edge Neural TTS + native runtime bundled).
- **Run from Source**:
  ```powershell
  git clone https://github.com/wawo-123/freedive.git
  cd freedive
  uv sync --locked --python 3.13
  .\start_freedive.bat
  ```

### 2. Voice Input & Output Setup (Important for Best Experience!)

> **Why voice model choice matters**: Speech recognition accuracy & latency determine ~80% of how responsive Freedive feels. If you experience sluggish or inaccurate dictation (especially on CPU-only PCs without an NVIDIA GPU), **switch to Doubao Seed-ASR 2.0 first** — it delivers the highest Chinese / mixed CN-EN accuracy (~300–500 ms response) with a single API Key.

#### Recommended #1: Doubao Seed-ASR 2.0 (`doubao:volc.seedasr.sauc.duration`) — Step-by-Step Key Guide
1. Open the Volcengine Speech Console: https://console.volcengine.com/speech/app (register and complete personal verification if you don't have an account yet).
2. In the left sidebar, go to **语音识别 (Speech Recognition) → 豆包流式语音识别模型 2.0 (BigModel Streaming ASR 2.0)** and enable the service / claim the free trial quota (Resource ID: `volc.seedasr.sauc.duration`).
3. Create an application, open its **API Key Management / Credentials**, and copy the **API Key**.
4. Open Freedive **Settings → Voice**:
   - Set **Speech Recognition Preset** to **`豆包语音 Seed-ASR 2.0`** (`doubao:volc.seedasr.sauc.duration`).
   - Paste your API Key into **`DOUBAO_ASR_TOKEN`**.
   - Leave **`DOUBAO_ASR_APP_ID` blank** (Seed-ASR 2.0 single-key auth sends `X-Api-Key`; only fill App ID if you are using a legacy App ID + Access Token app).
   - Click **Save** and hold `F8` (or toggle Real-Time Listening) to test!

> Other fast cloud STT presets are also supported: Groq Whisper Turbo (`groq:whisper-large-v3-turbo`), OpenAI (`openai:gpt-4o-mini-transcribe`), Gemini (`gemini:gemini-2.5-flash`), and SenseVoiceSmall via OpenAI-compatible endpoints.

#### Offline Voice I/O (Best with an NVIDIA GPU)
- **Offline Speech Output (TTS)**: Uses **Windows SAPI5 offline speech** out of the box with zero API keys. Under **Settings → Voice**, switch between any installed system voice, adjust speech rate, preview audio live, or switch to **OpenAI-compatible neural TTS** (with automatic offline fallback).
- **Offline Speech Input (STT)**: Select a local preset under **Settings → Voice** and **Freedive's built-in inference engine downloads and caches weights automatically** (an NVIDIA GPU is strongly recommended; CPU-only machines should prefer Doubao / Groq cloud STT). Direct download URLs (set `HF_ENDPOINT=https://hf-mirror.com` for China mirror acceleration):

| Offline STT Model | Preset Value | VRAM | Hugging Face (Official) | HF-Mirror |
| --- | --- | --- | --- | --- |
| **Qwen3-ASR 0.6B (Best Offline ZH/EN/Dialects)** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B (High-Accuracy Flagship)** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Faster-Whisper small (Lightweight Default)** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Windows Offline Speech** | `windows:zh-CN` | 0 (CPU) | Built into Windows | Built into Windows |

### 3. Connect Your Main AI Planner ("Brain")
- Open **Settings → General**, select a vision-capable model, enter your API key (encrypted locally via Windows DPAPI), and keep **Reasoning Effort** at `none` for minimal latency.
- **Models Verified in Our Live Demos**: During development and the live 3m55s demo recordings, the primary desktop planner models tested were **`GPT-6.1 Terra`** and **`DeepSeek V4.1 Flash`** (`deepseek:deepseek-flash`), which provide fast multimodal grounding and accurate multi-step planning.
- You can also connect **OpenAI**, **DeepSeek**, **Gemini**, **Anthropic**, **OpenRouter**, **local ChatGPT Codex login**, or any OpenAI-compatible API endpoint.
- *Optional air-gapped local vision models*: Freedive also works with [Ollama](https://ollama.com/download) (`ollama:qwen2.5vl:7b`) and [LM Studio](https://lmstudio.ai/).
- *Optional full-disk file indexer*: [Everything](https://www.voidtools.com/downloads/) (or use Windows Explorer / built-in local directory search in **Settings → General**).

---

## Support & Sponsorship

If Freedive saves you time or helps your workflow, you can support ongoing Windows development in any of these ways:

- **Star & Share**: Give the repo a ⭐ Star on GitHub or share the demo with friends using Windows.
- **Direct Sponsorship / Custom Deployment / Commercial Licensing**: Click the **Sponsor** button at the top of this repository or open a [Commercial / Support Inquiry](https://github.com/wawo-123/freedive/issues/new?template=commercial.yml).

---

## Related Links

Independent projects maintained by `@wawo-123` (not required to run Freedive):

- **Online Utilities**: [veryusefultools.com](https://veryusefultools.com) — a standalone collection of everyday online tools.
- **Queqiao AI API Relay**: [queqiaozhongzhuan.top](https://queqiaozhongzhuan.top) — an OpenAI-compatible API relay *(please check the site's live model list for currently available models; it does not yet carry every provider such as the full DeepSeek lineup)*.

---

## License & Attribution

Developed and maintained by **@wawo-123**, built on [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall).

> **Dual-Licensed: GNU AGPL-3.0 (OSI-Approved Open Source) + Commercial License**

- Original code, improvements, documentation, and UI assets are open-source under the **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** — free to use, study, modify, and share with attribution to `@wawo-123`.
- Need to integrate or redistribute Freedive in a proprietary / closed-source commercial product or service without AGPL-3.0 copyleft obligations? See **[COMMERCIAL.md](COMMERCIAL.md)** for a commercial license.
- Upstream Freefall code remains under its [MIT License](LICENSE-UPSTREAM); third-party notices are listed in [NOTICE.md](NOTICE.md).
