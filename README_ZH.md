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
  <img alt="Voice TTS" src="https://img.shields.io/badge/Voice-Edge%20Neural%20TTS%20%7C%20Whisper%20%7C%20Qwen3--ASR-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/License-AGPL--3.0%20%7C%20Commercial-f59e0b?style=for-the-badge"></a>
</p>

<img src="docs/bar.png" width="680" alt="Freedive 悬浮指令条展示实时全双工监听、音量指示与核对回执">

</div>

---

## 项目简介

**Freedive** 是由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 深度重构的 **Windows 原生桌面 AI 助手**（常被搜索为 **Freefall Windows 版** / **Skydive** / **OpenSky** 同类桌面语音智能体的 Windows 原生升级版）。相较于以 macOS 为主的上游 Freefall（v0.3.0 起提供 Windows / Linux 预览版），Freedive 针对 Windows 生产力场景进行了深度原生重构，核心涵盖：**毫秒级本地直达路由（2–9 ms）**、**全双工语音交互（WASAPI 回采 + WebRTC 回声消除 + 即时打断 + 任务中 `run.steer` 纠偏）**、**本机应用动态热词直注 + 三层中文拼音模糊纠错**、**12 种语音识别预设与微软神经语音 Edge TTS（免费免 Key，自动回退 SAPI5）**、**通用 UIA 操控（`press #N` / `rclick #N` / `[selected]` / 弹窗菜单自动注入）**、**双帧 Before/After 画面对比与前缀缓存命中率统计**、**多窗口安全关闭 `close "App"`（`WM_CLOSE` + 桌面窗口感知 + 保护守卫）**、**只读屏幕问答（纯闲聊不画幽灵箭头）**、**多模式绘图引擎**、**连续任务断点续做**，以及 **本地文件检索与 40+ Windows 系统设置直达**，并提供独立封装的 Windows x64 MSI 安装包。

| 语音监听 · 实时字幕与意图预览 | 执行完成 · 状态核对与回执 |
| --- | --- |
| ![实时语音字幕与音量反馈](docs/listening.png) | ![核对后的计算器执行回执](docs/receipt.png) |

### v0.2.8 更新内容

- **修复画图任务 `RunGuard` 被整对象清零与重复 `drag`/`stroke` 死循环（`brain/guard.py`、`brain/loop.py`）**：将 `drag`/`stroke` 时 `self._guard = RunGuard()` 改为 `reset_after_stroke()`（保留跨轮 `_recent_turn_sigs` 与 `_no_change_turns`），并把 `drag`/`stroke` 记入 `_turn_cmds`，连续 3 轮相同多步操作序列现可自动熔断停止。
- **阻止 `paint` 失败或同轮后继续手动乱涂画布（`brain/loop.py`）**：`paint` 失败后强制禁止回退手动 `drag`/`click`/`stroke`，直接播报原因并 `done`；同轮 `paint` 后紧跟的手动画布操作自动跳过；`skip_after_inspect` 补齐拦截 `stroke` 与 `paint`。
- **修复跨任务状态残留（`brain/loop.py`）**：在 `Brain._run()` 重置 `self._opened = None`（避免上一任务打开的应用在下一任务误触发 `done_check` 拒绝），并在 `__init__` 补齐 `_turn_paint_called`、`_refused_protected_closes`、`_closed_targets`。

### v0.2.7 更新内容

- **根除手部微移鼠标与松键误杀任务（`winapp/main.py`、`winapp/hotkey.py`、`winapp/client.py`）**：基于 689 条真实桌面运行记录排查，被动鼠标微移（`user_input:mouse_move`，66 次）与说完话松开修饰键/音量键（7 次）占历史中断任务 54% 以上。现已取消被动 `mouse_move` 强杀任务，保留**点击鼠标、滚轮、连按两下 `Esc`、语音说「停/取消」、主动按非修饰键**（带 `300 ms` 启动防抖并过滤 `Shift/Ctrl/Alt/Win/CapsLock/音量/媒体键`）立即接管，且仅在 `Drive` 模式挂载输入接管钩子。
- **模型熔断防假死与循环自愈（`providers/breaker.py`、`brain/loop.py`、`painter/studio.py`）**：单路由熔断默认冷却从 `45s / 60s` 缩短至 `5s / 8s`，消除网络抖动后的分钟级连续拒单；非游戏任务在未下发动作前遇到「模型的正文陷入了循环」自动注入反重复提示重试一次；绘画 `Studio._json` 流式请求增加网络闪断/超时/循环单次自动重连。
- **多轮自愈状态修正、提权窗口与残句防护（`winapp/client.py`、`brain/guard.py`、`instant.py`、`act/win_open.py`、`audio/utterance_guard.py`）**：多轮规划从中间 `stale_target` 自愈并确认 `done` 后不再误报「部分失败」；`simple_window_task` 排除复合站点/页面指令（如「打开浏览器进入Bilibili」），「关掉这个页面」直连 `Ctrl+W`；修复 `taskmgr.exe` 等 `winerror=740` 提权启动误报「窗口未出现」；拦截无桌面动词残句（如「要去成都。」）；同步 `run.steer` 协议规范，全量 **1,854** 条测试零失败通过。

### v0.2.6 更新内容

- **修复 UIA `#N` 元素 100% 丢失的严重性能 Bug（`elements.py:152`）**：解析 `open_windows` 时海象运算符 `w := _clean_text(x)` 覆盖了帧宽 `w = 960`（变成最后一个窗口标题字符串），导致 `ElementTable.fits(960, 540)` 永远返回 `False`——近期 **55/55 轮全部 `elements: 0`**，每轮白等 `420 ms` 超时、被迫触发 `41.8%` `inspect` 与大量 `wait`，且弹窗/风险弹窗检测和 `close_targets_arrived()` 全部失效。已改为 `win :=` 并补回归单测。
- **减少无谓 UIA 等待（`brain/loop.py`）**：`UIA_FAST_REUSE_S` 由 `0.25` 调至 `0.85`，对齐客户端 `0.32s / 1.2s` 刷新节奏。
- **补齐关闭应用与 `<名>浏览器` 快路径（`instant.py`、`act/win_close.py`）**：新增独立应用关闭快路径（不拦截标签页/保存指令，实测「关闭浏览器。」`11.76 s → 0.09 ms`）；`open` / `切换到` 支持去尾部「浏览器」回退解析已装 `.exe`（实测「切换到 Ego 浏览器。」`10.51 s → 52.53 ms`）；`win_close.py` 补齐 `ego` / `ego浏览器` 别名。

### v0.2.5 更新内容

- **云端 STT 开启 Silero VAD（修复卡在「已收到声音，正在识别…」）**：内置 `faster_whisper` + `onnxruntime` 可用时，豆包/OpenAI/Groq 等云端 STT 也统一启用 Silero `check_onset` 与 `check_tail` 并在启动/开启实时语音时异步预热（冷启动 `2072 ms` → 热态 `1.1 ms`）；将 `background_only()` 从 `24× / 0.18 / 0 ms` 收紧为 `4× / 0.38 / 80 ms`（过滤 Realtek 麦克风底噪波动，仍保留 `0.04×` 轻声触发），并放宽 `check_tail()` 适配波动底噪（`quiet <= 2`、`mean <= 650`、`0.55–1.60×`）。
- **视频/音乐暂停播放本地直达（修复对着 B 站喊暂停连点画面）**：在 `act/keys.py`、`act/windows.py` 补齐 `playpause (0xB3)` / `nexttrack` / `prevtrack` / `mediastop` 及 `EXTENDED_VKS`；`instant.py` 将独立「暂停 / 暂停视频 / 继续播放 / 恢复播放」等口令直接映射 `press playpause`（顺手修复 `volume_mute` → `mute`）；`client.py` 在任务执行中将「暂停 / 暂停一下 / 先暂停」归入停止词，避免误抢占切换媒体；`prompt.py` 约束模型暂停视频只发一次 `press playpause`。

### v0.2.4 更新内容

- **安全修复（`GHSA-8r7c-h8gg-9gw6`）**：为 POSIX Unix 控制套接字补上每轮随机 token 鉴权（`control-<port>.token`、`0600` 权限、`SO_PEERCRED`/`getpeereid` 同 UID 校验、`Hub.control()` fail-closed）；补全 `SafetyGate` 对 `control+m`、拆分 `hold` 组合键及终端窗口内 `return` / `shift+return` / `control+j` 的确认拦截。感谢 **Yiheng Sun (Xi'an Jiaotong University)**（`@Silakge`）报告并复测验证 `ca131f7`。
- **半截 / 含糊语音不再乱执行**：加固 `utterance_guard.py`（复合语气词、`输入58×` 等带尾运算符片段、缺右操作数的算式、截断应用名、未说完的续指令）与 `speech_guard.py` 片尾套话拦截；收紧 `prompt.py` 残缺语音规则，并修复 `Drive` 模式纯问答时误称自己处于引导模式或画幽灵箭头。50 条真实语音截断/噪声/含糊测试 **50/50**（控制组全过，无误操作或编数字）。
- **计算器、记事本上下文与 Qwen3-ASR VAD**：补全「资本器 / 机算器 / 记算器 / 计算及 / 鸡算器 → 计算器」等纠错、口语续算（「剪去 / 成以 / 除于 / 把…算一下」）和「开计算器」简称；记事本快路径遇到「这个计算结果 / 刚才那个」等指代词时不再原样打字，改由跨任务上下文（最近 5 条计算历史 + `chain_results`）带入真实结果；修复 `client.py` 中 `use_vad` 仅判断 `local_whisper` 导致 `qwen3-asr` 未启用的问题。
- **文档**：补充本地绘图引擎原理说明与 `gpt-6.3-astra` / `gpt-6.1-sol` / `gpt-6.1-terra` 同题对比图。

### v0.2.3 最近修了什么

这阵子拿真实语音把日常场景重测了一遍，顺手把几个用起来最烦的问题修了：

- **说到一半想停，终于能直接打断了**：之前干活的时候喊「停下」「算了」「取消」，它有时候会把这句话排到下一个任务里继续等。现在会直接停掉当前任务，马上切回监听；顺手也修了刚做完一个任务紧接着喊下一个，偶尔还提示「上一个任务执行中」的问题。
- **不再随便把背景音当指令**：豆包流式识别这条链路之前漏接了语气词和未说完片段的过滤，同音字纠错也没走进去；现在「嗯」「打开」「谢谢观看」「字幕由 Amara 社区提供」这类基本都拦得住。
- **关窗口不乱猜、不丢稿**：有未保存修改的画图和记事本会先问你（说「不要保存」会直接通过 UIA 点弹窗）。碰到管理员权限的窗口（比如任务管理器），关不掉或者切换不了页面就直接说权限不够，不再瞎弹一句「检测到保存提示」。
- **Win11 画图和保存文件**：以前最大化画图时 `ImageGrab` 拿到的尺寸跟窗口边框对不上，导致画布像素检查一直被跳过，修完每张画都会做真实像素核验；顺手补了几个常用几何图形预设（笑脸、太阳、月亮、平行四边形、半圆、十字、对勾），也给 `deepseek-flash` 画复杂图容易陷入重复循环的问题加了限流和自动重试。保存文件现在认「下载」目录和记事本默认 `.txt`，口语说的「下划线」会自动变成 `_`。
- **PowerShell、Office 和动态屏幕标注**：拉起 PowerShell/cmd 改成开独立新窗口，补了 `Word` / `Excel` / `PPT` / `WPS` 的打开关闭别名（不会再把 `Documents\wps` 目录当程序）；画面在动（视频、任务管理器曲线）的时候画在屏幕上的爱心/圈/箭头也不会再因为 `stale_target` 被吞掉了。

这轮在自己电脑上用 24kHz PCM16 静音直推跑下来的数据：核心场景 42/42、浏览器 30/30、复杂看图（双轴图表 / 几何题和 18px 小字 / IDE 报错 / 架构图计数）15/15、保存+画图+打断+防误触 12/12、任务与进程普通前台 13/14、PowerShell 写 Python 脚本跑结果 + Office 11/12，单测 444 passed。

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

### 6. 本地画图引擎是怎么工作的，绘画模型怎么选

这套画图功能不是上游 `freefall` 自带的，也不是把 AI 生的图直接粘进画板——它在 [`src/freedive/painter/`](src/freedive/painter/) 里单独写了 11 个模块（4,089 行代码）。分工很直白：**本地引擎负责“怎么稳稳画出来”**（模型只吐 `#RRGGBB` + 线宽 + 归一化折线/贝塞尔曲线/椭圆的 JSON，不碰鼠标坐标；本地合并色板、做几何校验、渲染预览再喂回模型按 `remove / replace / add` 增量改画；参考图模式用 Sobel 边缘拆成线稿/铺色/阴影/高光四层，走 UIA 调 Win11 画图 8 种画笔和原生图层；太阳、笑脸、对勾这类简单图形直接 `<1ms` 本地算完不调模型），而**构图、配色和愿不愿意细化取决于你配的模型**。

下面是用同一套 `Studio` 自由运笔管线（`paint_mode="direct"`、`paint_rounds=3`、`paint_review=True`，各自兼任设计与看图复核）实测的三款模型同题对比：

<p align="center">
  <img src="docs/drawings/model-compare-final.png" width="780" alt="gpt-6.3-astra、gpt-6.1-sol、gpt-6.1-terra 自由运笔同题终稿对比">
</p>

<p align="center"><sub>查看第 1 轮初稿对比：<a href="docs/drawings/model-compare-init.png">docs/drawings/model-compare-init.png</a></sub></p>

| 题目 | 模型 | 耗时 | 笔数（初→终） | 色数 | 复核轮数与改动 |
| --- | --- | ---: | :---: | ---: | --- |
| 抱着胡萝卜的小兔子 | `auto/gpt-6.3-astra` | 123.0s | `42 → 81` | 10 | 2 轮（第 1 轮 JSON 校验失败后恢复）：增 47 / 改 6 / 删 3 |
| 抱着胡萝卜的小兔子 | `auto/gpt-6.1-sol` | 42.5s | `46 → 46` | 10 | 1 轮自评通过，未改 |
| 抱着胡萝卜的小兔子 | `auto/gpt-6.1-terra` | 27.0s | `28 → 28` | 8 | 1 轮自评通过，未改 |
| 戴红围巾的橘猫 | `auto/gpt-6.3-astra` | 113.9s | `50 → 114` | 9 | 2 轮：增 64 / 改 4 / 删 0 |
| 戴红围巾的橘猫 | `auto/gpt-6.1-sol` | 85.9s | `46 → 46` | 10 | 2 轮：微调尾根 1 笔 |
| 戴红围巾的橘猫 | `auto/gpt-6.1-terra` | 123.5s | `46 → 46` | 8 | 1 轮自评通过，未改 |

**选型建议：**
- **日常最划算的配法**：主大脑（`设置 → 常规`）继续用又快又便宜的 `deepseek:deepseek-flash`，然后在 `设置 → 绘画` 把 **`paint_provider` 单独挂给 `gpt-6.3-astra`**。它强的不仅是初稿，而是真的能看出哪儿没填满、哪儿露白缝（给兔子补梅花肉垫/叶脉/地面线，给橘猫一次增 64 笔补满橘色毛发和围巾织纹）。
- **想要快一点的简约线稿**：选 **`gpt-6.1-sol`**，42~86 秒出图且线条稳、神态讨喜，只是比较容易早早定稿，不主动铺大面积颜色。
- **不建议拿 `gpt-6.1-terra` 当专职画图模型**：简单兔子还能凑合，但橘猫线条拧在一起、耳朵不闭合，耗时还比 `6.3-astra` 长，自己看图复核也直接放行了（不过当日常桌面操控主大脑是没问题的）。
- **`paint_mode` 默认留 `auto`**：如果配了 `/v1/images/generations` 生图接口就会走参考图拆笔；万一生图接口报错或 502，`auto` 会自动回落到上面的自由运笔模式。

---

## 核心升级对比（Freedive vs. 上游 Freefall）

| 功能维度 | 上游 Freefall | Freedive for Windows |
| --- | --- | --- |
| **操作系统支持** | macOS 14+ 为主（v0.3.0 起提供 Windows / Linux 预览版） | **Windows 优先深度原生架构**（Windows 10/11，PySide6 + Win32 + UIA + WinRT OCR + DPAPI + 独立 MSI 安装包） |
| **响应速度** | 大多数指令依赖视觉模型多轮推理（3–15 s） | **本地确定性直达（实测 2–9 ms）** + GPU 语音投机预解码（短句最快 **320 ms** 截断）+ 0.06 s 活跃帧节拍 |
| **全双工语音** | 半双工（播报期静音，忙态丢弃新指令） | **全双工交互**：WASAPI 系统音频回采 + WebRTC AEC；播报期间持续监听、开口即时中断播报、任务中支持明确意图无缝插话接管，并过滤咳嗽/喷嚏/环境噪声 |
| **语音输入 (STT)** | 单一识别路径 | **12 种本地与云端预设**：内置离线 **Faster-Whisper (`small`/`medium`/`large-v3-turbo`)**、**Qwen3-ASR (`0.6B`/`1.7B`)**、豆包 Seed-ASR 2.0、Groq、OpenAI、Gemini、SenseVoiceSmall、Windows 离线语音 |
| **语音输出 (TTS)** | 固定默认语音 | **可切换多引擎播报**：支持枚举并切换本机所有 Windows SAPI5 离线音色、调节语速与即时试听；同时支持 **OpenAI 兼容自然语音**（异常自动回退离线语音） |
| **实时桌面理解** | 截图为主 | **截图 + UIA 120 控件树（`rclick #N` / `[selected]` / 弹窗菜单自动注入）+ `open_windows` + WinRT OCR**，**双帧 Before/After 对比**、自动高分 ROI 裁剪与可选 `FREEFALL_FRAME_GRID=1` 刻度尺 |
| **问题输入与回答** | 提问易触发误操作 | **独立只读问答模式**：支持 `inspect` 局部放大、6 轮上下文记忆、可复制 **AI 回复卡片**，纯闲聊/讲笑话只说话不乱指不存在的输入框 |
| **热词与语义纠错** | 无 | **本机已安装应用动态热词直注 ASR**（Whisper + 豆包 `corpus.context`）+ **三层中文拼音模糊纠错**（全拼 / 方言平翘舌前后鼻音 / 声母替换）+ 后缀剥离 + **可视化词汇管理** |
| **窗口关闭安全** | 易盲目 `alt+f4` 误关 | 通用 **`close "App"`（Win32 `WM_CLOSE`）** 多窗口安全关闭 + 受保护应用守卫（`Antigravity`/`Freedive`）+ 实时前台校验 + 单轮单次 `alt+f4` 限制 |
| **绘图引擎** | 依赖模型直接拖拽 | **多模式绘图引擎**：自由运笔、参考图拆笔、**本地参考底图叠加**、流程图渲染、多轮视觉复核验收、画布防空笔校验、原画封闭区上色与**对称双眼精准改色** |
| **连续步骤执行** | 固定次数重复点击即硬中止 | 事件驱动 `_settle()` 与弹窗唤醒（~21 ms）、全双工 **`run.steer`** 任务中纠偏、前缀缓存统计（`cached_tokens` / `cache_hit_ratio`）、**断点续做**与计算器原生控件核对 |
| **文件与系统设置** | 仅基础应用打开 | 盘符/系统目录/嵌套路径直达；**可配置本地文件检索引擎**（自动 / Everything / Windows 资源管理器 / 内置目录检索）；**40+ Windows 系统设置页**、管理工具与系统音量/热键直达 |

---

## 性能优化架构

1. **本地确定性直达引擎（实测 2–9 ms）**：应用启动、盘符与本地目录、40+ Windows 设置页、网页检索、计算器（原生按钮输入与结果读回核对）、本地文件检索、系统音量与热键、光标听写（含浏览器页内搜索框自动聚焦与视觉降级）及画图原画改色均在本地直接执行，无需大模型推理与网络往返。
2. **GPU 语音模型常驻与投机预解码**：本地 Whisper / Qwen3-ASR 预热复用同一显存实例；语音停顿 40 ms / 120 ms 即启动投机预解码，短句听写最早在 **320 ms** 完成端点截断并提前校验焦点输入框。
3. **窗口快路径与低延迟视觉同步**：目标窗口已处前台时跳过 `EnumWindows` 遍历；活跃态截屏周期压低至 **0.06 s**；常规操作稳定等待 **0.22 s**；动作完成后立即唤醒下一帧抓取与 UIA 刷新；规划模型默认 `reasoning_effort=none` 以降低首字延迟（TTFT）。
4. **Harness 与模型分账（可替换模型）**：本地编排层独立负责紧凑指令、流式换行即派发、上下文压缩（含动作后经过时间与 `wait 300` 行为提示）、截图变化门控与本地快路径；模型只负责理解与决策。离线基准 `uv run python scripts/harness_benchmark.py` 单独测 harness 固定开销（不混入云端 TTFT/生成耗时），详细实现与局限见 [docs/HARNESS.md](docs/HARNESS.md)。

> **本机实测端到端路由耗时（Windows 11 + DeepSeek Flash）**：`打开下载文件夹` **2 ms** · `把眼睛涂成蓝色。` **3 ms** · `打开蓝牙设置` / `检索本地文件` **4 ms** · `打开计算器，计算 38×5` **9 ms**（含原生按钮输入与结果读回校验 `190`） · `实时只读问答` **1,087 ms**（零鼠标误操作）。

---

## 快速开始（三分钟跑通 · 简要使用教程）

> [!IMPORTANT]
> **配之前先看这一条：如果使用云端语音模型，需要配置「不止一个」模型的 API！**
> Freedive 把「看屏幕做决策」和「听懂你说话」拆成独立模块，**只填一个聊天大模型 Key 不能同时跑云端语音识别**：
>
> | 模块角色 | 是否必填 | 在哪填 | 说明 / 推荐组合 |
> | --- | --- | --- | --- |
> | **1. 主大脑（Planner · 视觉多模态 API）** | **必填** | **设置 → 常规** | 看屏幕、理解意图、操作电脑。推荐 **`DeepSeek V4.1 Flash`**（`deepseek:deepseek-flash`）或 **`GPT-6.1 Terra`**，`思考强度` 建议保持 `none`。 |
> | **2. 语音识别（STT · 听懂你说话）** | **用语音就必填** | **设置 → 语音** | **使用云端语音时必须单独再配第 2 个 API Key**！首推 **豆包 Seed-ASR 2.0**（`DOUBAO_ASR_TOKEN`，中文最准、300–500 ms）；也支持 Groq / OpenAI / Gemini / SenseVoiceSmall。若你有 NVIDIA 独显，也可改用本地离线 Whisper / Qwen3-ASR（免第 2 个 Key）。 |
> | **3. 语音播报（TTS · 说给你听）** | **默认免 Key** | **设置 → 语音** | v0.2.1 已默认升级为 **微软神经自然语音（Edge Neural）**（默认 **晓晓** `zh-CN-XiaoxiaoNeural`，可选晓伊/云希/云健/云扬等），**免费、不用填 Key、断网自动回退 SAPI5**。仅当你切到 OpenAI 兼容云端 TTS 时才需要额外 Key。 |
> | **4. 绘画设计 / 生图模型 API** | 可选 | **设置 → 绘画** | 留空则直接复用主大脑；想让画图出彩建议单独挂 **`gpt-6.3-astra`**（主大脑继续用 `deepseek-flash` 不拖慢日常操作，对比图见上方第 6 节）。 |
>
> **最省心推荐配置（共 2 个 API Key）**：`主大脑 = DeepSeek V4.1 Flash Key` + `语音识别 = 豆包 Seed-ASR 2.0 Key` + `语音播报 = 微软神经语音晓晓（免费免 Key）`。

### 第 1 步：安装与启动
- **独立安装包（推荐）**：前往 [Releases](https://github.com/wawo-123/freedive/releases) 下载 `Freedive-Windows-0.2.8-x64.msi` 并双击安装（内置独立 Python 3.13 运行时、Edge Neural TTS、UIA 与回声消除组件，无需预装开发环境）。
- **源码运行**：
  ```powershell
  git clone https://github.com/wawo-123/freedive.git
  cd freedive
  uv sync --locked --python 3.13
  .\start_freedive.bat
  ```
  > 首次启动默认是 `fake:demo` + `Dry-run` 安全模式（不会乱点鼠标），按下面第 2–4 步填好 API 后再切到 **Drive** 模式即可真操控电脑。

### 第 2 步：配第 1 个 API — 主大脑（Planner，必填）
1. 打开 **设置 → 常规**。
2. 选择支持**视觉理解（多模态）**的供应商和模型，填好对应 **API Key**（用 Windows DPAPI 本地加密保存于 `%APPDATA%\Freedive\secrets.dpapi`）：
   - **DeepSeek**：`deepseek:deepseek-flash`（推荐，速度快）
   - **OpenAI / 兼容中转站**：`openai:<model>` + 可选 `Base URL`
   - 也支持 **Gemini**、**Anthropic**、**OpenRouter**、**本机 ChatGPT 登录** 或 **Ollama / LM Studio**。
3. **思考强度 (`reasoning_effort`)** 建议保持 **`none`**（响应最快、TTFT 最低）。

### 第 3 步：配第 2 个 API — 云端语音识别 STT（使用云端语音时必填）

> **为什么单独强调第 2 个 API？** 语音识别的准确率与延迟直接决定 Freedive 80% 的体验。**没有 NVIDIA 独显、或者觉得本地 Whisper 太慢/总听错字的用户，强烈建议单独再开通豆包 Seed-ASR 2.0**（中文与中英混说最准，实测 300–500 ms 返回，和主大脑不是同一个 Key）。

#### 首选推荐：豆包语音 Seed-ASR 2.0（`doubao:volc.seedasr.sauc.duration`）获取 Key 流程
1. 打开 **火山引擎语音技术控制台**：https://console.volcengine.com/speech/app （手机号注册并完成个人实名认证）。
2. 左侧菜单找到 **语音识别 → 豆包流式语音识别模型 2.0**（资源 ID：`volc.seedasr.sauc.duration`），点击 **开通服务 / 领取免费体验额度**。
3. 创建应用后进入 **API Key 管理 / 访问凭证**，复制生成的 **API Key**。
4. 回到 Freedive **设置 → 语音**：
   - **语音识别预设** 选择 **`豆包语音 Seed-ASR 2.0`**；
   - 将 API Key 粘贴到 **`DOUBAO_ASR_TOKEN`**；
   - **`DOUBAO_ASR_APP_ID` 留空即可**（新版单 Key 自动走 `X-Api-Key`；仅旧版应用同时提供 App ID + Access Token 时才两项都填）；
   - 点击 **保存**。

> 其他云端 STT 备选（同样需要独立配置对应厂商 Key）：Groq Whisper Turbo（`GROQ_API_KEY`）、OpenAI `gpt-4o-mini-transcribe`（`OPENAI_API_KEY`）、Gemini（`GEMINI_API_KEY`）及兼容接口 SenseVoiceSmall（需填 `STT 接口地址` + 对应 Key）。

#### 离线语音输入（仅限不想配第 2 个 Key 且有 NVIDIA 独显的用户）
在 **设置 → 语音** 选择本地模型预设后，内置引擎会自动下载并缓存权重（国内可设环境变量 `HF_ENDPOINT=https://hf-mirror.com` 加速）：

| 离线语音模型 | 配置值 | 显存参考 | Hugging Face 官方源 | 国内镜像 (HF-Mirror) |
| --- | --- | --- | --- | --- |
| **Qwen3-ASR 0.6B（离线中文/方言优选）** | `qwen3-asr:0.6b` | ~2 GB | https://huggingface.co/Qwen/Qwen3-ASR-0.6B | https://hf-mirror.com/Qwen/Qwen3-ASR-0.6B |
| **Qwen3-ASR 1.7B（离线高精旗舰）** | `qwen3-asr:1.7b` | ~5 GB | https://huggingface.co/Qwen/Qwen3-ASR-1.7B | https://hf-mirror.com/Qwen/Qwen3-ASR-1.7B |
| **Faster-Whisper small（轻量默认）** | `whisper:small` | ~1 GB | https://huggingface.co/Systran/faster-whisper-small | https://hf-mirror.com/Systran/faster-whisper-small |
| **Faster-Whisper medium** | `whisper:medium` | ~2.5 GB | https://huggingface.co/Systran/faster-whisper-medium | https://hf-mirror.com/Systran/faster-whisper-medium |
| **Faster-Whisper large-v3-turbo** | `whisper:large-v3-turbo` | ~3.5 GB | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo | https://hf-mirror.com/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| **Windows 系统离线识别** | `windows:zh-CN` | 0 (CPU) | 系统自带，无需下载 | 系统自带，无需下载 |

### 第 4 步：语音播报 TTS（已默认升级好听音色，无需 Key）
- 打开 **设置 → 语音 → 播报引擎**，默认即为 **微软神经自然语音 (Edge Neural · 免费免 Key)**，默认音色 **晓晓 · 温暖自然女声**（`zh-CN-XiaoxiaoNeural`），可一键切换 **晓伊 / 云希 / 云健 / 云扬 / 曉臻 / Aria / Guy** 并点 **试听** 预览效果；断网时自动回退 Windows 本地 SAPI5。
- 如需更高自定义度，也可切换为 **OpenAI 兼容自然语音**（复用或单独填 `OPENAI_API_KEY` 与 Base URL）。

### 第 5 步：切换到 Drive 模式并开始使用
1. 在顶部悬浮条或 **设置 → 常规** 勾选 **允许 Drive 模式** 并切到 **Drive**（**连按两下 `Esc`** 随时急停）。
2. 先点 **试音** 确认麦克风和 STT 识别正常（推荐用物理麦克风，默认已开启回声消除）。
3. **常用操作入口**：
   - **按住 `F8` 或 `Ctrl+Space` 说话**，松开即执行；或开启悬浮条 **实时** 开关体验免按键全双工对话。
   - **屏幕问答 & 标注**：「帮我看看屏幕上这道题怎么解」「把正方形面积标注在屏幕上」「在当前屏幕上画一个粉色的爱心」「在屏幕上画一颗五角星」「清除屏幕标注」。
   - **一键办公/开发**：「打开计算器算 38*5」「打开记事本记一下……」「打开 B 站搜索……」「整理桌面文件夹……」「打开蓝牙设置」。
   - **长程复合任务**：支持一句话拆解多个顺序任务并自动接续执行（只读问答可并行回答）。

### 常见排错（新手必看）
- **「语音没反应 / 一直听错」**：确认是否已配第 2 个 API（云端 STT 的 `DOUBAO_ASR_TOKEN`）；没有独显别硬跑本地 Whisper。
- **「光回复不动鼠标」**：检查顶部模式是否还在 `Dry-run` 或 `Guide`，切到 `Drive` 才会真实操控电脑。
- **「启动报错 / 连不上 Brain」**：查看 `%APPDATA%\Freedive\brain.log`，修改并保存设置会自动重试。
- **「录屏里看不到悬浮框」**：默认开启防截屏保护（`WDA_EXCLUDEFROMCAPTURE`），以免模型截屏拍到自己；如需录制演示可设 `FREEDIVE_ALLOW_CAPTURE=1`。

> 完整操作细节（剪映口述剪辑、画图引擎、自定义词汇纠偏、MCP 接入）见 [中文使用手册](README_WINDOWS.md)。
- *进阶可选*：如需全离线本地视觉模型，亦兼容 [Ollama](https://ollama.com/download)（如 `ollama:qwen2.5vl:7b`）与 [LM Studio](https://lmstudio.ai/)；全盘文件检索可选配 [Everything](https://www.voidtools.com/downloads/)（也可直接用设置里内置的 Windows 资源管理器或本地目录检索）。

---

## 赞助与支持项目

如果你觉得 Freedive 好用、帮你省了时间，欢迎通过以下方式支持作者持续迭代 Windows 版本：

- **点亮 Star & 转发**：给本项目点个 ⭐ Star，或分享给同样使用 Windows 的朋友。
- **直接赞助 / 商业闭源授权 / 定制部署**：点击仓库顶部的 **Sponsor（赞助）** 按钮，或通过 [商业授权与支持入口](https://github.com/wawo-123/freedive/issues/new?template=commercial.yml) 联系作者（也欢迎提交 Issue 反馈体验问题）。

---

## 友情链接

以下为作者个人维护的独立站点（与 Freedive 本体运行无绑定，按需访问）：

- **在线实用工具站**：[veryusefultools.com](https://veryusefultools.com)（日常效率在线小工具集合）
- **鹊桥 AI API 中转站**：[queqiaozhongzhuan.top](https://queqiaozhongzhuan.top)（OpenAI 兼容接口中转服务；*注：当前所支持的模型以站内实际在售列表为准，暂未覆盖所有厂商如 DeepSeek 全系列，请按需查看选配*）

---

## 开源声明与双协议授权

本项目由 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 独立演进并维护。

> **标准开源协议 GNU AGPL-3.0 + 商业闭源双授权（Dual-Licensed）**

- 本项目原创代码、架构改进、文档与界面素材采用 OSI 标准开源协议 **[GNU AGPL-3.0](LICENSE)** 开源发布：个人日常使用、学习研究、修改与免费分享完全免费，须保留 `@wawo-123` 版权署名并遵守 AGPL-3.0 开源条款。
- 如需在闭源商业产品、商业分发或托管服务中使用而免除 AGPL-3.0 源码公开义务，请获取商业授权，详见 **[COMMERCIAL.md](COMMERCIAL.md)**。
- 上游 Freefall 原有代码继续适用 [MIT 许可](LICENSE-UPSTREAM)，第三方组件遵循各自开源许可（[NOTICE.md](NOTICE.md)）。
