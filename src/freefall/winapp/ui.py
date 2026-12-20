"""Windows System Tray, Floating Dive Bar, Console + History Window, and Settings Dialog (PySide6)."""
from __future__ import annotations

from datetime import datetime
import threading
import time

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QProgressBar,
    QSpinBox,
    QScrollArea,
    QSystemTrayIcon,
    QSizePolicy,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..desktop_tasks import APPS, parse_desktop_task
from .journal import RunRecord
from .overlay import exclude_from_capture
from .secrets import KEY_ENV_NAMES, AppSettings, load_secrets, save_secrets

DARK_QSS = """
QWidget {
    background-color: #0f172a;
    color: #f1f5f9;
    font-family: 'Segoe UI', 'Microsoft YaHei UI', sans-serif;
    font-size: 13px;
}
QLineEdit, QComboBox, QSpinBox, QTextEdit, QListWidget {
    background-color: #1e293b;
    border: 1px solid #334155;
    border-radius: 8px;
    padding: 7px 10px;
    color: #f8fafc;
}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QListWidget:focus {
    border: 1px solid #38bdf8;
}
QListWidget::item {
    padding: 6px 8px;
    border-bottom: 1px solid #1e293b;
    border-radius: 6px;
}
QListWidget::item:hover { background-color: #273549; }
QListWidget::item:selected { background-color: #0284c7; color: #ffffff; }
QTabWidget::pane {
    border: 1px solid #1e293b;
    border-radius: 8px;
    top: -1px;
}
QTabBar::tab {
    background: #1e293b;
    color: #94a3b8;
    padding: 6px 14px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 4px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background: #0284c7;
    color: #ffffff;
}
QPushButton {
    background-color: #1e293b;
    border: 1px solid #334155;
    border-radius: 8px;
    padding: 7px 12px;
    color: #f1f5f9;
    font-weight: 600;
}
QPushButton:hover { background-color: #334155; }
QPushButton#primaryBtn {
    background-color: #0284c7;
    border: none;
    color: #ffffff;
}
QPushButton#primaryBtn:hover { background-color: #0369a1; }
QPushButton#dangerBtn {
    background-color: #991b1b;
    border: none;
    color: #ffffff;
}
QPushButton#dangerBtn:hover { background-color: #b91c1c; }
QPushButton#modeBtn[active="true"] {
    background-color: #0284c7;
    border: 1px solid #38bdf8;
    color: #ffffff;
}
"""

PROVIDER_PRESETS = [
    ("Demo (离线脚本，无需 Key)", "fake:demo"),
    ("ChatGPT（本机 Codex 登录）", "chatgpt:"),
    ("GPT 6.1 Terra · Magpie 自动路由 (auto)", "openai:auto/gpt-6.1-terra"),
    ("GPT 6.1 Terra · Magpie 固定路由 (codex)", "openai:codex/gpt-6.1-terra"),
    ("OpenRouter", "openrouter:anthropic/claude-3.5-haiku"),
    ("OpenAI Official", "openai:gpt-4o-mini"),
    ("Anthropic", "anthropic:claude-3-5-sonnet-latest"),
    ("Google Gemini", "gemini:gemini-2.5-flash"),
    ("Ollama (本地模型)", "ollama:qwen2.5vl:7b"),
    ("LM Studio (本地模型)", "lmstudio:local-model"),
    ("OpenAI 兼容接口", "openai-compatible:default"),
]


def make_tray_icon(color: str = "#38bdf8") -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#0f172a"))
    p.setPen(QColor(color))
    p.drawRoundedRect(4, 4, 56, 56, 16, 16)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(18, 18, 28, 28)
    p.end()
    return QIcon(pix)


class SettingsDialog(QDialog):
    _check_done = Signal(bool, str)

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Freefall Windows 设置")
        self.setMinimumWidth(520)
        self.setStyleSheet(DARK_QSS)
        self._settings = settings
        secrets = load_secrets()

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        general, painting = QWidget(), QWidget()
        tabs.addTab(general, "常规")
        art_scroll = QScrollArea()
        art_scroll.setWidgetResizable(True)
        art_scroll.setWidget(painting)
        tabs.addTab(art_scroll, "绘画")
        speech = QWidget()
        voice_scroll = QScrollArea()
        voice_scroll.setWidgetResizable(True)
        voice_scroll.setWidget(speech)
        tabs.addTab(voice_scroll, "语音")
        self._compact_bar = QCheckBox("启动时在屏幕顶部显示精简浮条")
        self._compact_bar.setChecked(settings.compact_bar)
        voice = QFormLayout(speech)
        voice.setSpacing(14)
        self._mic_choice = QComboBox()
        self._mic_choice.setMinimumContentsLength(18)
        self._mic_choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._mic_choice.addItem("跟随 Windows 默认麦克风", "")
        try:
            import sounddevice as sd
            from .voice_input import microphones
            for name in microphones(sd):
                self._mic_choice.addItem(name, name)
        except Exception:
            self._mic_choice.setToolTip("未读取到设备列表，请检查麦克风连接")
        if self._mic_choice.findData(settings.microphone) < 0:
            self._mic_choice.addItem("已断开 · " + settings.microphone, settings.microphone)
        self._mic_choice.setCurrentIndex(self._mic_choice.findData(settings.microphone))
        voice.addRow("输入设备", self._mic_choice)
        self._filter_system_audio = QCheckBox("过滤电脑播放声音（回声消除）")
        self._filter_system_audio.setChecked(settings.filter_system_audio)
        voice.addRow(self._filter_system_audio)
        filter_help = QLabel("降低视频、音乐和系统播报被识别为指令的概率。仅在录音时读取 Windows 默认输出作为本机参考，不保存或上传参考音频。切换扬声器后请重新开始录音。")
        filter_help.setWordWrap(True)
        filter_help.setStyleSheet("color: #a7bed3; font-size: 13px;")
        voice.addRow(filter_help)
        self._captions = QCheckBox("在屏幕上显示音量、实时字幕和最终识别结果")
        self._captions.setChecked(settings.voice_captions)
        voice.addRow(self._captions)
        self._fast_dictation = QCheckBox("连续监听时加快短句听写（停顿较多时可关闭）")
        self._fast_dictation.setChecked(settings.fast_dictation)
        self._fast_dictation.setToolTip("本机 GPU 完整识别出短句正文后，最早在停顿 320 毫秒时结束收音。其他口令仍按原时长等待。")
        voice.addRow(self._fast_dictation)
        self._voice_screens = QCheckBox("说话时跟踪当前窗口，记住画面变化")
        self._voice_screens.setChecked(settings.voice_screens)
        voice.addRow(self._voice_screens)
        self._voice_prelook = QCheckBox("允许模型在我说完前预读画面（额外调用）")
        self._voice_prelook.setChecked(settings.voice_prelook)
        self._voice_prelook.setEnabled(settings.voice_screens)
        self._voice_screens.toggled.connect(self._voice_prelook.setEnabled)
        voice.addRow(self._voice_prelook)
        screen_help = QLabel("本地 Whisper 模式下，说到屏幕内容时，首轮规划可带上同一句话期间最多两张较早的主屏截图。"
                             "切换窗口会丢弃历史。预读默认关闭，开启后每句话可提前向规划模型发送最多两张主屏截图，"
                             "可能包含其他窗口并产生费用。预读只观察，等整句识别后才执行。")
        screen_help.setWordWrap(True)
        screen_help.setStyleSheet("color: #a7bed3; font-size: 13px;")
        voice.addRow(screen_help)
        help_text = QLabel("按住 F8 或 Ctrl+空格说话，松开后再执行。任务进行时，可说「急停」或连按两次 Esc 停止。想先检查识别效果，可在控制台点击「试音」，再点一次结束。试音会关闭实时语音，只在本机转写，不执行指令。\n\n本地 Whisper 使用 GPU 时会边听边显示字幕。CPU 模式或外部识别服务在说完后显示结果。识别模型可在常规页修改。")
        help_text.setWordWrap(True)
        help_text.setStyleSheet("color: #a7bed3; font-size: 13px;")
        voice.addRow(help_text)
        general_layout = QVBoxLayout(general)
        art = QFormLayout(painting)
        art.setSpacing(12)
        self._paint_mode = QComboBox()
        for title, key in [("自动 · 自由运笔或参考图", "auto"), ("自由运笔 · 不调用生图", "direct"), ("参考图绘制", "reference")]:
            self._paint_mode.addItem(title, key)
        self._paint_mode.setCurrentIndex(max(0, self._paint_mode.findData(settings.paint_mode)))
        art.addRow("绘制方式", self._paint_mode)
        self._paint_design = QCheckBox("让模型设计构图、配色和运笔方式")
        self._paint_design.setChecked(settings.paint_design)
        art.addRow(self._paint_design)
        self._paint_provider = QLineEdit(settings.paint_provider)
        self._paint_provider.setPlaceholderText("留空跟随 Planner，也可填 vendor:model")
        model_row = QHBoxLayout()
        model_row.addWidget(self._paint_provider, 1)
        self._astra = QPushButton("填入 Astra")
        self._astra.setAutoDefault(False)
        self._astra.setToolTip("使用常规页的 OpenAI 兼容网关，请确认网关提供此模型")
        self._astra.clicked.connect(self._use_astra)
        model_row.addWidget(self._astra)
        art.addRow("美术设计模型", model_row)
        self._paint_review = QCheckBox("让设计模型观察预览、修改画面并验收")
        self._paint_review.setChecked(settings.paint_review)
        art.addRow(self._paint_review)
        self._paint_rounds = QSpinBox()
        self._paint_rounds.setRange(1, 5)
        self._paint_rounds.setValue(settings.paint_rounds)
        self._paint_rounds.setSuffix(" 轮")
        self._paint_rounds.setEnabled(settings.paint_review)
        self._paint_review.toggled.connect(self._paint_rounds.setEnabled)
        self._paint_timeout = QSpinBox()
        self._paint_timeout.setRange(30, 180)
        self._paint_timeout.setValue(settings.paint_timeout_s)
        self._paint_timeout.setSuffix(" 秒")
        limits = QHBoxLayout()
        limits.addWidget(self._paint_rounds)
        limits.addSpacing(12)
        limits.addWidget(QLabel("单次请求时限"))
        limits.addWidget(self._paint_timeout)
        art.addRow("最多看图", limits)
        hint = QLabel("首稿后可提前通过，最后一轮只验收。每轮都可能消耗额度。\n指令示例  自由运笔画一只橘猫")
        hint.setStyleSheet("color: #94a3b8; font-size: 12px;")
        art.addRow(hint)
        self._paint_watch = QCheckBox("本机检查新画布是否空白，首笔未落下时最多重试一次")
        self._paint_watch.setChecked(settings.paint_watch_canvas)
        art.addRow(self._paint_watch)
        self._paint_canvas_review = QCheckBox("实操完成后将新画布的绘制区域发送给设计模型复核")
        self._paint_canvas_review.setChecked(settings.paint_canvas_review)
        art.addRow(self._paint_canvas_review)
        self._image_model = QLineEdit(settings.image_model)
        self._image_model.setPlaceholderText("留空禁用在线生图")
        self._image_base_url = QLineEdit(settings.image_base_url)
        self._image_base_url.setPlaceholderText("留空复用常规 Base URL")
        self._image_fallback = QCheckBox("主生图不可用时尝试备用模型（可能额外计费）")
        self._image_fallback.setChecked(settings.image_fallback_enabled)
        self._image_fallback_model = QLineEdit(settings.image_fallback_model)
        self._image_fallback_model.setPlaceholderText("可选，例如另一个可用生图模型")
        self._image_fallback_base_url = QLineEdit(settings.image_fallback_base_url)
        self._image_fallback_base_url.setPlaceholderText("留空沿用主生图地址")
        art.addRow("生图模型", self._image_model)
        art.addRow("生图 Base URL", self._image_base_url)
        form = QFormLayout()
        form.setSpacing(10)

        self._preset = QComboBox()
        for label, val in PROVIDER_PRESETS:
            self._preset.addItem(label, val)
        self._preset.setCurrentIndex(self._preset.findData(settings.provider))
        self._provider_edit = QLineEdit(settings.provider)
        self._preset.currentIndexChanged.connect(self._on_preset_changed)

        self._decider_edit = QLineEdit(settings.decider)
        self._decider_edit.setPlaceholderText("local / openai:gpt-4o-mini / structured:...")
        self._stt_edit = QLineEdit(settings.stt)
        self._stt_edit.setPlaceholderText("whisper:small (本机GPU) / whisper:base / windows:zh-CN")
        self._base_url_edit = QLineEdit(settings.base_url)
        self._base_url_edit.setPlaceholderText("可选，例如 http://127.0.0.1:3425/v1")

        # OpenSky-inspired Check Model connectivity & latency probe row
        url_row = QHBoxLayout()
        url_row.addWidget(self._base_url_edit, 1)
        self._check_btn = QPushButton("检测连通")
        self._check_btn.clicked.connect(self._run_model_check)
        url_row.addWidget(self._check_btn)

        self._check_label = QLabel("")
        self._check_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self._check_label.setWordWrap(True)
        self._check_done.connect(self._on_check_done)

        form.addRow("模型预设", self._preset)
        form.addRow("Planner 模型", self._provider_edit)
        form.addRow("Decider 模型", self._decider_edit)
        form.addRow("语音识别 (STT)", self._stt_edit)
        form.addRow("自定义 Base URL", url_row)
        form.addRow("", self._check_label)

        self._key_edits: dict[str, QLineEdit] = {}
        for env_name in KEY_ENV_NAMES:
            ed = QLineEdit(secrets.get(env_name, ""))
            ed.setEchoMode(QLineEdit.EchoMode.Password)
            ed.setPlaceholderText("使用 Windows DPAPI 加密保存，留空则读系统环境变量")
            self._key_edits[env_name] = ed
            if env_name == "FREEFALL_IMAGE_API_KEY":
                ed.setPlaceholderText("不同服务需单独填密钥，同一服务可留空")
                art.addRow("生图 API Key", ed)
                art.addRow(self._image_fallback)
                art.addRow("备用生图模型", self._image_fallback_model)
                art.addRow("备用生图 Base URL", self._image_fallback_base_url)
            elif env_name == "FREEFALL_IMAGE_FALLBACK_API_KEY":
                ed.setPlaceholderText("不同服务需单独填密钥，同一服务可留空")
                art.addRow("备用生图 API Key", ed)
            else:
                form.addRow(env_name, ed)
        hint = QLabel("自动模式下，参考图服务不可用时由美术设计模型改用自由运笔。指定参考图时只尝试生图。\n本地图片只在本机拆笔。局部添画不上传原画布。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 12px;")
        art.addRow(hint)

        for control in (self._image_fallback_model, self._image_fallback_base_url,
                        self._key_edits["FREEFALL_IMAGE_FALLBACK_API_KEY"]):
            control.setEnabled(self._image_fallback.isChecked())
            self._image_fallback.toggled.connect(control.setEnabled)

        self._allow_drive = QCheckBox("允许 Drive 模式（接管真实鼠标和键盘，随时可按两下 Esc 急停）")
        self._allow_drive.setChecked(settings.allow_drive)
        self._confirmations = QCheckBox("高风险操作前弹窗确认（发送、删除、付款、密码、Alt+F4）")
        self._confirmations.setChecked(settings.confirmations)
        self._tts = QCheckBox("启用 Windows 本地语音播报（SAPI5，无需 Key）")
        self._tts.setChecked(settings.tts_enabled)
        self._auto_brain = QCheckBox("自动启动并托管本地 Brain 服务 (ws://127.0.0.1:8765)")
        self._auto_brain.setChecked(settings.auto_start_brain)

        general_layout.addLayout(form)
        general_layout.addSpacing(6)
        general_layout.addWidget(self._allow_drive)
        general_layout.addWidget(self._confirmations)
        general_layout.addWidget(self._compact_bar)
        general_layout.addWidget(self._tts)
        general_layout.addWidget(self._auto_brain)
        layout.addSpacing(8)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _run_model_check(self) -> None:
        provider_spec = self._provider_edit.text().strip()
        base_url = self._base_url_edit.text().strip().rstrip("/")
        api_key = self._key_edits.get("OPENAI_API_KEY").text().strip() if "OPENAI_API_KEY" in self._key_edits else ""
        self._check_btn.setEnabled(False)
        self._check_label.setText("正在探测模型端点连通性与响应延迟...")
        self._check_label.setStyleSheet("color: #38bdf8; font-size: 12px;")

        def worker() -> None:
            import httpx

            vendor, _, model_id = provider_spec.partition(":")
            if vendor in ("chatgpt", "codex"):
                from ..providers.chatgpt import find_codex, login_status
                exe = find_codex()
                ok = bool(exe and login_status(exe) == "chatgpt")
                self._check_done.emit(ok, "已检测到本机 ChatGPT 登录，未发起模型请求。" if ok
                                      else "请检查本机 Codex 安装与 ChatGPT 登录。")
                return
            if vendor == "fake":
                self._check_done.emit(True, "离线 Demo 可用。桌面转交可在 Drive 模式使用。")
                return
            url = base_url or ("https://api.openai.com/v1" if vendor == "openai" else "")
            if not url:
                self._check_done.emit(False, f"未填写 Base URL，无法探测 {provider_spec}")
                return
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            t0 = time.perf_counter()
            try:
                resp = httpx.get(f"{url}/models", headers=headers, timeout=8.0)
                ms = (time.perf_counter() - t0) * 1000.0
                if resp.status_code >= 400:
                    self._check_done.emit(False, f"HTTP {resp.status_code} ({ms:.0f} ms)")
                    return
                ids = [str(m.get("id", "")) for m in (resp.json().get("data") or []) if isinstance(m, dict)]
                if model_id and ids:
                    if model_id in ids:
                        self._check_done.emit(True, f"连通正常 ({ms:.0f} ms) · 模型 `{model_id}` 可用（共 {len(ids)} 个模型）")
                    else:
                        self._check_done.emit(True, f"端点连通 ({ms:.0f} ms，{len(ids)} 个模型)，但列表中未精确匹配 `{model_id}`")
                else:
                    self._check_done.emit(True, f"连通正常 ({ms:.0f} ms) · 检测到 {len(ids)} 个模型")
            except Exception as exc:
                self._check_done.emit(False, f"连接失败: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_check_done(self, ok: bool, msg: str) -> None:
        self._check_btn.setEnabled(True)
        self._check_label.setText(msg)
        self._check_label.setStyleSheet(f"color: {'#22c55e' if ok else '#f87171'}; font-size: 12px;")

    def _use_astra(self) -> None:
        self._paint_provider.setText("openai:codex/gpt-6.3-astra")

    def _on_preset_changed(self, idx: int) -> None:
        val = self._preset.itemData(idx)
        if val:
            self._provider_edit.setText(str(val))

    def apply_to(self, settings: AppSettings) -> AppSettings:
        settings.provider = self._provider_edit.text().strip() or "fake:demo"
        settings.decider = self._decider_edit.text().strip() or "local"
        settings.stt = self._stt_edit.text().strip() or "whisper:small"
        settings.microphone = self._mic_choice.currentData()
        settings.filter_system_audio = self._filter_system_audio.isChecked()
        settings.voice_captions = self._captions.isChecked()
        settings.fast_dictation = self._fast_dictation.isChecked()
        settings.voice_screens = self._voice_screens.isChecked()
        settings.voice_prelook = settings.voice_screens and self._voice_prelook.isChecked()
        settings.compact_bar = self._compact_bar.isChecked()
        settings.base_url = self._base_url_edit.text().strip()
        settings.paint_mode = self._paint_mode.currentData()
        settings.paint_provider = self._paint_provider.text().strip()
        settings.paint_design = self._paint_design.isChecked()
        settings.paint_review = self._paint_review.isChecked()
        settings.paint_rounds = self._paint_rounds.value()
        settings.paint_timeout_s = self._paint_timeout.value()
        settings.paint_watch_canvas = self._paint_watch.isChecked()
        settings.paint_canvas_review = self._paint_canvas_review.isChecked()
        settings.image_model = self._image_model.text().strip()
        settings.image_base_url = self._image_base_url.text().strip().rstrip("/")
        settings.image_fallback_enabled = self._image_fallback.isChecked()
        settings.image_fallback_model = self._image_fallback_model.text().strip()
        settings.image_fallback_base_url = self._image_fallback_base_url.text().strip().rstrip("/")
        settings.allow_drive = self._allow_drive.isChecked()
        settings.confirmations = self._confirmations.isChecked()
        settings.tts_enabled = self._tts.isChecked()
        settings.auto_start_brain = self._auto_brain.isChecked()
        if not settings.allow_drive and settings.mode == "drive":
            settings.mode = "dry-run"
        save_secrets({k: ed.text() for k, ed in self._key_edits.items()})
        return settings


def _status_text(label: str) -> str:
    return {"Listening": "就绪", "Thinking": "思考中", "Working": "执行中",
            "Connected": "已连接", "Reconnecting...": "重新连接中…",
            "Waiting for you": "等待确认", "Paused": "已暂停", "Error": "错误"}.get(label, label)


class VoiceCaption(QWidget):
    """Transient, click-through subtitles. Never take focus from the destination app."""

    def __init__(self, bar):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput |
                         Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._bar = bar
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.setFixedWidth(560)
        frame = QWidget()
        frame.setObjectName("caption")
        frame.setStyleSheet("""
            #caption { background: #101d31; border-radius: 15px; border: 1px solid #31516b; }
            QLabel { color: #f8fafc; background: transparent; font: 17px 'Microsoft YaHei UI'; }
            QProgressBar { background: #30425a; border: none; border-radius: 3px; }
            QProgressBar::chunk { background: #34d399; border-radius: 3px; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(frame)
        body = QVBoxLayout(frame)
        body.setContentsMargins(18, 12, 18, 14)
        header = QHBoxLayout()
        self.state = QLabel()
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.meter.setFixedSize(96, 6)
        self.duration = QLabel()
        self.duration.setStyleSheet("color: #96b1c9; font-size: 12px;")
        header.addWidget(self.state)
        header.addStretch(1)
        header.addWidget(self.meter)
        header.addWidget(self.duration)
        body.addLayout(header)
        self.words = QLabel()
        self.words.setTextFormat(Qt.TextFormat.PlainText)
        self.words.setWordWrap(True)
        body.addWidget(self.words)
        self.request = QLabel()
        self.request.setTextFormat(Qt.TextFormat.PlainText)
        self.request.setStyleSheet("color: #a5bbd2; font-size: 13px;")
        self.request.hide()
        body.addWidget(self.request)
        self._recognizing = False
        self._partial = ""
        self._test = False
        self._active = False
        self._peak = 0

    def display(self, event):
        stage = event.stage
        if stage in ("ambient", "meter", "clear", "recognizing", "error"):
            self._bar.set_input_level(event.level)
        if stage == "ambient":
            self._bar.show_listening(event.hint == "silent")
            return
        if stage == "clear":
            self._active = self._recognizing = False
            self._timer.stop()
            self.hide()
            return
        if stage in ("meter", "partial") and not self._active:
            return
        if stage == "meter":
            self.meter.setValue(event.level)
            self._peak = max(self._peak, event.level)
            self.duration.setText(f"  {event.seconds:.1f} 秒")
            if not self._partial and not self._test:
                if self._peak >= 32:
                    self.words.setText("已收到声音，正在识别…")
                elif event.seconds >= 0.8:
                    self.words.setText("输入音量低，请靠近麦克风说话")
            return
        self.request.hide()
        self._recognizing = stage == "recognizing"
        self._timer.stop()
        self._active = stage in ("start", "partial")
        if stage == "start":
            self._partial = ""
            self._test = event.text == "test"
            self._peak = 0
            self.meter.setValue(0)
            self.duration.setText("  0.0 秒")
        if stage == "partial":
            self._partial = event.text
        self.meter.setVisible(self._active)
        self.duration.setVisible(self._active)
        title = {"start": "正在听", "partial": "实时字幕 · 识别中", "recognizing": "正在识别整句",
                 "followup": "等你补充 · 10 秒内接着说 · 未执行",
                 "final": "识别结果", "test": "试音结果 · 未执行", "ready": "麦克风", "error": "语音提示"}[stage]
        if stage == "final" and event.hint:
            title += " · " + event.hint
        if stage == "partial" and event.hint and not self._test:
            title = "预判 · " + event.hint + " · 未执行"
        if self._test and stage in ("start", "partial", "recognizing"):
            title = "试音 · 仅预览  /  " + title
        color = "#fbbf24" if stage == "error" else "#34d399" if stage in ("final", "test") else "#7dd3fc"
        self.state.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: 600;")
        self.state.setText(title)
        text = event.text
        if stage == "start":
            if self._test:
                text = "请说话，再点一次「结束试音」即可查看结果"
            else:
                text = "已收到声音，正在识别…" if event.hint == "speech" else "请说话…"
        if stage == "recognizing":
            text = self._partial or "已收到录音，请稍候…"
        self.words.setText(text if len(text) <= 144 else "…" + text[-143:])
        if stage not in ("start", "partial"):
            self._timer.start({"recognizing": 35000, "followup": 10500, "ready": 2200}.get(stage, 7000))
        self._position()

    def show_task(self, tag: str, message: str, request: str, elapsed: float):
        """Keep current work visible, yielding immediately to a new utterance."""
        if self._active or self._recognizing or not self._bar._captions_enabled:
            return
        titles = {"paint_waiting": "等你处理旧画", "planning": "正在规划", "progress": "正在执行", "waiting": "等待确认",
                  "submitted": "操作已执行", "delivered": "转交结果", "answered": "仅回复",
                  "preview": "演练或引导", "partial": "未全部完成", "error": "执行遇到问题",
                  "stopped": "已停止", "done": "已完成"}
        pending = tag in ("planning", "progress", "waiting")
        color = ("#fbbf24" if tag in ("error", "partial", "stopped", "waiting", "paint_waiting") else
                 "#7dd3fc" if pending or tag in ("preview", "answered") else "#34d399")
        self._timer.stop()
        self.meter.hide()
        self.duration.setVisible(not pending)
        self.duration.setText(f"用时 {elapsed:.1f} 秒")
        self.state.setStyleSheet(f"color: {color}; font-size: 13px; font-weight: 600;")
        self.state.setText(titles[tag])
        self.words.setText(message if len(message) <= 128 else message[:125] + "…")
        brief = " ".join(request.split())
        self.request.setVisible(bool(brief and brief != message))
        self.request.setText(self.request.fontMetrics().elidedText(
            "指令  " + brief, Qt.TextElideMode.ElideRight, self.width() - 42))
        if not pending:
            self._timer.start(10000 if tag in ("error", "partial", "answered", "paint_waiting") else 6500)
        self._position()

    def _position(self):
        bar = self._bar
        screen = bar.screen() if bar.isVisible() else QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.setFixedWidth(min(560, geo.width() - 24))
        self.adjustSize()
        anchor = bar.frameGeometry() if bar.isVisible() else geo
        x = anchor.center().x() - self.width() // 2
        y = anchor.top() - self.height() - 12 if bar.isVisible() else geo.bottom() - self.height() - 40
        if y < geo.top():
            y = anchor.bottom() + 12
        self.move(max(geo.left(), min(x, geo.right() - self.width())), min(y, geo.bottom() - self.height()))
        if not self.isVisible():
            self.show()
            exclude_from_capture(self)


class FloatingDiveBar(QWidget):
    """OpenSky/Skydive-inspired sleek always-on-top floating command bar (capture-excluded)."""

    send_requested = Signal(str)
    ptt_toggled = Signal()
    hands_free_toggled = Signal()
    stop_requested = Signal()
    console_requested = Signal()
    settings_requested = Signal()

    def __init__(self, settings: AppSettings) -> None:
        super().__init__(None)
        self.setWindowTitle("Freefall Dive Bar")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(580)
        self._drag_offset: QPoint | None = None
        self._recording = False
        self._hands_free = False
        self._captions_enabled = settings.voice_captions
        self._busy_since: float | None = None
        self._provider = settings.provider
        self._mode = settings.mode

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        card = QWidget()
        card.setObjectName("diveBarCard")
        card.setStyleSheet(
            """
            #diveBarCard {
                background-color: rgba(15, 23, 42, 244);
                border: 1.5px solid #38bdf8;
                border-radius: 18px;
            }
            QLineEdit#barInput {
                background: transparent;
                border: none;
                color: #f8fafc;
                font-family: 'Segoe UI', 'Microsoft YaHei UI';
                font-size: 14px;
                padding: 4px 6px;
            }
            QPushButton#barIconBtn {
                background: rgba(30, 41, 59, 200);
                border: 1px solid #334155;
                border-radius: 11px;
                color: #cbd5e1;
                font-size: 12px;
                font-weight: 600;
                padding: 5px 9px;
            }
            QPushButton#barIconBtn:hover { background: #334155; color: #ffffff; }
            QPushButton#barMicBtn {
                background: #0284c7;
                border: none;
                border-radius: 14px;
                color: #ffffff;
                font-size: 12px;
                font-weight: 700;
                padding: 6px 12px;
            }
            QPushButton#barMicBtn:hover { background: #0369a1; }
            QPushButton#barStopBtn {
                background: #dc2626;
                border: none;
                border-radius: 12px;
                color: #ffffff;
                font-size: 12px;
                font-weight: 700;
                padding: 5px 10px;
            }
            """
        )

        outer = QVBoxLayout(card)
        outer.setContentsMargins(14, 9, 12, 7)
        outer.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(7)

        self._dot = QLabel("●")
        self._dot.setStyleSheet("color: #38bdf8; font-size: 14px; background: transparent;")
        self._input = QLineEdit()
        self._input.setObjectName("barInput")
        self._input.setPlaceholderText("让 ChatGPT 写周报 · 按住 F8 说话")
        self._input.returnPressed.connect(self._submit)

        self._stop_btn = QPushButton("急停")
        self._stop_btn.setObjectName("barStopBtn")
        self._stop_btn.setVisible(False)
        self._stop_btn.clicked.connect(self.stop_requested.emit)

        self._hf_btn = QPushButton("实时")
        self._hf_btn.setObjectName("barIconBtn")
        self._hf_btn.setToolTip("免按键语音，执行中可说“停止”或连按两次 Esc")
        self._hf_btn.clicked.connect(self.hands_free_toggled.emit)

        self._console_btn = QPushButton("面板")
        self._console_btn.setObjectName("barIconBtn")
        self._console_btn.setToolTip("展开完整控制台、日志与任务历史")
        self._console_btn.clicked.connect(self.console_requested.emit)

        self._settings_btn = QPushButton("设置")
        self._settings_btn.setObjectName("barIconBtn")
        self._settings_btn.clicked.connect(self.settings_requested.emit)

        self._mic_btn = QPushButton("说话")
        self._mic_btn.setObjectName("barMicBtn")
        self._mic_btn.setToolTip("点击开始/结束语音，或随时按住 F8")
        self._mic_btn.clicked.connect(self.ptt_toggled.emit)

        self._fold = QPushButton()
        self._fold.setObjectName("barIconBtn")
        self._fold.setToolTip("切换精简浮条，启动偏好可在常规设置里修改")
        self._fold.clicked.connect(lambda: self.set_compact(not self._compact))
        top.addWidget(self._dot)
        top.addWidget(self._input, 1)
        top.addWidget(self._stop_btn)
        top.addWidget(self._hf_btn)
        top.addWidget(self._console_btn)
        top.addWidget(self._settings_btn)
        top.addWidget(self._fold)
        top.addWidget(self._mic_btn)
        outer.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(4, 0, 4, 0)
        self._feedback = QTimer(self)
        self._feedback.setSingleShot(True)
        self._feedback.timeout.connect(self._restore_meta)
        self._meta_left = QLabel(f"{self._provider} · {self._mode}")
        self._meta_left.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._meta_left.setTextFormat(Qt.TextFormat.PlainText)
        self._meta_left.setStyleSheet("color: #b6c6d9; font-size: 11px; background: transparent;")
        self._idle_label = "就绪 · 按住 F8 说话"
        self._meta_right = QLabel(self._idle_label)
        self._meta_right.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        bottom.addWidget(self._meta_left, 1)
        self._input_level = QProgressBar()
        self._input_level.setTextVisible(False)
        self._input_level.setFixedSize(60, 6)
        self._input_level.setStyleSheet("QProgressBar {background:#334155; border:none; border-radius:3px;}"
                                       "QProgressBar::chunk {background:#34d399; border-radius:3px;}")
        self._input_level.setToolTip("麦克风输入音量。检测到说话后，上方会出现字幕。")
        self._input_level.hide()
        bottom.addWidget(self._input_level)
        bottom.addWidget(self._meta_right)
        outer.addLayout(bottom)

        root.addWidget(card)
        self._has_feedback = False
        self._compact = False
        self.set_compact(settings.compact_bar)

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(250)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

    def set_compact(self, compact: bool) -> None:
        self._compact = compact
        self._fold.setText("展开" if compact else "精简")
        self._input.setPlaceholderText("输入指令 · F8 说话" if compact else "让 ChatGPT 写周报 · 按住 F8 说话")
        for widget in (self._console_btn, self._settings_btn):
            widget.setVisible(not compact)
        self.setFixedWidth(356 if compact else 580)
        self._sync_details()
        self.adjustSize()
        screen = self.screen() or QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            y = geo.top() + 14 if compact else geo.bottom() - self.height() - 18
            self.move(geo.left() + (geo.width() - self.width()) // 2, y)

    def _sync_details(self):
        # Keep the microphone and emergency stop available even when folded.
        active = self._hands_free or self._recording or self._busy_since is not None
        self._meta_left.setVisible(not self._compact or self._has_feedback)
        self._meta_right.setVisible(not self._compact or (active and not self._has_feedback))
        self._hf_btn.setVisible(not self._compact or self._hands_free)
        if self._has_feedback:
            width = self.width() - (46 if self._compact else 220)
            if not self._input_level.isHidden():
                width -= 68
            self._meta_left.setText(self._meta_left.fontMetrics().elidedText(
                self._meta_left.toolTip(), Qt.TextElideMode.ElideRight, width))
        self.layout().itemAt(0).widget().layout().activate()
        self.layout().invalidate()
        self.adjustSize()

    def showEvent(self, event) -> None:
        super().showEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def _submit(self) -> None:
        text = self._input.text().strip()
        if text:
            self._input.clear()
            self.send_requested.emit(text)

    def set_connected(self, ready: bool) -> None:
        for widget in (self._input, self._mic_btn, self._hf_btn):
            widget.setEnabled(ready)

    def _restore_meta(self) -> None:
        self._meta_left.setText(f"{self._provider} · {self._mode}")
        self._meta_left.setToolTip("")
        self._has_feedback = False
        self._sync_details()

    def show_feedback(self, message: str, *, persistent=False) -> None:
        self._has_feedback = True
        self._meta_left.setToolTip(message)
        self._sync_details()
        if persistent:
            self._feedback.stop()
        else:
            self._feedback.start(7000)

    def set_meta(self, provider: str, mode: str) -> None:
        self._provider = provider
        self._mode = mode
        if not self._has_feedback:
            self._restore_meta()

    def set_status(self, label: str, color: str) -> None:
        self._dot.setStyleSheet(f"color: {color}; font-size: 14px; background: transparent;")
        busy = label in ("Thinking", "Working", "Waiting for you")
        self._stop_btn.setVisible(busy)
        if busy and self._busy_since is None:
            self._busy_since = time.monotonic()
            self._elapsed_timer.start()
        elif not busy:
            self._busy_since = None
            self._elapsed_timer.stop()
        self._idle_label = f"{_status_text(label)} · 按住 F8 说话"
        self._meta_right.setText(self._idle_label)
        if label == "Listening":
            self.show_listening()
        self._sync_details()

    def _tick_elapsed(self) -> None:
        if self._busy_since is not None:
            dt = time.monotonic() - self._busy_since
            self._meta_right.setText(f"执行中 {dt:.1f}s · Esc×2 急停")

    def set_recording(self, active: bool, *, trial=False) -> None:
        self._recording = active
        if active:
            self._mic_btn.setText("结束试音" if trial else "发送")
            self._mic_btn.setStyleSheet(
                "background: #dc2626; border: none; border-radius: 14px; color: #ffffff; font-size: 12px; font-weight: 700; padding: 6px 12px;"
            )
            self._meta_right.setText("试音中 · 仅预览" if trial else "正在录音，松开 F8 或点发送")
        else:
            self._mic_btn.setText("说话")
            self._mic_btn.setStyleSheet("")
        self._sync_details()

    def show_listening(self, silent: bool = False) -> None:
        if self._hands_free and not self._recording and self._busy_since is None:
            self._meta_right.setText("无输入信号 · 请检查麦克风" if silent else "实时监听中 · 请说话")

    def set_input_level(self, value: int) -> None:
        if self._hands_free:
            self._input_level.setValue(value)

    def set_hands_free_ui(self, active: bool) -> None:
        self._hands_free = active
        self._input_level.setValue(0)
        self._input_level.setVisible(active and self._captions_enabled)
        if active:
            self.show_listening()
            self._hf_btn.setText("实时:开")
            self._hf_btn.setStyleSheet(
                "background: #059669; border: none; border-radius: 11px; color: #ffffff; font-size: 12px; font-weight: 700; padding: 5px 9px;"
            )
        else:
            if not self._recording and self._busy_since is None:
                self._meta_right.setText(self._idle_label)
            self._hf_btn.setText("实时")
            self._hf_btn.setStyleSheet("")
        self._sync_details()


class PaintingPreview(QLabel):
    """Display the last local plan without changing the active app or sending input."""

    source_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._source = QPixmap()
        self.version = b""
        self.setToolTip("最近一次绘画预览，实际效果以画图画布为准")

    def refresh(self):
        from .secrets import app_data_dir
        image = QImage()
        try:
            image.loadFromData(self.version or (app_data_dir() / "last_painting_plan.png").read_bytes(), "PNG")
        except OSError:
            pass
        self._source = QPixmap.fromImage(image)
        source = "" if image.isNull() else (image.text("FreefallSource") or "旧预览未记录设计来源")
        self.source_changed.emit(source)
        if image.isNull():
            self.setText("暂无绘画预览。试试在演练模式输入「画一个洋气的自行车」。")
        else:
            self._fit()

    def _fit(self):
        if not self._source.isNull() and not self.size().isEmpty():
            self.setPixmap(self._source.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class MainPopover(QWidget):
    send_requested = Signal(str)
    mode_changed = Signal(str)
    stop_requested = Signal()
    settings_requested = Signal()
    trial_requested = Signal()
    quit_requested = Signal()
    ptt_pressed = Signal()
    ptt_released = Signal()
    hands_free_toggled = Signal(bool)
    compact_requested = Signal()
    clear_history_requested = Signal()

    def __init__(self, settings: AppSettings) -> None:
        super().__init__()
        self.setWindowTitle("Freefall for Windows")
        self.setMinimumSize(490, 520)
        self.setStyleSheet(DARK_QSS)
        self._mode_buttons: dict[str, QPushButton] = {}
        self._mode = settings.mode

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("Freefall Windows")
        title.setStyleSheet("font-size: 17px; font-weight: 700; color: #f8fafc;")
        self._status_pill = QLabel("正在连接…")
        self._status_pill.setStyleSheet(
            "background: #1e293b; border: 1px solid #334155; border-radius: 10px; "
            "padding: 3px 10px; font-size: 12px; color: #38bdf8;"
        )
        compact_btn = QPushButton("精简浮条")
        compact_btn.clicked.connect(self.compact_requested.emit)
        settings_btn = QPushButton("设置")
        settings_btn.clicked.connect(self.settings_requested.emit)
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self._status_pill)
        hdr.addWidget(compact_btn)
        hdr.addWidget(settings_btn)
        quit_btn = QPushButton("退出")
        quit_btn.setToolTip("完全退出 Freefall 和本机托管的 Brain")
        quit_btn.clicked.connect(self.quit_requested.emit)
        hdr.addWidget(quit_btn)
        root.addLayout(hdr)

        self._provider_label = QLabel(f"模型  {settings.provider}    ·    安全检查  {settings.decider}")
        self._provider_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        root.addWidget(self._provider_label)

        # Mode switch bar
        mode_row = QHBoxLayout()
        for m_key, m_text in (("dry-run", "Dry-run (演练)"), ("drive", "Drive (实操)"), ("guide", "Guide (引导)")):
            btn = QPushButton(m_text)
            btn.setObjectName("modeBtn")
            btn.setProperty("active", settings.mode == m_key)
            btn.clicked.connect(lambda _=False, k=m_key: self.mode_changed.emit(k))
            self._mode_buttons[m_key] = btn
            mode_row.addWidget(btn)
        root.addLayout(mode_row)

        # Ask input row
        ask_row = QHBoxLayout()
        self._ask_input = QLineEdit()
        self._ask_input.setPlaceholderText("例如，让 DeepSeek 帮我规划测试，或打开画图")
        self._ask_input.returnPressed.connect(self._submit)
        send_btn = self._send_btn = QPushButton("执行")
        send_btn.setObjectName("primaryBtn")
        send_btn.clicked.connect(self._submit)
        self._ask_input.textChanged.connect(self._update_submit)
        ask_row.addWidget(self._ask_input, 1)
        ask_row.addWidget(send_btn)
        root.addLayout(ask_row)

        targets = QHBoxLayout()
        targets.addWidget(QLabel("交给桌面应用"))
        self._destinations = []
        for name in APPS.values():
            button = QPushButton(name)
            button.setToolTip(f"选择 {name}，保留正文，按回车后才执行")
            button.clicked.connect(lambda _=False, target=name: self._address(target))
            targets.addWidget(button)
            self._destinations.append(button)
        root.addLayout(targets)

        # Voice + Hands-free + Stop row
        ctrl_row = QHBoxLayout()
        self._recording = False
        self._hands_free = False
        self._ptt_btn = QPushButton("点击说话 (F8)")
        self._ptt_btn.clicked.connect(self._toggle_ptt)
        self._hf_btn = QPushButton("实时语音: 关")
        self._hf_btn.clicked.connect(self._toggle_hands_free)
        stop_btn = QPushButton("急停 (Esc×2)")
        stop_btn.setObjectName("dangerBtn")
        stop_btn.clicked.connect(self.stop_requested.emit)
        self._trial_btn = QPushButton("试音")
        self._trial_btn.setToolTip("仅在本机识别，不执行指令。再点一次结束。")
        self._trial_btn.clicked.connect(self.trial_requested.emit)
        ctrl_row.addWidget(self._ptt_btn, 1)
        ctrl_row.addWidget(self._trial_btn)
        ctrl_row.addWidget(self._hf_btn)
        ctrl_row.addWidget(stop_btn)
        root.addLayout(ctrl_row)

        # Console Log + Persistent Run History Tabs (OpenSky Tasks sidebar pattern)
        tabs = QTabWidget()

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.document().setMaximumBlockCount(6000)
        self._log.setPlaceholderText("指令日志、安全判定与语音播报将显示在这里...")
        tabs.addTab(self._log, "实时日志")

        hist_page = QWidget()
        hist_layout = QVBoxLayout(hist_page)
        hist_layout.setContentsMargins(6, 6, 6, 6)
        hist_layout.setSpacing(6)
        hist_bar = QHBoxLayout()
        hist_hint = QLabel("双击重跑普通任务，桌面任务先填回输入框")
        hist_hint.setStyleSheet("color: #94a3b8; font-size: 12px;")
        clear_btn = QPushButton("清空历史")
        clear_btn.clicked.connect(self.clear_history_requested.emit)
        hist_bar.addWidget(hist_hint)
        hist_bar.addStretch(1)
        hist_bar.addWidget(clear_btn)
        self._history_list = QListWidget()
        self._history_list.itemDoubleClicked.connect(self._on_history_replay)
        hist_layout.addLayout(hist_bar)
        hist_layout.addWidget(self._history_list, 1)
        tabs.addTab(hist_page, "任务历史")
        painting = QWidget()
        preview_layout = QVBoxLayout(painting)
        self._paint_images: list[bytes] = []
        self._versions = QComboBox()
        self._versions.setToolTip("切换查看本次绘画各阶段，不会改变画图中的内容")
        self._versions.hide()
        self._paint_preview = PaintingPreview()
        self._versions.currentIndexChanged.connect(self._select_paint_version)
        tools = QHBoxLayout()
        tools.addWidget(self._versions, 1)
        self._zoom = QPushButton("放大预览")
        self._zoom.setCheckable(True)
        self._zoom.toggled.connect(self._zoom_preview)
        tools.addWidget(self._zoom)
        preview_layout.addLayout(tools)
        self._paint_source = QLabel()
        self._paint_source.setTextFormat(Qt.TextFormat.PlainText)
        self._paint_source.setWordWrap(True)
        self._paint_source.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._paint_preview.source_changed.connect(self._paint_source.setText)
        preview_layout.addWidget(self._paint_source)
        preview_layout.addWidget(self._paint_preview, 1)
        tabs.addTab(painting, "绘画预览")

        root.addWidget(tabs, 1)

        hint = QLabel("提示：本窗口已自动防截屏穿透；按住 F8 说话，连按两次 Esc 立即急停。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #64748b; font-size: 11px;")
        root.addWidget(hint)

    def showEvent(self, event) -> None:
        super().showEvent(event)

    def set_connected(self, ready: bool) -> None:
        for widget in (self._ask_input, self._send_btn, self._ptt_btn, self._trial_btn, self._hf_btn, self._history_list, *self._destinations):
            widget.setEnabled(ready)

    def restore_desktop(self, text: str) -> None:
        if not self._ask_input.text() and parse_desktop_task(text):
            self._ask_input.setText(text)

    def _update_submit(self) -> None:
        task = parse_desktop_task(self._ask_input.text())
        label = "执行"
        if task:
            if self._mode != "drive":
                label = "预览"
            elif not task.prompt:
                label = "打开"
            else:
                label = "提交" if task.submit else "填入"
        self._send_btn.setText(label)

    def _address(self, name: str) -> None:
        text = self._ask_input.text().strip()
        previous = parse_desktop_task(text)
        prompt = previous.prompt if previous else text
        verb = "填入" if previous and previous.prompt and not previous.submit else "交给"
        self._ask_input.setText(f"{verb} {name}：{prompt}")
        self._ask_input.setFocus()

    def refresh_history(self, records: list[RunRecord]) -> None:
        self._history_list.clear()
        for r in records:
            icon = {"paint_waiting": "待续画", "done": "✓", "stopped": "■", "preview": "预览", "delivered": "转交", "answered": "仅回复",
                    "submitted": "回执", "partial": "部分"}.get(r.status, "✕")
            dur = f" ({r.duration_s:.1f}s)" if r.duration_s > 0 else ""
            item = QListWidgetItem(f"{icon} [{r.ts[11:19]}] {r.task}{dur}")
            item.setData(Qt.ItemDataRole.UserRole, r.task)
            if r.detail:
                item.setToolTip(r.detail)
            self._history_list.addItem(item)

    def _on_history_replay(self, item: QListWidgetItem) -> None:
        task = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if task:
            if parse_desktop_task(task):
                self._ask_input.setText(task)
                self._ask_input.setFocus()
                return
            self.append_log("you", f"[重跑历史] {task}")
            self.send_requested.emit(task)

    def _toggle_hands_free(self) -> None:
        self._hands_free = not self._hands_free
        self.set_hands_free_ui(self._hands_free)
        self.hands_free_toggled.emit(self._hands_free)

    def set_hands_free_ui(self, active: bool) -> None:
        self._hands_free = active
        if active:
            self._hf_btn.setText("实时语音: 开 (说停止)")
            self._hf_btn.setStyleSheet("background-color: #059669; border: none; color: #ffffff; font-weight: 700;")
        else:
            self._hf_btn.setText("实时语音: 关")
            self._hf_btn.setStyleSheet("")

    def _toggle_ptt(self) -> None:
        if not self._recording:
            self.ptt_pressed.emit()
        else:
            self.set_recording(False)
            self.ptt_released.emit()

    def set_recording(self, active: bool, *, trial=False) -> None:
        self._recording = active
        self._trial_btn.setText("结束试音" if active and trial else "试音")
        self._trial_btn.setEnabled((not active or trial) and self._ask_input.isEnabled())
        if active:
            self._ptt_btn.setText("试音中 · 仅预览" if trial else "正在录音，再点发送")
            self._ptt_btn.setStyleSheet("background-color: #dc2626; border: none; color: #ffffff; font-weight: 700;")
        else:
            self._ptt_btn.setText("点击开始说话 (或全局按住 F8)")
            self._ptt_btn.setStyleSheet("")

    def _submit(self) -> None:
        text = self._ask_input.text().strip()
        if text:
            self._ask_input.clear()
            self.append_log("you", text)
            self.send_requested.emit(text)

    def set_status(self, text: str, color: str = "#38bdf8") -> None:
        self._status_pill.setText(_status_text(text))
        self._status_pill.setStyleSheet(
            f"background: #1e293b; border: 1px solid {color}; border-radius: 10px; "
            f"padding: 3px 10px; font-size: 12px; color: {color};"
        )

    def set_provider_info(self, provider: str, decider: str) -> None:
        self._provider_label.setText(f"模型  {provider}    ·    安全检查  {decider}")

    def set_active_mode(self, mode: str) -> None:
        self._mode = mode
        self._update_submit()
        for k, btn in self._mode_buttons.items():
            btn.setProperty("active", k == mode)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _zoom_preview(self, enabled: bool) -> None:
        if enabled:
            self._previous_geometry = self.saveGeometry()
            self.showMaximized()
        else:
            self.restoreGeometry(self._previous_geometry)
        self._zoom.setText("还原窗口" if enabled else "放大预览")

    def add_paint_preview(self, stage: str, data: bytes, first: bool) -> None:
        # Only the newest painting's intermediate versions stay in memory.
        if first:
            self._versions.clear()
            self._paint_images.clear()
        self._paint_images.append(data)
        self._versions.addItem(stage)
        self._versions.setItemData(self._versions.count() - 1, stage, Qt.ItemDataRole.ToolTipRole)
        self._versions.setCurrentIndex(self._versions.count() - 1)
        self._versions.show()

    def _select_paint_version(self, index: int) -> None:
        if index >= 0:
            self._paint_preview.version = self._paint_images[index]
            self._paint_preview.refresh()

    def append_log(self, tag: str, message: str) -> None:
        if not self._versions.count() and self._paint_preview.isVisible() and "last_painting_plan.png" in message:
            self._paint_preview.refresh()
        ts = datetime.now().strftime("%H:%M:%S")
        colors = {
            "you": "#38bdf8",
            "act": "#22c55e",
            "dry-run": "#f59e0b",
            "guide": "#06b6d4",
            "say": "#c084fc",
            "safety": "#fb923c",
            "confirm": "#facc15",
            "voice": "#60a5fa",
            "plan": "#93c5fd",
            "done": "#10b981", "answered": "#fbbf24", "submitted": "#34d399", "partial": "#fb923c",
            "paint_waiting": "#fbbf24", "error": "#f87171",
            "system": "#94a3b8", "delivered": "#34d399", "handoff": "#38bdf8", "preview": "#fbbf24",
        }
        col = colors.get(tag, "#e2e8f0")
        safe = (
            message.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        self._log.append(f'<span style="color:#64748b">[{ts}]</span> '
                         f'<b style="color:{col}">[{tag}]</b> {safe}')

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()


class FreefallTray:
    def __init__(
        self,
        popover: MainPopover,
        dive_bar: FloatingDiveBar,
        on_open_settings,
        on_stop,
        on_quit,
    ) -> None:
        self.tray = QSystemTrayIcon(make_tray_icon("#38bdf8"))
        self.tray.setToolTip("Freefall for Windows (F8 说话 · Esc×2 急停)")
        menu = self._menu = QMenu()

        act_bar = QAction("显示/隐藏 悬浮指令条", menu)
        act_bar.triggered.connect(self._toggle_bar)
        act_show = QAction("打开完整控制台与历史", menu)
        act_show.triggered.connect(self._toggle_console)
        act_settings = QAction("设置...", menu)
        act_settings.triggered.connect(on_open_settings)
        act_stop = QAction("急停 (Esc×2)", menu)
        act_stop.triggered.connect(on_stop)
        act_quit = QAction("退出 Freefall", menu)
        act_quit.triggered.connect(on_quit)

        menu.addAction(act_bar)
        menu.addAction(act_show)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_stop)
        menu.addAction(act_quit)

        self._popover = popover
        self._bar = dive_bar
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

    def _toggle_bar(self) -> None:
        if self._bar.isVisible():
            self._bar.hide()
        else:
            self._bar.show()
            self._bar.raise_()

    def _toggle_console(self) -> None:
        if self._popover.isVisible():
            self._popover.hide()
        else:
            self._popover.show()
            self._popover.raise_()
            self._popover.activateWindow()

    def _on_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._toggle_bar()

    def set_color(self, color: str) -> None:
        self.tray.setIcon(make_tray_icon(color))
