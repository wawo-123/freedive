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
  <img alt="Offline Voice" src="https://img.shields.io/badge/Offline%20Voice-Whisper%20%7C%20Qwen3--ASR%20%7C%20SAPI5-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/License-AGPL--3.0%20%7C%20Commercial-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive floating bar showing live full-duplex listening, mic meter, and verified results">

</div>

---

## Overview

**Freedive** is a native **Windows desktop AI agent** developed by **@wawo-123**, re-engineered for Windows-first workflows beyond upstream [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) (macOS-first, with Windows & Linux in preview since v0.3.0). It combines **2–9 ms deterministic local fast paths**, **full-duplex voice interaction (WASAPI loopback + WebRTC AEC + barge-in)**, **12 local/cloud speech recognition presets**, **switchable TTS engines and voices (Windows SAPI5 voices & OpenAI-compatible neural TTS)**, **real-time UIA + OCR desktop grounding with read-only on-screen Q&A**, **custom vocabulary/accent normalization**, a **multi-mode Painting Studio (freehand, local reference underlay, multi-round visual review & in-place recoloring)**, **resumable multi-step execution**, **configurable local file search**, and **40+ direct Windows Settings shortcuts** in a standalone x64 MSI installer.

| Live Captions & Intent Preview | Verified Execution Receipt |
| --- | --- |
| ![Live voice captions](docs/listening.png) | ![Verified calculator receipt](docs/receipt.png) |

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

---

## Freedive vs. Upstream Freefall

| Capability | Upstream Freefall | Freedive for Windows |
| --- | --- | --- |
| **Platform** | macOS 14+ primary (Windows & Linux in preview since v0.3.0) | **Windows-first native architecture** (Windows 10/11, PySide6 + Win32 + UIA + WinRT OCR + DPAPI + standalone x64 MSI) |
| **Latency** | Multi-turn VLM round trips for most tasks (3–15 s) | **Zero-LLM local fast paths (2–9 ms measured)** + warm GPU speculative decoding (**320 ms** short dictation) + 0.06 s active capture |
| **Full-Duplex Voice** | Half-duplex (mutes mic during TTS; drops speech when busy) | **Full-duplex**: WASAPI loopback + WebRTC AEC; keeps mic open during TTS, instant speech barge-in, intent-gated preemption immune to sneezes/chatter |
| **Speech Input (STT)** | Single STT pipeline | **12 presets**: built-in offline **Faster-Whisper** & **Qwen3-ASR (`0.6B`/`1.7B`)**, Doubao Seed-ASR 2.0, Groq, OpenAI, Gemini, SenseVoiceSmall, Windows offline speech |
| **Speech Output (TTS)** | Fixed default voice | **Switchable multi-engine TTS**: select any installed Windows SAPI5 voice, tune speech rate, live preview, or switch to **OpenAI-compatible neural TTS** with automatic offline fallback |
| **Desktop Grounding** | Screenshot-first | **Screenshot + UIA tree (120 controls) + active window title + non-password values + WinRT OCR**, instant post-action frame refresh |
| **Q&A Experience** | Questions risk accidental desktop clicks | **Read-only Q&A mode** with `inspect` zoom, 6-turn conversation context, and a copyable **Assistant Reply Card** |
| **Custom Vocabulary** | None | **Interactive Vocabulary & Accent Manager** with one-click voice recording and dictation-body protection |
| **Painting Engine** | Raw mouse drags only | **Multi-mode Painting Studio**: freehand, generated reference, **local image underlay**, diagrams, multi-round visual review, auto coloring & symmetric eye recoloring |
| **Multi-Step Execution** | Rigid 5-click aborts | Removes rigid click/`el_press` count stops while keeping visual no-change detection, undo protection, **checkpoint resume**, and native Calculator verification |
| **Files & System** | Minimal `open` | Drives, shell folders & nested paths; **configurable File Search** (Auto / Everything / Explorer / Built-in local directory search); **40+ Windows Settings**, admin tools & volume controls |

---

## Quick Start

### 1. Install & Launch
- **Standalone MSI Installer (Recommended)**: Download `Freedive-Windows-0.2.0-x64.msi` from [Releases](https://github.com/wawo-123/freedive/releases) and run it (CPython 3.13 + native runtime bundled).
- **Run from Source**:
  ```powershell
  git clone https://github.com/wawo-123/freedive.git
  cd freedive
  uv sync --locked --python 3.13
  .\start_freedive.bat
  ```

### 2. Voice Input & Output Setup (Recommended: Doubao Seed-ASR 2.0)

> Speech recognition quality & latency drive ~80% of the day-to-day experience. For the highest Chinese / mixed CN-EN accuracy (~300–500 ms, especially on CPU-only PCs), **prioritize Doubao Seed-ASR 2.0 (`doubao:volc.seedasr.sauc.duration`)**:
> 1. Open Volcengine Speech Console: https://console.volcengine.com/speech/app (register & verify).
> 2. Go to **语音识别 → 豆包流式语音识别模型 2.0**, enable the service / claim free trial quota (`volc.seedasr.sauc.duration`).
> 3. Create an app and copy its **API Key**.
> 4. In Freedive **Settings → Voice**, select **`豆包语音 Seed-ASR 2.0`**, paste the key into **`DOUBAO_ASR_TOKEN`**, leave **`DOUBAO_ASR_APP_ID` blank**, and save.

- **Offline Speech Output (TTS)**: Uses **Windows SAPI5 offline speech** out of the box with zero API keys (switch voices/rate under **Settings → Voice**, or switch to OpenAI-compatible neural TTS).
- **Offline Speech Input (STT, NVIDIA GPU recommended)**: Select a local preset under **Settings → Voice** and weights download automatically (`HF_ENDPOINT=https://hf-mirror.com` supported):

| Offline STT Model | Preset Value | VRAM | Hugging Face (Official) | HF-Mirror |
| --- | --- | --- | --- | --- |
| **Qwen3-ASR 0.6B (Best Offline ZH/EN/Dialects)** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B (High-Accuracy Flagship)** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Faster-Whisper small (Lightweight Default)** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Windows Offline Speech** | `windows:zh-CN` | 0 (CPU) | Built into Windows | Built into Windows |

### 3. Connect Your Main AI Planner ("Brain")
- Open **Settings → General**, select a vision-capable model, enter your API key (encrypted locally via Windows DPAPI), and keep **Reasoning Effort** at `none` for lowest latency.
- **Models Verified in Our Live Demos**: **`GPT-6.1 Terra`** and **`DeepSeek V4.1 Flash`** (`deepseek:deepseek-flash`) were the primary desktop planner models tested during development and live demo recordings.
- Also compatible with **OpenAI**, **DeepSeek**, **Gemini**, **Anthropic**, **OpenRouter**, **local ChatGPT Codex login**, [Ollama](https://ollama.com/download), [LM Studio](https://lmstudio.ai/), and [Everything](https://www.voidtools.com/downloads/) (optional).

---

## Related Links

Independent sites maintained by `@wawo-123` (optional, not required to run Freedive):
- **Online Utilities**: [veryusefultools.com](https://veryusefultools.com)
- **Queqiao AI API Relay**: [queqiaozhongzhuan.top](https://queqiaozhongzhuan.top) *(OpenAI-compatible relay; check the site for currently available models — does not yet include every provider such as the full DeepSeek lineup)*

---

## License & Attribution

Developed and maintained by **@wawo-123**, built on [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall).

> **Dual-Licensed: GNU AGPL-3.0 (OSI-Approved Open Source) + Commercial License**

- Original code, improvements, documentation, and UI assets are open-source under the **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** — free to use, study, modify, and share with attribution to `@wawo-123`.
- Need to integrate or redistribute Freedive in a proprietary / closed-source commercial product or service without AGPL-3.0 copyleft obligations? See **[COMMERCIAL.md](COMMERCIAL.md)** for a commercial license.
- Upstream Freefall code remains under its [MIT License](LICENSE-UPSTREAM); third-party notices are listed in [NOTICE.md](NOTICE.md).
