# 代码来源与许可边界

本项目是 [Freefall](https://github.com/walidboulanouar/freefall) 的独立 Windows 社区移植。Freefall contributors 的原有代码、协议和测试保留 [原始 MIT 声明](LICENSE-UPSTREAM)。本版本没有获得上游或所适配应用的官方背书。

本次发布以 [上游版本 8921e06](https://github.com/walidboulanouar/freefall/tree/8921e06d6e568c18507f24c5beaf840bd7038c04) 作为源码比对参考。它也是 [Swift 协议声明](protocol/README.md) 的参考来源。此版本号仅用于比对，不表示本地每个文件都来自同一提交。

- Windows 版的主要新增实现集中在 `src/freefall/winapp/`、`src/freefall/painter/`、`src/freefall/desktop_tasks.py`、`src/freefall/video.py` 以及中文语音处理和 Windows 控件适配模块。
- `instant.py`、`server/`、`brain/`、`audio/stt.py`、`protocol/` 及部分测试等文件同时含有上游内容与本版改动。文件所在目录不改变原有内容的授权。仅许可人有权授权的原创贡献适用 [本版许可](LICENSE)。
- Python 依赖、第三方模型与桌面应用分别受各自许可和服务条款约束。仓库提供依赖清单与锁文件，不附带模型权重、API 凭据或目标桌面应用。
