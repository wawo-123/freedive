<div align="center">

# Freefall for Windows

**用中文说出下一步，Windows 动手，浮条告诉你做到了哪一步。**

Voice control for Windows · Mandarin dictation · On-screen feedback

[快速开始](#快速开始)　·　[使用手册](README_WINDOWS.md)　·　[个人免费许可](LICENSE)　·　[商用授权](COMMERCIAL.md)

<img src="docs/bar.png" width="680" alt="Freefall 浮条显示实时监听、麦克风音量和已核对的计算器结果">

</div>

按住 **F8** 说「打开计算器，计算二十八乘五」。Freefall 听完后找到计算器，输入算式，再读回结果栏。你可以看到它听到了什么，也能分清哪些操作已经核对、哪些还需要你确认。

| 说话时 · 临时字幕 | 操作后 · 结果回执 |
| --- | --- |
| ![实时识别打开计算器，计算二十八乘五](docs/listening.png) | ![已核对计算器 28×5 等于 140](docs/receipt.png) |

<sub>上图用客户端原生控件和示例数据展示同一条任务。耗时随硬件、模型和窗口状态变化。</sub>

## 试试这些说法

| 场景 | 可以直接说 | 你会看到什么 |
| --- | --- | --- |
| **连续找文件** | 「用 Everything 搜索 FPGA」→「换成无线电」→「再换成 SDR」 | 只改同一个前台搜索框。窗口、原词发生变化或超过两分钟，需重新指定目标。 |
| **在光标处听写** | 「在这个页面输入，今天下午三点开会」 | 核对当前输入框，写入正文并尝试读回。默认保留草稿。 |
| **把任务交给桌面 AI** | 「填入 ChatGPT，帮我整理会议提纲」 | 把任务送到对应桌面应用。支持 ChatGPT 工作应用、Antigravity 和 DeepSeek Harness，区分填草稿和提交。 |
| **剪映时间线** | 「在剪映里回到开头，再往后三帧」 | 绑定剪辑窗口后按顺序导航。常用的导航步骤可以命名保存，下一次直接调用。 |
| **在画图里创作** | 「用自由运笔画一朵粉白相间的玫瑰」 | 设计笔画、查看预览，再在画布上绘制。支持参考图、多轮修改和处理旧画保存提示后续画。 |

部分功能依赖已安装并登录的目标应用、兼容的界面和快捷键。绘画设计、视觉复核和参考图还可能需要相应的模型服务。详见 [Windows 使用手册](README_WINDOWS.md)。

## 这个 Windows 版做了什么

- **中文口述可以停顿。** 本机 Whisper 支持临时字幕、音量反馈和半句等待。说到「打开」停下来，字幕会提示等你补充。系统播放声音过滤默认开启，可在设置中关闭。
- **简单操作就地完成。** 计算器、Everything 和部分剪映导航有本地执行路径。需要判断界面的任务可以结合窗口控件、屏幕画面和规划模型。OCR 文字用于辅助识别。
- **结果有依据。** 「已核对」表示读回了目标内容。「操作已执行」可能只表示收到按键或点击回执。剪映等场景仍需检查实际画面。
- **你随时可以接管。** 真实操作需要开启 Drive。支持语音叫停、浮条急停和双击 Esc。切换窗口、权限不匹配和用户接管都可能中止执行。

## 快速开始

推荐 **Windows 11 x64、CPython 3.13、Git 和 [uv](https://docs.astral.sh/uv/)**。首次安装需要联网下载依赖，首次启用本机语音还需要 Whisper 模型。

```powershell
git clone https://github.com/wawo-123/freefall-win.git
cd freefall-win
uv sync --locked --python 3.13
.\start_freefall.bat
```

1. **先试音。** 在控制台点「试音」，说完点「结束试音」。这一步只转写。按住 **F8** 或 **Ctrl + 空格** 可发出正式指令，也可在浮条打开「实时」。
2. **先看演练。** 初始设置为 `fake:demo` 和 `Dry-run`。演练不会点击桌面。要让模型看屏并规划，先在设置中选用可理解图片的模型并配置连接。
3. **再操作。** 确认目标窗口后选择 **Drive** 并明确授权，建议保留操作确认。先用计算器试一条指令，避免用重要文件做第一次测试。

> **隐私与安全**　使用云端规划或绘画服务时，任务文字、截图或画面片段可能发送给你选择的服务商。本地语音识别只说明转写发生在本机。请避开密码、支付页面和敏感文件。已经发出的点击和按键无法靠急停撤回。

## 开发与验证

```powershell
uv sync --locked --extra dev --python 3.13
uv run --locked --extra dev python -m pytest
```

语音检测与回声过滤测试会在临时目录用 Windows 语音合成生成样本，请安装简体中文系统语音。测试无需提供个人录音。

[语音识别与断句](src/freefall/audio/) · [原生桌面端](src/freefall/winapp/) · [绘画与复核](src/freefall/painter/) · [通信协议](protocol/README.md) · [Windows 窗口回归用例](tests/test_windows_utilities.py)

[桌面联测脚本](scripts/windows_probe.py) 会打开测试窗口并实际移动鼠标。请先阅读 [桌面自测说明](README_WINDOWS.md#windows-桌面自测)，在空闲桌面运行。反馈问题时欢迎提供脱敏后的指令、识别结果、操作模式和失败步骤。

## 来源与许可

这是 **@wawo-123** 基于 [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall) 开发的独立 Windows 社区版本。感谢上游 Freefall 贡献者。

**源码公开（source-available） · 个人非商业使用免费 · 商用须事先取得书面授权**

本版原创增量适用 [个人非商业使用许可](LICENSE)。企业内部部署、付费项目、商业集成和转售等用途请 [申请商用授权](COMMERCIAL.md)。上游原有内容继续适用 [MIT 许可](LICENSE-UPSTREAM)，第三方组件保留各自的许可。详见 [来源说明](NOTICE.md)。
