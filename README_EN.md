<div align="center">

# Freedive for Windows

**High-Speed Full-Duplex Voice & Real-Time Desktop AI Agent Engineered for Windows**

[中文](README.md) · **English** · [Windows Guide (EN)](README_WINDOWS_EN.md) · [Releases](https://github.com/wawo-123/freedive/releases) · [Personal Free License](LICENSE) · [Commercial Licensing](COMMERCIAL.md)

<p>
  <a href="https://github.com/wawo-123/freedive/releases"><img alt="Windows x64 MSI" src="https://img.shields.io/badge/Windows%2011%2F10-x64%20MSI-0284c7?style=for-the-badge"></a>
  <img alt="Full-Duplex Voice" src="https://img.shields.io/badge/Voice-Full--Duplex%20AEC-059669?style=for-the-badge">
  <img alt="Offline Ready" src="https://img.shields.io/badge/Offline-Whisper%20%7C%20Qwen3--ASR%20%7C%20Ollama-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Personal%20Free%20%7C%20Commercial%20Authorized-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive floating bar showing live full-duplex listening, mic meter, and verified results">

</div>

---

**Freedive for Windows** is a deeply re-engineered, high-performance Windows desktop voice-and-vision agent created by **@wawo-123**, built on top of [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) and massively extended across latency, full-duplex audio, desktop grounding, drawing, file/system automation, and offline deployment.

| Live Captions & Intent Preview | Verified Execution Receipt |
| --- | --- |
| ![Live voice captions](docs/listening.png) | ![Verified calculator receipt](docs/receipt.png) |

---

## Freedive vs. Upstream Freefall

| Capability | Upstream Freefall | Freedive for Windows |
| --- | --- | --- |
| **Platform** | macOS only (Swift / Quartz / AX) | **Native Windows 10/11 stack** (PySide6 + Win32 + UIA + WinRT OCR + DPAPI + standalone x64 MSI installer) |
| **End-to-End Speed** | Multi-turn VLM round trips for almost every request (3–15 s) | **Zero-LLM millisecond local fast paths + speculative decoding**: measured **2–9 ms** for local commands, **320 ms** fast dictation cutoff, **~1.0 s** grounded Q&A |
| **Full-Duplex Voice** | Half-duplex (mutes mic during TTS; drops new speech while busy) | **True full-duplex**: live WASAPI loopback + WebRTC AEC; keeps mic open during TTS, instant speech barge-in to halt TTS, and intent-gated mid-task preemption immune to sneezes/chatter |
| **Speech Engines (STT)** | Single speech pipeline | **12 local & cloud presets**: Faster-Whisper (`small`/`medium`/`large-v3-turbo`), **Qwen3-ASR 0.6B/1.7B**, Doubao Seed-ASR 2.0, Groq Whisper Turbo, OpenAI, Gemini, SenseVoiceSmall, Windows offline STT |
| **Real-Time Desktop Understanding** | Screenshot + limited accessibility | **Vision + UIA control tree (120 elements) + foreground window title + non-password field values + WinRT OCR**, with immediate post-action frame refresh |
| **Question Input & On-Screen Q&A** | Questions risk triggering unwanted mouse clicks | **Dedicated read-only Q&A mode**: auto-detects screen & general questions, supports `inspect` zoom, 6-turn Q&A memory, and a copyable **Assistant Reply Card** in the main panel |
| **Custom Vocabulary / Accent Repair** | None | **Interactive Vocabulary Manager** with one-click voice recording ("Record"), longest-match replacement, and strict dictation-body protection |
| **AI Painting Engine** | Raw mouse drags only | **Multi-mode Painting Studio**: freehand brushwork, reference-image decomposition, **local reference underlay overlay**, flowchart renderer, multi-round visual review, blank-canvas guard, auto line-art coloring & **paired-eye precision recoloring** |
| **Multi-Step Execution & Reliability** | Easily aborted by rigid 5-click caps | Removes naive click/`el_press` count aborts, keeps visual no-change stall detection + undo protection, adds **checkpoint resume ("continue")** and verified native Calculator button input |
| **Local Folders, File Search & PC Settings** | Minimal basic `open` | **Drive letters, shell folders, nested paths**; **user-configurable File Search** (Auto / Everything with custom exe / Windows Explorer / built-in local fast scan); **40+ `ms-settings:` pages**, admin tools, volume & OS hotkeys |

---

## Key Engineering Improvements

### 1. Why Freedive Is Dramatically Faster

Freedive uses a **four-layer latency architecture** instead of waiting on a VLM for every step:

1. **Zero-LLM Deterministic Fast Paths (2–9 ms measured)**: Launching apps, opening drives/local folders, 40+ Windows Settings pages, web search, native Windows Calculator automation with result verification, local file search, system volume/hotkeys, focused dictation, and in-place Paint recoloring all run locally with **zero network round trips and zero token cost**.
2. **Warm GPU STT Sharing & Speculative Endpointing**: A single warm Whisper/Qwen3-ASR instance serves live captions and final decoding; speculative decoding begins 40–120 ms into a pause, cutting short dictation latency down to **320 ms** while pre-binding the target input box.
3. **Foreground Fast Paths & Tight Capture Cadence**: Already-focused windows bypass `EnumWindows`; active capture interval drops to **0.06 s**; fast actions settle in **0.22 s**; every completed command immediately wakes the frame & UIA pipeline.
4. **Low-TTFT Model Defaults**: Configurable `reasoning_effort` (default `none`) eliminates unnecessary thinking overhead for interactive UI control.

> **Measured local E2E timings (Windows 11 + DeepSeek Flash)**:
> - Open Downloads folder: **2 ms** · Recolor cartoon eyes blue: **3 ms** · Open Bluetooth settings / Find local file: **4 ms** · Calculator `38×5` (native buttons + verified readback `190`): **9 ms** · Live read-only Q&A: **1,087 ms** (zero mouse clicks).

---

### 2. True Full-Duplex Voice & Acoustic Echo Cancellation

- Captures Windows default render output via **WASAPI Loopback** and cancels playback echo locally using **WebRTC AEC** before speech detection (reference audio stays strictly in RAM).
- When AEC is active, the microphone stays live during TTS playback; near-end voice onset immediately cuts off TTS (`on_tts_barge_in`).
- While a task is running, clear spoken commands, corrections, or questions preempt the active task cleanly (bumping `input_generation` to halt background workers), while coughs, sneezes, and background chatter are safely ignored.

---

### 3. Multi-Mode Painting Studio (with Local Underlay & In-Place Recoloring)

- Supports **Freehand**, **Generated Reference**, **Local Image Reference Underlay** (pick any local image to trace/decompose offline without uploading your canvas), and **Diagram/Flowchart** modes.
- Multi-round visual preview verification (1–5 rounds), blank-canvas first-stroke guard, non-blocking Win11 Paint custom-color entry (~0.6 s per RGB color), automatic enclosed-region fill, and symmetric paired-eye recoloring with pixel verification.

---

## Quick Start

### Option 1: Standalone Windows MSI Installer (Recommended)

1. Download `Freedive-Windows-0.1.0-x64.msi` from [GitHub Releases](https://github.com/wawo-123/freedive/releases) and run the installer (bundles CPython 3.13 + all native Windows runtime components).
2. Launch **Freedive** from the Start Menu or Desktop. Press **F8** to talk, toggle **Live** on the floating bar for hands-free full-duplex mode, or double-tap **Esc** at any time for an instant emergency stop.

### Option 2: Run from Source

Requires **Windows 10/11 x64, Python 3.13, Git, and [uv](https://docs.astral.sh/uv/)**:

```powershell
git clone https://github.com/wawo-123/freedive.git
cd freedive
uv sync --locked --python 3.13
.\start_freedive.bat
```

CLI & MCP Server:

```powershell
uv run freedive doctor
uv run freedive run --dry-run --provider fake:demo --text "demo"
uv run freedive mcp
```

---

## Offline Third-Party Models & Download Links

Run Freedive **100% offline** (local STT + local Vision LLM + offline Windows SAPI5 TTS) with zero API fees:

### Offline Speech-to-Text (STT)

| Model | Setting Value | VRAM | Hugging Face (Official) | Mirror (China / HF-Mirror) |
| --- | --- | --- | --- | --- |
| **Faster-Whisper small (Default)** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Qwen3-ASR 0.6B (Strong ZH/EN/Dialects)** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B (Offline Flagship)** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |

### Offline Vision / Chat Output Models (Planner & Q&A)

| Runtime / Model | Official Download | Setup Command & Freedive Config |
| --- | --- | --- |
| **Ollama (Recommended)** | https://ollama.com/download | `ollama pull qwen2.5vl:7b` → set Planner to `ollama:qwen2.5vl:7b` |
| **Qwen2.5-VL 7B (Main Offline VLM)** | https://ollama.com/library/qwen2.5vl | `ollama pull qwen2.5vl:7b` (8 GB+ VRAM recommended) |
| **Qwen2.5-VL 3B (Lightweight VLM)** | https://ollama.com/library/qwen2.5vl:3b | `ollama pull qwen2.5vl:3b` (~4 GB VRAM) |
| **LM Studio** | https://lmstudio.ai/ | Start Local Server with any Vision GGUF → set Planner to `lmstudio:<model>` |
| **Windows SAPI5 TTS (Built-in)** | Included with Windows | Offline out of the box; zero API key required |

### Companion Tools & Featured Resources

- **Everything (Optional Instant File Indexer)**: https://www.voidtools.com/downloads/ — configurable in **Settings → General → File Search Tool** alongside Windows Explorer and Built-in Local Fast Scan.
- **Useful Online Tools**: [veryusefultools.com](https://veryusefultools.com)
- **Queqiao AI API Relay**: [queqiaozhongzhuan.top](https://queqiaozhongzhuan.top)

---

## License & Attribution

**Freedive for Windows** is developed by **@wawo-123** as an independent Windows community evolution of [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall).

> **Source-Available · Free for Personal Noncommercial Use (Attribution to `@wawo-123` Required) · Commercial Use Requires Prior Written Authorization**

- Personal learning, personal desktop use, modification, and free noncommercial sharing are free under the [Freedive for Windows Personal Noncommercial License 1.0](LICENSE) — you must keep copyright & attribution notices (`@wawo-123`) and indicate your changes.
- Any commercial use (internal business deployment, paid client work, commercial integration, paid/ad-supported hosting, or commercial redistribution) requires **prior written permission from `@wawo-123`**. See [COMMERCIAL.md](COMMERCIAL.md).
- Original upstream Freefall code remains under its [MIT License](LICENSE-UPSTREAM). Third-party components retain their respective licenses ([NOTICE.md](NOTICE.md)).
