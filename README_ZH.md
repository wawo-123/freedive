<div align="center">

# Freedive for Windows

**面向 Windows 深度重构的低延迟全双工语音与实时桌面智能体**

<p>
  <a href="README.md"><img alt="Switch to English" src="https://img.shields.io/badge/Switch%20Language-English-0284c7?style=for-the-badge"></a>
  <a href="README_ZH.md"><img alt="当前语言：简体中文" src="https://img.shields.io/badge/%E5%BD%93%E5%89%8D%E8%AF%AD%E8%A8%80-%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-16a34a?style=for-the-badge"></a>
</p>

[English](README.md) · **简体中文** · [中文使用手册](README_WINDOWS.md) · [English Guide](README_WINDOWS_EN.md) · [版本下载 (Releases)](https://github.com/wawo-123/freedive/releases) · [使用许可](LICENSE) · [商业授权](COMMERCIAL.md)

<p>
  <a href="https://github.com/wawo-123/freedive/releases"><img alt="Windows x64 MSI" src="https://img.shields.io/badge/Windows%2010%2F11-x64%20MSI-0284c7?style=for-the-badge"></a>
  <img alt="Full-Duplex Voice" src="https://img.shields.io/badge/Voice-Full--Duplex%20AEC-059669?style=for-the-badge">
  <img alt="Offline Voice" src="https://img.shields.io/badge/Offline%20Voice-Whisper%20%7C%20Qwen3--ASR%20%7C%20SAPI5-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/License-AGPL--3.0%20%7C%20Commercial-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive 悬浮指令条展示实时全双工监听、音量指示与核对回执">

</div>

---

## 项目简介

**Freedive** 是由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 深度重构的 **Windows 原生桌面 AI 助手**（常被搜索为 **Freefall Windows 版** / **Skydive** / **OpenSky** 同类桌面语音智能体的 Windows 原生升级版）。相较于仅支持 macOS 的上游 Freefall，Freedive 针对 Windows 生产力场景进行了全链路工程重构，核心涵盖：**毫秒级本地直达路由（2–9 ms）**、**全双工语音交互（WASAPI 回采 + WebRTC 回声消除 + 即时打断）**、**多引擎语音识别与可切换语音播报（SAPI5 多音色 / OpenAI 兼容自然语音）**、**UIA + OCR 实时桌面理解与只读屏幕问答**、**自定义词汇与口音纠偏**、**多模式绘图引擎（含本地底图叠加与原画精修）**、**连续任务断点续做**，以及 **本地目录、可配置本地文件检索与 40+ Windows 系统设置直达**，并提供独立封装的 Windows x64 MSI 安装包。

| 语音监听 · 实时字幕与意图预览 | 执行完成 · 状态核对与回执 |
| --- | --- |
| ![实时语音字幕与音量反馈](docs/listening.png) | ![核对后的计算器执行回执](docs/receipt.png) |

---

## 实景演示与绘图展示

### 1. 全流程一镜到底实景展示（语音操控全场景 · 3 分 55 秒有声原录）

> 一镜到底实测 Freedive 在 Windows 11 下的全链路语音体验：全双工实时语音问答、浏览器极速搜索与网页滚动、记事本建档与连续听写、Windows 计算器毫秒级精准计算与口语纠偏续算、DeepSeek Harness 跨应用任务转交，以及 Windows 画图一键绘形（下方为 10× 速览 GIF）。[下载/查看 3 分 55 秒 1080p 有声完整原片 MP4](docs/demos/full-showcase.mp4)
>
> **关于录屏看不到顶部悬浮框的说明**：为了防止 Freedive 自身截屏理解桌面时“拍到自己的悬浮框”或遮挡被操作窗口，Freedive 默认对顶部的悬浮指令条与实时字幕浮层启用了 Windows 原生防截屏保护（`SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`），因此常规录屏软件（如 Bandicam / OBS 桌面捕获）**不会录到顶部的悬浮框**；用户实际在本机操作时，屏幕顶部会实时显示 Freedive 悬浮条、语音字幕、音量指示与核对回执（如确需录制带悬浮框的演示，可先设置环境变量 `FREEDIVE_ALLOW_CAPTURE=1` 再启动）。

<p align="center">
  <img src="docs/demos/full-showcase.gif" width="760" alt="Freedive 全流程一镜到底实景演示速览（10× 延时）">
</p>

### 2. 实时屏幕理解与悬浮画圈指引

> 语音指令：「这个页面上有一个 8 秒后，帮我圈一下」—— Freedive 实时识别屏幕内容，在目标区域上方绘制悬浮高亮圆圈指引（支持鼠标穿透、不修改原窗口、自动消隐，实测 1.8 秒完成）。[下载/查看原画质 MP4](docs/demos/screen-annotation.mp4)

<p align="center">
  <img src="docs/demos/screen-annotation.gif" width="760" alt="Freedive 实时屏幕问答与悬浮画圈标注实景演示">
</p>

### 3. 极速连续语音操控 · 记事本建档与连续听写

> 语音指令：「打开记事本，记录一下明天我要去吃个烤鸡」—— **0.7 秒**完成打开记事本、聚焦编辑区与正文写入，随即自然续说「再加一行，我还要吃个烤鸭」实现连续多轮语音接续执行。[下载/查看原画质 MP4](docs/demos/voice-notepad.mp4)

<p align="center">
  <img src="docs/demos/voice-notepad.gif" width="760" alt="Freedive 0.7 秒语音操控记事本与连续听写实景演示">
</p>

### 4. AI 绘图引擎 · Windows 画图实操「落日余晖下的长城」（实录延时）

> 语音/文本指令：「打开画图，画一个美丽的落日余晖下的长城」—— 主模型路由 → `gpt-6.3-astra` 构思构图与配色 → 多轮视觉复核精修 → 自动驱动 Windows 11 画图实绘 **189 笔**（落日、层叠紫山、蜿蜒长城、烽火台与松林，画布实录 5× 延时）。[下载/查看 5 分钟完整思考与实绘原画 MP4](docs/demos/great-wall-sunset-full.mp4)

<p align="center">
  <img src="docs/demos/great-wall-sunset.gif" width="760" alt="Freedive 自动操作 Windows 11 画图实绘落日余晖下的长城（189 笔实录延时）">
</p>

### 5. AI 绘图引擎 · 玫瑰花双路径逐笔回放

> 展示 Freedive 绘图引擎的双路径运笔回放：左侧为**自由运笔矢量曲线模式（33 笔）**，右侧为**参考底图拆笔分层上色模式（687 笔逐层敷色）**，最终在 Windows 画图中逐笔执行并支持多轮视觉复核与局部改色。[下载/查看原画质 MP4](docs/demos/rose-drawing.mp4)

<p align="center">
  <img src="docs/demos/rose-drawing.gif" width="780" alt="Freedive 玫瑰花逐笔绘制过程演示（自由运笔与底图拆笔分层上色）">
</p>

| 落日长城 | 玫瑰花 | 复古公路自行车 | 橘色虎斑猫 |
| :---: | :---: | :---: | :---: |
| <img src="docs/drawings/great-wall-sunset.png" width="195" alt="Freedive 在 Windows 画图中实绘的落日余晖下的长城"> | <img src="docs/drawings/rose.png" width="195" alt="Freedive 绘制的玫瑰花"> | <img src="docs/drawings/bicycle.png" width="195" alt="Freedive 绘制的复古公路自行车"> | <img src="docs/drawings/cat.png" width="195" alt="Freedive 绘制的橘色虎斑猫"> |

---

## 核心升级对比（Freedive vs. 上游 Freefall）

| 功能维度 | 上游 Freefall | Freedive for Windows |
| --- | --- | --- |
| **操作系统支持** | 仅支持 macOS | **原生 Windows 10/11 架构**（PySide6 + Win32 + UIA + WinRT OCR + DPAPI + 独立 MSI 安装包） |
| **响应速度** | 大多数指令依赖视觉模型多轮推理（3–15 s） | **本地确定性直达（实测 2–9 ms）** + GPU 语音投机预解码（短句最快 **320 ms** 截断）+ 0.06 s 活跃帧节拍 |
| **全双工语音** | 半双工（播报期静音，忙态丢弃新指令） | **全双工交互**：WASAPI 系统音频回采 + WebRTC AEC；播报期间持续监听、开口即时中断播报、任务中支持明确意图无缝插话接管，并过滤咳嗽/喷嚏/环境噪声 |
| **语音输入 (STT)** | 单一识别路径 | **12 种本地与云端预设**：内置离线 **Faster-Whisper (`small`/`medium`/`large-v3-turbo`)**、**Qwen3-ASR (`0.6B`/`1.7B`)**、豆包 Seed-ASR 2.0、Groq、OpenAI、Gemini、SenseVoiceSmall、Windows 离线语音 |
| **语音输出 (TTS)** | 固定默认语音 | **可切换多引擎播报**：支持枚举并切换本机所有 Windows SAPI5 离线音色、调节语速与即时试听；同时支持 **OpenAI 兼容自然语音**（异常自动回退离线语音） |
| **实时桌面理解** | 截图为主 | **屏幕画面 + UIA 120 控件树 + 前台窗口标题 + 非密码控件值 + WinRT OCR** 多模态融合，操作回执后即时刷新帧 |
| **问题输入与回答** | 提问易触发误操作 | **独立只读问答模式**：自动区分屏幕问答与通用问答，支持 `inspect` 局部放大、6 轮上下文记忆与主面板可复制 **AI 回复卡片** |
| **自定义语义** | 无 | **可视化词汇与口音纠偏**：支持一键录音或手动绑定映射，单遍最长匹配，听写正文保持原样输入 |
| **绘图引擎** | 依赖模型直接拖拽 | **多模式绘图引擎**：自由运笔、参考图拆笔、**本地参考底图叠加**、流程图渲染、多轮视觉复核验收、画布防空笔校验、原画封闭区上色与**对称双眼精准改色** |
| **连续步骤执行** | 固定次数重复点击即硬中止 | 移除僵化的点击/`el_press` 次数硬停，保留画面无变化检测与绘画防误撤销保护；支持**断点续做**及 Windows 计算器原生控件逐键核对与连续续算 |
| **文件与系统设置** | 仅基础应用打开 | 盘符/系统目录/嵌套路径直达；**可配置本地文件检索引擎**（自动 / Everything / Windows 资源管理器 / 内置目录检索）；**40+ Windows 系统设置页**、管理工具与系统音量/热键直达 |

---

## 性能优化架构

1. **本地确定性直达引擎（实测 2–9 ms）**：应用启动、盘符与本地目录、40+ Windows 设置页、网页检索、计算器（原生按钮输入与结果读回核对）、本地文件检索、系统音量与热键、光标听写（含浏览器页内搜索框自动聚焦与视觉降级）及画图原画改色均在本地直接执行，无需大模型推理与网络往返。
2. **GPU 语音模型常驻与投机预解码**：本地 Whisper / Qwen3-ASR 预热复用同一显存实例；语音停顿 40 ms / 120 ms 即启动投机预解码，短句听写最早在 **320 ms** 完成端点截断并提前校验焦点输入框。
3. **窗口快路径与低延迟视觉同步**：目标窗口已处前台时跳过 `EnumWindows` 遍历；活跃态截屏周期压低至 **0.06 s**；常规操作稳定等待 **0.22 s**；动作完成后立即唤醒下一帧抓取与 UIA 刷新；规划模型默认 `reasoning_effort=none` 以降低首字延迟（TTFT）。

> **本机实测端到端路由耗时（Windows 11 + DeepSeek Flash）**：`打开下载文件夹` **2 ms** · `把眼睛涂成蓝色。` **3 ms** · `打开蓝牙设置` / `检索本地文件` **4 ms** · `打开计算器，计算 38×5` **9 ms**（含原生按钮输入与结果读回校验 `190`） · `实时只读问答` **1,087 ms**（零鼠标误操作）。

---

## 快速开始

### 1. 安装与启动
- **独立安装包（推荐）**：前往 [Releases](https://github.com/wawo-123/freedive/releases) 下载 `Freedive-Windows-0.1.2-x64.msi` 并双击安装（内置独立 Python 3.13 运行时，无需预装开发环境）。
- **源码运行**：
  ```powershell
  git clone https://github.com/wawo-123/freedive.git
  cd freedive
  uv sync --locked --python 3.13
  .\start_freedive.bat
  ```

### 2. 离线语音输入与输出配置
- **离线语音输出 (TTS)**：默认使用 **Windows 系统离线语音 (SAPI5)**，无需额外依赖或 API Key；可在 **设置 → 语音** 自由切换本机已安装的任意系统音色、调节语速并点击「试听」，亦可切换为 **OpenAI 兼容自然语音**（兼容中转站，失败自动回退离线语音）。
- **离线语音输入 (STT)**：在 **设置 → 语音** 选择本地模型预设后，**Freedive 内置本地推理引擎会自动下载并缓存权重**。若需手动下载或使用国内加速镜像（可配置环境变量 `HF_ENDPOINT=https://hf-mirror.com`），请参考下表：

| 离线语音模型 | 配置值 | 显存参考 | Hugging Face 官方源 | 国内镜像 (HF-Mirror) |
| --- | --- | --- | --- | --- |
| **Faster-Whisper small（默认）** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Qwen3-ASR 0.6B（中文/方言优选）** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B（高精旗舰）** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Windows 系统离线识别** | `windows:zh-CN` | 0 (CPU) | 系统自带，无需下载 | 系统自带，无需下载 |

> 同时支持云端语音识别：豆包 Seed-ASR 2.0（单 `DOUBAO_ASR_TOKEN` 即可接入）、Groq Whisper Turbo、OpenAI、Gemini 等。

### 3. 连接 AI 规划与问答模型
- 打开 **设置 → 常规**，选择 **DeepSeek**（推荐 `deepseek:deepseek-flash`）、**OpenAI**、**Gemini**、**OpenRouter**、**本机 ChatGPT 登录**，或填写任意 OpenAI 兼容接口地址与 API Key（密钥通过 Windows DPAPI 本地加密存储）。
- **配套工具与推荐服务**：
  - **在线工具站**：[veryusefultools.com](https://veryusefultools.com)
  - **鹊桥 AI API 中转服务**：[queqiaozhongzhuan.top](https://queqiaozhongzhuan.top)
  - **Everything（可选全盘文件索引工具）**：https://www.voidtools.com/downloads/（亦可在设置中切换为 Windows 资源管理器检索或内置本地目录检索）
- *进阶可选：如需全离线视觉规划模型，本软件亦兼容 [Ollama](https://ollama.com/download)（如 `ollama:qwen2.5vl:7b`）及 [LM Studio](https://lmstudio.ai/)，按需选配即可。*

---

## 赞助与支持项目

如果你觉得 Freedive 好用、帮你省了时间，欢迎通过以下方式支持作者持续迭代 Windows 版本：

- **点亮 Star & 转发**：给本项目点个 ⭐ Star，或分享给同样使用 Windows 的朋友。
- **使用作者配套服务（零门槛支持）**：
  - **鹊桥 AI API 中转站**：[queqiaozhongzhuan.top](https://queqiaozhongzhuan.top) —— 软件 **设置 → 常规** 已内置 **「一键填鹊桥中转」** 按钮，自动填入接口地址，填 Key 即用 DeepSeek / GPT / Gemini / 绘图模型。
  - **在线实用工具站**：[veryusefultools.com](https://veryusefultools.com)
- **直接赞助 / 商业闭源授权 / 定制部署**：点击仓库顶部的 **Sponsor（赞助）** 按钮，或通过 [商业授权与支持入口](https://github.com/wawo-123/freedive/issues/new?template=commercial.yml) 联系作者（也欢迎提交 Issue 交流使用与定制需求）。

---

## 开源声明与双协议授权

本项目由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 独立演进并维护。

> **标准开源协议 GNU AGPL-3.0 + 商业闭源双授权（Dual-Licensed）**

- 本项目原创代码、架构改进、文档与界面素材采用 OSI 标准开源协议 **[GNU AGPL-3.0](LICENSE)** 开源发布：个人日常使用、学习研究、修改与免费分享完全免费，须保留 `@wawo-123` 版权署名并遵守 AGPL-3.0 开源条款。
- 如需在闭源商业产品、商业分发或托管服务中使用而免除 AGPL-3.0 源码公开义务，请获取商业授权，详见 **[COMMERCIAL.md](COMMERCIAL.md)**。
- 上游 Freefall 原有代码继续适用 [MIT 许可](LICENSE-UPSTREAM)，第三方组件遵循各自开源许可（[NOTICE.md](NOTICE.md)）。
