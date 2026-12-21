<div align="center">

# Freedive for Windows

**High-Speed Full-Duplex Voice & Real-Time Desktop AI Agent for Windows**  
**为 Windows 深度重构的高速全双工语音与实时桌面 AI 助手**

[中文首页](README.md) · **English** · [Windows Guide (EN)](README_WINDOWS_EN.md) · [中文使用手册](README_WINDOWS.md) · [Releases](https://github.com/wawo-123/freedive/releases) · [License](LICENSE) · [Commercial](COMMERCIAL.md)

<p>
  <a href="https://github.com/wawo-123/freedive/releases"><img alt="Windows x64 MSI" src="https://img.shields.io/badge/Windows%2011%2F10-x64%20MSI-0284c7?style=for-the-badge"></a>
  <img alt="Full-Duplex Voice" src="https://img.shields.io/badge/Voice-Full--Duplex%20AEC-059669?style=for-the-badge">
  <img alt="Offline Voice" src="https://img.shields.io/badge/Offline%20Voice-Whisper%20%7C%20Qwen3--ASR%20%7C%20SAPI5-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Personal%20Free%20%7C%20Commercial%20Authorized-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive floating bar showing live full-duplex listening, mic meter, and verified results">

</div>

---

**Freedive** is a deeply re-engineered native **Windows desktop AI agent** built by **@wawo-123** on top of macOS-only [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall). It dramatically cuts end-to-end latency with deterministic local fast paths (**2–9 ms**), adds **true full-duplex voice (WASAPI loopback + WebRTC AEC)**, supports **12 local & cloud STT models**, fuses **vision + UIA + OCR** for real-time desktop understanding and read-only on-screen Q&A, includes **custom vocabulary/accent repair**, introduces a **multi-mode Painting Studio (with local image underlay & in-place recoloring)**, and ships with **configurable file search**, **40+ direct Windows Settings shortcuts**, and a **standalone x64 MSI installer**.

| Live Captions & Intent Preview | Verified Execution Receipt |
| --- | --- |
| ![Live voice captions](docs/listening.png) | ![Verified calculator receipt](docs/receipt.png) |

---

## Freedive vs. Upstream Freefall

| Area | Upstream Freefall | Freedive for Windows |
| --- | --- | --- |
| **Platform** | macOS only | **Native Windows 10/11** (PySide6 + Win32 + UIA + WinRT OCR + DPAPI + standalone MSI installer) |
| **Speed** | Multi-turn VLM wait for almost everything (3–15 s) | **Zero-LLM local fast paths (2–9 ms measured)** + warm GPU speculative decoding (**320 ms** short dictation) + 0.06s active capture |
| **Full-Duplex Voice** | Half-duplex | **True full-duplex**: WASAPI loopback + WebRTC AEC; mic stays live during TTS, instant speech barge-in, intent-gated preemption immune to sneezes/chatter |
| **Speech Engines (STT)** | Single STT path | **12 presets**: built-in offline **Faster-Whisper** & **Qwen3-ASR 0.6B/1.7B**, Doubao Seed-ASR 2.0, Groq, OpenAI, Gemini, SenseVoiceSmall, Windows offline STT |
| **Live Desktop Grounding** | Screenshot-first | **Screenshot + UIA tree (120 controls) + active window title + field values + WinRT OCR**, instant post-action refresh |
| **Q&A Experience** | Questions risk accidental clicks | **Read-only Q&A mode** with `inspect` zoom, 6-turn memory, and a copyable **Assistant Reply Card** |
| **Custom Vocabulary** | None | **Interactive Vocabulary & Accent Editor** with one-click voice recording and dictation-body protection |
| **Painting Engine** | Basic mouse drags | **Multi-mode Painting Studio**: freehand, generated reference, **local reference underlay**, diagrams, multi-round visual review, auto coloring & paired-eye recoloring |
| **Multi-Step Execution** | Rigid 5-click aborts | Removes naive click/`el_press` count stops, keeps visual no-change guard + undo guard + **checkpoint resume** + native Calculator button verification |
| **Folders, Search & PC** | Minimal `open` | Drives/shell folders/nested paths; **configurable File Search** (Auto / Everything / Explorer / Built-in fast scan); **40+ Windows Settings**, admin tools & volume keys |

---

## Quick Start in 3 Simple Steps

### 1. Install & Launch
- **Standalone MSI Installer (Recommended)**: Download `Freedive-Windows-0.1.0-x64.msi` from [Releases](https://github.com/wawo-123/freedive/releases) and run it (CPython 3.13 + native runtime bundled).
- **From Source**:
  ```powershell
  git clone https://github.com/wawo-123/freedive.git
  cd freedive
  uv sync --locked --python 3.13
  .\start_freedive.bat
  ```

### 2. Offline Voice Input & Output (Built-in, Zero Extra Runtime)
- **Offline Speech Output (TTS)**: Uses **built-in Windows SAPI5 offline voices** out of the box — zero setup, zero API key.
- **Offline Speech Input (STT)**: Pick a preset in **Settings → Voice** and **Freedive's built-in engine downloads and caches the model automatically** (no external server needed). Direct download links if you prefer manual download (set `HF_ENDPOINT=https://hf-mirror.com` for China mirror acceleration):

| Offline STT Model | Setting Value | VRAM | Hugging Face (Official) | HF-Mirror |
| --- | --- | --- | --- | --- |
| **Faster-Whisper small (Default)** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Qwen3-ASR 0.6B (Strong ZH/EN/Dialects)** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B (Offline Flagship)** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Windows Offline Speech** | `windows:zh-CN` | 0 (CPU) | Built into Windows | Built into Windows |

### 3. Connect Your AI Model
- Open **Settings → General** and connect **DeepSeek** (`deepseek:deepseek-flash`), **OpenAI**, **Gemini**, **OpenRouter**, **local ChatGPT login**, or any OpenAI-compatible relay (keys stored locally with Windows DPAPI encryption).
- **Companion Tools & Featured Sites**:
  - **Useful Online Tools**: [veryusefultools.com](https://veryusefultools.com)
  - **Queqiao AI API Relay**: [queqiaozhongzhuan.top](https://queqiaozhongzhuan.top)
  - **Everything (Optional Instant File Indexer)**: https://www.voidtools.com/downloads/
- *(Advanced optional: if you want a 100% air-gapped local vision LLM, Freedive also works with [Ollama](https://ollama.com/download) or [LM Studio](https://lmstudio.ai/) — completely optional.)*

---

## License & Attribution

Created by **@wawo-123** as a Windows evolution of [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall).

> **Free for Personal Noncommercial Use (Attribution to `@wawo-123` Required) · Commercial Use Requires Prior Written Authorization**

- Personal learning, use, modification, and noncommercial sharing are free under [LICENSE](LICENSE) (preserve `@wawo-123` attribution and note changes).
- Business deployment, paid client work, product integration, and commercial redistribution require prior written permission — see [COMMERCIAL.md](COMMERCIAL.md).
- Upstream Freefall code remains under its [MIT License](LICENSE-UPSTREAM); third-party notices in [NOTICE.md](NOTICE.md).
