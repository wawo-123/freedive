<div align="center">

# Freedive for Windows

**真正为 Windows 深度重构的高速全双工语音与实时桌面 AI 助手**

**中文** · [English](README_EN.md) · [详细使用手册](README_WINDOWS.md) · [Releases 下载](https://github.com/wawo-123/freedive/releases) · [个人免费许可](LICENSE) · [商用授权](COMMERCIAL.md)

<p>
  <a href="https://github.com/wawo-123/freedive/releases"><img alt="Windows x64 MSI" src="https://img.shields.io/badge/Windows%2011%2F10-x64%20MSI-0284c7?style=for-the-badge"></a>
  <img alt="Full-Duplex Voice" src="https://img.shields.io/badge/Voice-Full--Duplex%20AEC-059669?style=for-the-badge">
  <img alt="Offline Ready" src="https://img.shields.io/badge/Offline-Whisper%20%7C%20Qwen3--ASR%20%7C%20Ollama-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/License-Personal%20Free%20%7C%20Commercial%20Authorized-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive 悬浮指令条展示实时全双工监听、音量指示与核对回执">

</div>

---

**Freedive** 是由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 彻底重构并大幅超越的 **Windows 原生桌面智能体**。

原版 Freefall 主要面向 macOS，且存在纯大模型多轮往返慢、半双工容易自激、语音引擎单一、无法精准绘画和缺少 Windows 系统深度集成等问题。**Freedive 针对真实桌面生产力场景做了全链路重写与工程优化——高频操作从数秒级压低到毫秒级，支持完全离线部署，开箱即用。**

| 说话时 · 实时字幕与预判 | 执行后 · 结果核对与回执 |
| --- | --- |
| ![实时语音字幕与音量反馈](docs/listening.png) | ![核对后的计算器执行回执](docs/receipt.png) |

---

## 为什么选择 Freedive？（对比原版 Freefall 全方位超越）

| 能力维度 | 原版 Freefall | Freedive for Windows（本版） |
| --- | --- | --- |
| **操作系统支持** | 仅 macOS（Swift / Quartz / AX） | **原生 Windows 10/11 深度重构**（PySide6 + Win32 + UIA + WinRT OCR + DPAPI + 一键 MSI 离线安装包） |
| **响应速度** | 几乎所有请求都要等视觉模型多轮思考（3~15 秒） | **本地零模型毫秒级直达 + 投机预解码 + 窗口快路径**：高频命令实测 **2~9 ms** 路由，短句听写最快 **320 ms** 截断，看屏问答约 **1.0 s** |
| **全双工语音交互** | 半双工（播报时必须闭麦，执行中无法无缝改口） | **真·全双工**：WASAPI 系统音频回采 + WebRTC AEC 本地回声消除；播报期间持续监听、开口毫秒级掐断 TTS、任务中可明确插话接管且防喷嚏/闲聊误打断 |
| **语音识别生态 (STT)** | 单一识别路径 | **12 种本地/云端预设**：Whisper small/medium/large-v3-turbo、**Qwen3-ASR 0.6B/1.7B**（离线中文/方言旗舰）、豆包 Seed-ASR 2.0、Groq、OpenAI、Gemini、SenseVoiceSmall、Windows 离线语音 |
| **实时桌面理解** | 仅截图或受限辅助树 | **视觉 + UIA 控件树 + 前台窗口标题 + 非密码控件值 + WinRT OCR** 多模态融合，动作回执后即时抓帧刷新 |
| **问题输入与看屏问答** | 提问容易被规划器当成操作指令乱点屏幕 | **独立只读问答模式**：自动区分看屏提问与通用提问，支持 `inspect` 放大细看屏幕、6 轮多轮上下文记忆与主面板**可复制 AI 回复卡片** |
| **自定义语义 / 口音纠偏** | 无 | **可视化自定义词汇/口音库**：支持点击「录一下」语音录入映射，单遍最长匹配，同时严格保护听写正文不被误改 |
| **AI 绘图引擎** | 仅靠模型盲目 `drag` | **全新多模式绘图引擎**：自由运笔、参考图拆笔、**本地参考底图叠加拆笔**、流程图渲染、多轮视觉复核验收、画布防空笔校验、原画自动上色与**对称双眼精准改色** |
| **连续步骤与稳定性** | 容易撞上重复点击硬停或死循环 | 移除无意义的点击/按钮硬停限制、升级画面无变化检测与绘画防误撤销保护、支持**断点续做（「继续完成」）**、计算器原生按钮逐键核对与连续续算 |
| **文件、目录与电脑设置** | 极少量基础打开 | **盘符/系统目录/嵌套路径直开**；**可配置找文件工具**（自动 / Everything / Windows 资源管理器 / 内置本地快搜）；**40+ Windows 系统设置页**、系统工具、音量与系统快捷键直达 |

---

## 核心技术亮点详解

### 1. 为什么速度提升这么多？（毫秒级响应架构）

Freedive 不是“把每一句话都傻等视觉大模型”的套壳工具，而是采用 **四层加速管线**：

1. **本地零模型直达引擎（实测 2~9 ms）**：应用启动、盘符与本地文件夹、40+ Windows 设置页、网页/搜索、计算器（含原生按钮输入与结果读回）、文件搜索、音量/系统快捷键、原画自动上色与双眼改色、光标处听写——全部本地确定性执行，**0 Token、0 网络往返**。
2. **GPU 语音模型预热复用 + 投机预解码**：本地 Whisper / Qwen3-ASR 常驻显存共享；实时监听时在停顿 40ms/120ms 提前启动投机解码，完整短句听写最早在 **320 ms** 结束收音并预绑定输入框焦点。
3. **窗口快路径与低延迟视觉节拍**：目标窗口已在前台时跳过 `EnumWindows` 枚举；活跃态截屏延迟低至 **0.06 s**；快速动作（点击/按键/输入/滚动/UIA 按钮）稳定等待压至 **0.22 s**；动作执行完毕立即触发下一帧与 UIA 刷新。
4. **云端链路同样极致优化**：豆包 Seed-ASR 2.0 自动降采 16kHz 单 Key 极速连接；规划模型支持关闭思考（`reasoning_effort=none`）大幅降低首字延迟（TTFT）。

> **本机实测端到端路由耗时（Windows 11 + DeepSeek Flash）**：
> - `打开下载文件夹`：**2 ms**
> - `把眼睛涂成蓝色。`：**3 ms**
> - `打开蓝牙设置` / `帮我找一下 README_WINDOWS.md 文件`：**4 ms**
> - `打开计算器，计算一下38×5。`：**9 ms**（含算式计算、原生控件点击与读回核对 `190`）
> - `什么是全双工语音？一句话简单回答。`：**1,087 ms**（只读问答，零鼠标误操作）

---

### 2. 真·全双工语音交互（边播边听 · 随时插话）

- **本机硬件级回声消除**：录音期间通过 **WASAPI Loopback** 读取 Windows 默认播放输出，经 **WebRTC AEC** 实时消除扬声器中的视频、音乐与软件自身 TTS 播报回声（参考音频仅在内存中处理，绝不落盘或上传）。
- **播报期持续监听 + 毫秒级打断**：开启回声消除后不再粗暴静音麦克风，用户一开口（人声起音通过门限与 VAD 校验）立即掐断正在说话的 TTS。
- **任务中智能插话接管**：任务执行期间说出明确的停止词、改口词或新指令/提问，自动取消旧任务（同步递增 generation 防止后台残留写入）并无缝切换执行；同时对喷嚏、咳嗽、背景片尾幻觉与旁人闲聊严格免疫。

---

### 3. 实时桌面理解、屏幕标注与看屏问答

- **结构化桌面感知**：在视觉截图之外，同步采集前台窗口标题、进程名、最多 120 个交互控件的 UIA 树（含非密码文本框当前值）与 WinRT 本地 OCR 文字，让模型不仅“看见像素”，更能“读懂界面”。
- **直接在屏幕上画图提示（Guide / 屏幕标注）**：透明防截屏穿透浮层（`WDA_EXCLUDEFROMCAPTURE`）支持在任意窗口上方绘制 **箭头指向、画圈圈出、矩形高亮与伴侣指针**，随时用视觉提示指导操作。
- **独立看屏问答 & AI 回复卡片**：直接问“屏幕上这个报错是什么意思？”、“帮我总结这个页面”、“Python 怎么合并字典？”会自动走安全只读问答模式，支持 `inspect` 放大看不清的小字、保留最近 6 轮对话记忆，并在主面板弹出可一键复制的 **AI 回复卡片**。

---

### 4. 全新多模式 Windows 画图引擎（含底图叠加与原画精修）

彻底告别模型在画图里乱拖线条、卡死颜色弹窗的问题：
- **多种创作模式**：支持 `自由运笔`（纯模型构图拆笔）、`参考图绘制`（调用生图模型再自动分层拆笔）、**`本地参考底图叠加`**（在设置中任选一张本地图片直接作为底图拆笔绘制，纯本机处理不上传原画）、以及 `流程图/示意图` 自动排版渲染。
- **多轮视觉复核与画布校验**：支持 1~5 轮预览验收与画布首笔防空画检测；修复 Win11 画图自定义颜色弹窗 UIA 死锁，单次切色耗时约 0.6s 且 RGB 精确命中。
- **原画原地精修**：支持对已有线稿自动识别封闭区域上色，以及**对称双眼自动定位精准改色**（支持蓝/黑/红/绿/棕/紫/黄/粉，像素级复核且重复执行幂等不误涂）。

---

### 5. 自定义语义 / 口音纠偏 · 连续步骤 · 本地文件与系统直达

- **自定义词汇与口音映射**：在 **设置 → 词汇/口音** 可点击「录一下」或手动添加映射（如把常被听错的词映射到目标应用/网址），单遍最长匹配，同时保护听写正文原样输入。
- **连续步骤与断点续做**：支持计算器连续续算（“38×5” → “再乘以 2”）、Everything 连续换词（“换成 SDR”）、桌面任务断点恢复（“继续完成”）、以及将复杂任务精准转交给桌面端 ChatGPT / Antigravity / DeepSeek Harness。
- **本地文件夹 & 可配置找文件**：支持盘符（`打开C盘`/`D盘下的work`）、系统目录（`此电脑`/`回收站`/`桌面`/`下载`/`文档`/`AppData`/`Temp`）和完整路径直开；在 **设置 → 常规** 可自由选择找文件工具：**自动（优先 Everything）/ Everything（支持自定义 exe 路径）/ Windows 资源管理器搜索 / 内置本地快搜（支持自定义目录）**。
- **电脑具体设置与高频操作**：内置 40+ Windows `ms-settings:` 设置页（WiFi、蓝牙、显示分辨率、声音、电源电池、存储清理、应用与卸载、开机启动项、Windows 更新、关于电脑等）、系统工具（设备管理器、磁盘管理、服务、环境变量、注册表等）、系统音量控制（调大/调小/静音）与系统快捷键（区域截图、剪贴板历史、显示桌面、左右分屏）。

---

## 快速安装与上手

### 方式一：一键 MSI 安装包（推荐，内置完整 Python 3.13 运行时）

1. 前往 [Releases 页面](https://github.com/wawo-123/freedive/releases) 下载 `Freedive-Windows-0.1.0-x64.msi` 并双击安装。
2. 启动后屏幕上方会出现可拖动的半透明浮条（右键系统托盘或点「设置」配置模型与语音）。
3. **默认安全起步**：初始为 `Dry-run`（演练，不操作桌面），先点「试音」检查麦克风，再按需切换到 `Drive`（实操）或 `Guide`（引导）；**连按两次 `Esc` 随时全局急停**。

### 方式二：源码运行（开发者）

推荐 **Windows 10/11 x64、Python 3.13、Git 和 [uv](https://docs.astral.sh/uv/)**。

```powershell
git clone https://github.com/wawo-123/freedive.git
cd freedive
uv sync --locked --python 3.13
.\start_freedive.bat
```

命令行与 MCP 服务：

```powershell
uv run freedive doctor
uv run freedive run --dry-run --provider fake:demo --text "demo"
uv run freedive mcp
```

---

## 第三方离线输入 / 输出模型下载地址与配置指南

Freedive 支持**完全离线**（本地语音输入 + 本地视觉/对话大模型输出 + Windows 本地 SAPI5 语音播报，零 API 费用）或**云端高速混合配置**。

### 1. 本地离线语音输入模型（STT）

首次在设置中选中对应模型时会自动下载；如网络受限，可从下方官方源或国内镜像手动下载到本地缓存目录：

| 模型 | 推荐配置值 | 显存需求 | 官方下载地址 (Hugging Face) | 国内高速镜像 (HF-Mirror) |
| --- | --- | --- | --- | --- |
| **Faster-Whisper small（默认 · 极速）** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium（均衡）** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo（高精度）** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Qwen3-ASR 0.6B（中文/方言/中英混说强）** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B（离线开源旗舰）** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Silero VAD（内置语音端点检测）** | 自动启用 | CPU | https://github.com/snakers4/silero-vad | 随 `faster-whisper` 自动内置 |

> **国内加速环境变量（可选）**：在 PowerShell 或系统环境变量中设置 `HF_ENDPOINT=https://hf-mirror.com`，即可让 Freedive 自动从国内镜像高速拉取离线语音模型。

### 2. 本地离线视觉 / 对话输出模型（Planner / VLM）

通过 **Ollama** 或 **LM Studio** 在本机一键运行离线多模态模型，然后在 Freedive **设置 → 常规** 选择 `Ollama` 或 `LM Studio` 即可零费用看屏操作：

| 运行环境 / 模型 | 下载与安装地址 | 快速拉取命令 / Freedive 配置值 |
| --- | --- | --- |
| **Ollama（最推荐）** | https://ollama.com/download | 安装后执行 `ollama pull qwen2.5vl:7b`，Freedive 填入 `ollama:qwen2.5vl:7b` |
| **Qwen2.5-VL 7B（离线看屏主力）** | https://ollama.com/library/qwen2.5vl | `ollama pull qwen2.5vl:7b` → `ollama:qwen2.5vl:7b`（推荐 ≥8GB 显存） |
| **Qwen2.5-VL 3B（轻量核显/低显存）** | https://ollama.com/library/qwen2.5vl:3b | `ollama pull qwen2.5vl:3b` → `ollama:qwen2.5vl:3b`（约 4GB 显存） |
| **LM Studio（图形化 GGUF 管理）** | https://lmstudio.ai/ | 加载任意 Vision GGUF 并开启 Local Server，Freedive 填入 `lmstudio:<模型名>` |
| **Windows SAPI5 本地语音输出 (TTS)** | Windows 系统自带离线语音包 | 无需下载 API Key；在 Windows「设置 → 时间和语言 → 语音」确保已安装中文语音即可 |

### 3. 推荐配套桌面工具与云端高速资源

- **Everything（秒级全盘文件索引工具，可选）**：https://www.voidtools.com/downloads/（安装后 Freedive 自动识别，也可在「设置 → 常规 → 文件搜索工具」手动指定 `Everything.exe` 或切换资源管理器/内置快搜）
- **站长实用在线工具站**：[veryusefultools.com](https://veryusefultools.com)（高频在线开发与日常效率工具箱）
- **鹊桥 AI API 中转站**：[queqiaozhongzhuan.top](https://queqiaozhongzhuan.top)（一站式稳定低延迟多模型 API 中转，配合 Freedive 自定义 Base URL 即开即用）

---

## 开发与全量测试

```powershell
uv sync --locked --extra dev --python 3.13
uv run --locked --extra dev python -m pytest
```

本发布版已通过全仓库 **1,500+ 项自动化回归测试** 与 Windows 11 真实桌面端到端校验。

---

## 开源来源与授权协议

本项目由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 独立开发并深度演进为 **Freedive for Windows**。感谢上游 Freefall 贡献者。

> **源码公开（Source-Available） · 个人非商业免费随便用（须保留 `@wawo-123` 署名） · 商业使用须事先取得书面授权**

- 本版原创代码、架构优化、文档与界面素材适用 [Freedive for Windows 个人非商业使用许可 1.0](LICENSE)。
- 个人学习、自用、非商业修改与免费分享完全免费，**分享或二次分发时须保留原版权与 `@wawo-123` 署名声明并注明修改内容**。
- 企业内部部署、有偿客户项目、商业产品集成、付费/广告托管、收费分发或转售等任何商业用途，**必须事先取得 `@wawo-123` 的书面授权**，详见 [商用授权说明](COMMERCIAL.md)。
- 上游原有代码继续适用 [MIT 许可](LICENSE-UPSTREAM)，第三方组件保留各自许可，详见 [来源说明](NOTICE.md)。
