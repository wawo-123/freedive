# Freedive Harness 与模型分账优化

参考 Zane Chee（@injaneity）关于「Harness 与 Model 分开看」的讨论，以及 FlashCUA 的 harness 优化实践，Freedive 把**本地编排层（Harness）**与**云端视觉模型（Model）**分开衡量：

- **Harness 负责**：指令压缩、流式解析与派发、截图/UIA 管线、上下文压缩、等待与重试行为约束、本地确定性快路径、安全与防抖保护。
- **Model 负责**：理解屏幕与自然语言、生成下一步动作。Freedive 不绑定某个模型，可独立切换 DeepSeek / OpenAI / Gemini / OpenRouter / 本地模型。

> 不要用端到端演示来推断「harness 提速」或「模型变强」。Harness 的收益必须用离线基准单测；真实任务准确率仍需按模型、界面与任务类型分别评估。

## 已落地的 Harness 优化

| 方向 | Freedive 实现 | 改动位置 |
|---|---|---|
| 紧凑动作语言 | 每行一个命令，流式换行即执行；无 JSON/XML 包装 | `src/freedive/commands.py` |
| 流式执行 | `LineParser` 增量切行，命令在模型继续输出时进入队列并派发 | `src/freedive/brain/loop.py` |
| 管线重叠 | 后台连续截图 + 变化门控；动作后等待应用响应；UIA 扫描节流时直接复用 0.25 s 内的新鲜元素表，避免每轮固定等待；可并行 `step_done` 提前验收 | `src/freedive/winapp/client.py`、`brain/loop.py` |
| 行为提示（Elapsed Time） | 上下文中加入 `Last action: … (N ms before this request)`；截图未变时区分「动作后尚未刷新（建议 `wait 300`）」与「等待后仍无变化（检查焦点/换控件）」，避免盲目重复点击或换快捷键 | `brain/prompt.py`、`brain/loop.py` |
| 上下文压缩 | `compact_confirmed` 保留近期操作与历史失败；Feedback/Notes 自动折叠相邻重复并限制单条长度 | `brain/guard.py`、`brain/prompt.py` |
| 视觉复用 | 64×36 缩略图缓存与精确逐轮 diff；相同截图复用解码结果 | `brain/visual_reuse.py`、`brain/guard.py` |
| 坐标/越界保护 | 解析阶段按当前截图像素或 0–1000 网格校验越界、禁用控件、过期元素 | `commands.py`、`elements.py` |
| 本地确定性路由 | 应用/文件夹/系统设置/计算器/音量/输入等高频命令在调用模型前本地命中（无网络、无推理） | `src/freedive/instant.py`、`winapp/utilities.py` |

## 离线 Harness 基准

脚本只使用本地脚本化模型与 dry-run，不访问网络、不调用 API Key、不注入真实输入：

```powershell
.venv\Scripts\python.exe scripts\harness_benchmark.py
.venv\Scripts\python.exe scripts\harness_benchmark.py --json --iterations 50
```

输出示例（每次实测数值随机器变化）：

- Prompt 静态长度、典型上下文字符数、`chars / 4` 粗略 token 估计与构建耗时；
- 本地 `instant.match` 路由每条短语耗时与命中数；
- 5 字符分片下 `LineParser` 解析命令数与单条耗时；
- 64×36 缩略图解码 / 对比耗时；
- 流式阻塞探针：模型在首条命令后停顿 100 ms 时，首条命令在流结束前被解析/派发的时间差；
- 零模型延迟下 `Brain.run`（3 个动作 + done）的纯 harness 耗时。

## 局限（必须如实说明）

1. **不消除云端模型 TTFT 与生成时间**。真机端到端延迟里模型与语音识别通常占大头，harness 只压缩自身固定开销与错误重试。
2. **GPU 推理层技巧不在本仓库范围**：NVFP4、megakernel、投机解码、QUIC 等属于 FlashCUA 自建推理栈；Freedive 是云端多模型客户端。
3. **基准不是任务成功率**。离线数字仅衡量 harness 固定开销与管线属性；准确率/鲁棒性需单独用真实界面任务测试。
4. **坐标偏差因模型而异**。0–1000 网格与像素空间已分别校验，部分 VLM 仍可能存在固定 Y 偏移；出现持续偏差时应优先用 UIA `#N` 或 `inspect` 核对，而不是当成 harness 提速。
5. **模型可替换**。切换不同 provider 后，TTFT、指令遵循、坐标习惯都会变化；评测时请固定 harness 版本，分别报告模型与 harness 指标。
