<div align="center">

# Freedive for Windows

**为 Windows 深度重构的高速全双工语音与实时桌面 AI 助手**  
**High-Speed Full-Duplex Voice & Real-Time Desktop AI Agent for Windows**

**中文首页** · [Full English README](README_EN.md) · [详细使用手册](README_WINDOWS.md) · [English Guide](README_WINDOWS_EN.md) · [Releases 下载](https://github.com/wawo-123/freedive/releases) · [个人免费许可](LICENSE) · [商用授权](COMMERCIAL.md)

<p>
  <a href="https://github.com/wawo-123/freedive/releases"><img alt="Windows x64 MSI" src="https://img.shields.io/badge/Windows%2011%2F10-x64%20MSI-0284c7?style=for-the-badge"></a>
  <img alt="Full-Duplex Voice" src="https://img.shields.io/badge/Voice-Full--Duplex%20AEC-059669?style=for-the-badge">
  <img alt="Offline Voice" src="https://img.shields.io/badge/Offline%20Voice-Whisper%20%7C%20Qwen3--ASR%20%7C%20SAPI5-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Personal%20Free%20%7C%20Commercial%20Authorized-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive 悬浮指令条展示实时全双工监听、音量指示与核对回执">

</div>

---

## 简介 / Overview

**中文**：**Freedive** 是由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 彻底重构并大幅超越的 **Windows 原生桌面智能体**。相比仅支持 macOS 的原版 Freefall，Freedive 实现了 **毫秒级本地直达提速（2–9 ms）**、**真·全双工语音打断（WASAPI + WebRTC AEC）**、**12 种本地/云端语音模型**、**实时桌面理解与只读看屏问答**、**自定义语义/口音词库**、**全新多模式绘图引擎（含本地底图叠加与原画双眼精准改色）**、**连续步骤与断点续做**，以及 **本地文件夹/可配置找文件/40+ 电脑设置直达**，并提供开箱即用的一键 Windows MSI 安装包。

**English**: **Freedive** is a high-speed native **Windows desktop AI agent** created by **@wawo-123**, deeply re-engineered beyond upstream macOS-only [freefall](https://github.com/walidboulanouar/freefall). It delivers **2–9 ms deterministic local fast paths**, **true full-duplex voice with WASAPI + WebRTC echo cancellation & barge-in**, **12 local/cloud speech engines (Whisper, Qwen3-ASR, Doubao, etc.)**, **real-time UIA + OCR desktop grounding & read-only on-screen Q&A**, **custom vocabulary/accent repair**, a **multi-mode Painting Studio (freehand, local image underlay, multi-round review & in-place recoloring)**, **resumable multi-step execution**, **configurable local file search**, and **40+ direct Windows Settings shortcuts** in a standalone x64 MSI installer.

| 说话时 · 实时字幕与预判 / Live Captions | 执行后 · 结果核对与回执 / Verified Receipt |
| --- | --- |
| ![实时语音字幕与音量反馈](docs/listening.png) | ![核对后的计算器执行回执](docs/receipt.png) |

---

## 对比原版 Freefall：全方位升级 / Freedive vs. Upstream Freefall

| 维度 / Dimension | 原版 Freefall / Upstream | Freedive for Windows（本版 / This Release） |
| --- | --- | --- |
| **系统平台 / OS** | 仅 macOS | **Windows 10/11 原生深度重构**（PySide6 + Win32 + UIA + WinRT OCR + DPAPI + 独立 MSI 安装包） |
| **速度 / Speed** | 几乎每步等视觉模型多轮往返（3–15 s） | **本地零模型直达（实测 2–9 ms）** + GPU 语音预解码（短句最快 **320 ms** 截断）+ 0.06s 活跃抓帧 |
| **全双工语音 / Full-Duplex** | 半双工（播报闭麦，忙时丢话） | **真·全双工**：WASAPI 回采 + WebRTC AEC；播报期持续监听、开口秒停 TTS、明确指令无缝插话接管且免疫喷嚏/闲聊 |
| **语音识别 / STT Models** | 单一路径 | **12 种预设**：离线 **Whisper (`small`/`medium`/`large-v3-turbo`)**、离线 **Qwen3-ASR (`0.6B`/`1.7B`)**、豆包 Seed-ASR 2.0、Groq、OpenAI、Gemini、SenseVoiceSmall、Windows 离线语音 |
| **实时桌面理解 / Grounding** | 纯截图为主 | **截图 + UIA 120 控件树 + 前台窗口标题 + 非密码控件值 + WinRT OCR**，动作完成即时抓帧 |
| **问答体验 / Q&A** | 容易误点屏幕 | **只读看屏/通用问答模式**：支持 `inspect` 放大细看、6 轮记忆、主面板可一键复制的 **AI 回复卡片** |
| **自定义语义 / Custom Vocab** | 无 | **可视化词汇/口音纠偏**：点「录一下」即可绑定专属映射，同时严格保护听写正文不被改写 |
| **绘图引擎 / Painting** | 仅靠模型盲拖线条 | **多模式绘图引擎**：自由运笔、参考图拆笔、**本地参考底图叠加**、流程图、多轮视觉复核、原画上色与**对称双眼精准改色** |
| **连续步骤 / Multi-Step** | 容易触发重复点击硬停 | 移除无意义的点击/控件次数硬停，保留画面无变化保护 + 绘画防误撤销 + **断点续做（「继续完成」）** + 计算器原生逐键核对与续算 |
| **文件与系统 / Files & PC** | 极少量打开 | 盘符/常用目录/嵌套路径直开；**可配置找文件**（自动 / Everything / 资源管理器 / 内置快搜）；**40+ 系统设置页**与音量/系统热键 |

---

## 为什么快这么多？/ Why So Fast?

1. **本地零模型直达（2–9 ms）**：打开应用/盘符/本地文件夹、40+ Windows 设置页、网页搜索、计算器（原生按钮输入+结果读回）、找文件、音量与系统热键、光标听写、画图双眼改色全部在本地直接完成，**不走大模型、0 网络延迟**。
2. **GPU 语音模型复用 + 投机预解码**：本地 Whisper / Qwen3-ASR 预热常驻显存，停顿 40ms/120ms 即开始预解码，短句听写最早 **320 ms** 结束收音。
3. **窗口快路径与紧缩节拍**：窗口已在前台时跳过枚举；活跃期截屏间隔 **0.06 s**；快速动作稳定等待 **0.22 s**；规划模型默认 `reasoning_effort=none` 压低首字延迟。

> **本机实测（Windows 11 + DeepSeek Flash）**：`打开下载文件夹` **2 ms** · `把眼睛涂成蓝色。` **3 ms** · `打开蓝牙设置` / `找本地文件` **4 ms** · `计算 38×5` **9 ms** · `全双工语音问答` **1,087 ms**（零误点）。

---

## 3 步快速开始 / Quick Start in 3 Steps

### 1. 安装并启动 / Install & Launch
- **一键安装包（推荐）**：前往 [Releases](https://github.com/wawo-123/freedive/releases) 下载 `Freedive-Windows-0.1.0-x64.msi` 双击安装（内置独立 Python 3.13 运行时，无需装环境）。
- **源码运行**：
  ```powershell
  git clone https://github.com/wawo-123/freedive.git
  cd freedive
  uv sync --locked --python 3.13
  .\start_freedive.bat
  ```

### 2. 配好离线语音输入 / 输出（免折腾，直接内置） / Offline Voice I/O (Built-in, Zero Setup)
- **离线语音输出 (TTS)**：直接调用 **Windows 自带 SAPI5 离线语音**，无需安装任何第三方软件或 API Key，安装完即可开口播报。
- **离线语音输入 (STT)**：在 **设置 → 语音** 直接选即可，**Freedive 内置本地推理引擎会自动下载并缓存模型**（无需装 Ollama 或额外服务）。如果国内网络慢，只需设置环境变量 `HF_ENDPOINT=https://hf-mirror.com`，或从下表手动下载：

| 离线语音模型 / Offline STT | 设置值 / Config | 显存 / VRAM | 官方源 (Hugging Face) | 国内加速镜像 (HF-Mirror) |
| --- | --- | --- | --- | --- |
| **Faster-Whisper small（默认·极速）** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium（均衡）** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Qwen3-ASR 0.6B（中文/方言强）** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B（开源旗舰）** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Windows 系统离线语音** | `windows:zh-CN` | 0 (CPU) | 系统自带，无需下载 | 系统自带，无需下载 |

> 也支持直接用云端语音识别：如 **豆包 Seed-ASR 2.0**（只需填 `DOUBAO_ASR_TOKEN` 单 Key）、Groq Whisper Turbo、OpenAI、Gemini 等。

### 3. 配置 AI 大脑模型 / Connect Your AI Model
- **最简单方式（推荐）**：打开 **设置 → 常规**，任选 **DeepSeek**（推荐 `deepseek:deepseek-flash`）、**OpenAI**、**Gemini**、**OpenRouter**、**本机 ChatGPT 登录**，或使用支持 OpenAI 兼容协议的中转站（填入 Base URL 与 API Key，本地 Windows DPAPI 加密保存）。
- **常用配套工具与资源 / Recommended Tools & Resources**：
  - **实用在线工具站**：[veryusefultools.com](https://veryusefultools.com)
  - **鹊桥 AI API 中转站**：[queqiaozhongzhuan.top](https://queqiaozhongzhuan.top)（稳定低延迟多模型中转，填入自定义 Base URL 即用）
  - **Everything（可选全盘秒搜工具）**：https://www.voidtools.com/downloads/（也可在设置中切换为 Windows 资源管理器搜索或内置本地快搜）
- *(进阶可选：如需完全断网运行本地视觉大模型，也兼容 [Ollama](https://ollama.com/download) `ollama:qwen2.5vl:7b` 或 [LM Studio](https://lmstudio.ai/)，按需选配即可，普通用户无需安装。)*

---

## 开源来源与授权协议 / License & Attribution

本项目由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 独立重构演进。

> **个人非商业免费随便用（须保留 `@wawo-123` 署名） · 商业使用须事先取得书面授权**  
> **Free for Personal Noncommercial Use (Attribution to `@wawo-123` Required) · Commercial Use Requires Prior Written Authorization**

- 原创增量代码、文档与界面素材适用 [Freedive for Windows 个人非商业使用许可 1.0](LICENSE)。个人自用、学习、修改和免费分享均可，须保留版权与 `@wawo-123` 署名声明。
- 企业内部部署、有偿客户项目、商业产品集成、收费分发等商业用途请先 [申请商用授权](COMMERCIAL.md)。
- 上游原有 Freefall 代码继续适用 [MIT 许可](LICENSE-UPSTREAM)，第三方组件保留各自许可（[NOTICE.md](NOTICE.md)）。
