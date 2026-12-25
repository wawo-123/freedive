"""Windows System Tray, Floating Dive Bar, Console + History Window, and Settings Dialog (PySide6)."""
from __future__ import annotations

from datetime import datetime
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import threading
import time
import uuid

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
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
from .i18n import effort_label, norm_lang, status_label, tr
from .secrets import KEY_ENV_NAMES, AppSettings, load_secrets, save_secrets
from .tts import DEFAULT_EDGE_VOICE, EDGE_TTS_VOICES, OPENAI_TTS_VOICES, WindowsSpeaker, list_sapi_voices
from .vocab import TARGET_PRESETS, VocabEntry, load_vocab, save_vocab, upsert_entry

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
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: #334155;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover { background: #475569; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 0 2px;
}
QScrollBar::handle:horizontal {
    background: #334155;
    border-radius: 4px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover { background: #475569; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
    width: 0px;
}
"""

STT_PRESETS = [
    ("豆包语音 Seed-ASR 2.0（体验首选推荐 · 中文最准 · 单 API Key）", "doubao:volc.seedasr.sauc.duration"),
    ("本地 Whisper small（离线默认 · 建议有独显）", "whisper:small"),
    ("本地 Qwen3-ASR 0.6B（开源高精度 · 中文/方言强 · 约2GB显存）", "qwen3-asr:0.6b"),
    ("本地 Qwen3-ASR 1.7B（开源旗舰精度 · 约5GB显存）", "qwen3-asr:1.7b"),
    ("本地 Whisper large-v3-turbo（高精度 · 需显存）", "whisper:large-v3-turbo"),
    ("本地 Whisper medium（均衡）", "whisper:medium"),
    ("豆包录音极速版（需开通 auc_turbo）", "doubao:volc.bigasr.auc_turbo"),
    ("Groq Whisper Turbo（极速云端 · 需 Key）", "groq:whisper-large-v3-turbo"),
    ("OpenAI gpt-4o-mini-transcribe（云端 · 需 Key）", "openai:gpt-4o-mini-transcribe"),
    ("兼容接口 SenseVoiceSmall（如 SiliconFlow）", "openai-compatible:FunAudioLLM/SenseVoiceSmall"),
    ("Google Gemini 音频识别（云端 · 需 Key）", "gemini:gemini-2.5-flash"),
    ("Windows 离线语音 (zh-CN)", "windows:zh-CN"),
]

PROVIDER_PRESETS = [
    ("Demo (离线脚本，无需 Key)", "fake:demo"),
    ("DeepSeek Flash（多模态视觉 · 推荐）", "deepseek:deepseek-flash"),
    ("DeepSeek Chat（通用对话）", "deepseek:deepseek-chat"),
    ("DeepSeek Reasoner（深度思考）", "deepseek:deepseek-reasoner"),
    ("ChatGPT（本机 Codex 登录）", "chatgpt:"),
    ("OpenRouter", "openrouter:anthropic/claude-3.5-haiku"),
    ("OpenAI Official", "openai:gpt-4o-mini"),
    ("Anthropic", "anthropic:claude-3-5-sonnet-latest"),
    ("Google Gemini", "gemini:gemini-2.5-flash"),
    ("Ollama (本地模型)", "ollama:qwen2.5vl:7b"),
    ("LM Studio (本地模型)", "lmstudio:local-model"),
    ("OpenAI 兼容接口", "openai-compatible:default"),
]


APP_USER_MODEL_ID = "wawo123.Freedive.Windows"
APP_DISPLAY_NAME = "Freedive for Windows"
PROMO_TOOLS_URL = "https://veryusefultools.com"
PROMO_RELAY_URL = "https://queqiaozhongzhuan.top"
_WIN_HICONS: tuple[int, int] | None = None


def _open_external_url(url: str) -> None:
    try:
        QDesktopServices.openUrl(QUrl(url))
    except Exception:
        pass


def app_icon_path() -> Path:
    assets = Path(__file__).with_name("assets")
    cand = assets / "freedive.ico"
    return cand if cand.is_file() else (assets / "freedive.ico")


def app_icon() -> QIcon:
    return QIcon(str(app_icon_path()))


def _load_win_hicons() -> tuple[int, int]:
    global _WIN_HICONS
    if _WIN_HICONS is not None:
        return _WIN_HICONS
    ico = str(app_icon_path().resolve())
    user32 = ctypes.windll.user32
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    cx_big = user32.GetSystemMetrics(11) or 32
    cy_big = user32.GetSystemMetrics(12) or 32
    cx_sm = user32.GetSystemMetrics(49) or 16
    cy_sm = user32.GetSystemMetrics(50) or 16
    # IMAGE_ICON = 1, LR_LOADFROMFILE = 0x0010
    h_big = int(user32.LoadImageW(None, ico, 1, cx_big, cy_big, 0x0010) or 0)
    h_sm = int(user32.LoadImageW(None, ico, 1, cx_sm, cy_sm, 0x0010) or 0)
    _WIN_HICONS = (h_big, h_sm)
    return _WIN_HICONS


def _set_win_taskbar_identity(hwnd: int) -> None:
    """Bind per-window AppUserModelID + icon so Store/venv pythonw shows Freedive's icon."""
    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class _PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", _GUID), ("pid", wintypes.DWORD)]

    class _PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wintypes.USHORT), ("wReserved1", wintypes.WORD), ("wReserved2", wintypes.WORD), ("wReserved3", wintypes.WORD),
            ("pwszVal", ctypes.c_wchar_p), ("pad", ctypes.c_void_p),
        ]

    iid = _GUID.from_buffer_copy(uuid.UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le)
    fmtid = _GUID.from_buffer_copy(uuid.UUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3").bytes_le)
    shell32 = ctypes.windll.shell32
    store = ctypes.c_void_p()
    hr = shell32.SHGetPropertyStoreForWindow(wintypes.HWND(hwnd), ctypes.byref(iid), ctypes.byref(store))
    if hr != 0 or not store.value:
        return
    vtbl = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(vtbl[6])
    commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[7])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    ico = f"{app_icon_path().resolve()},0"
    try:
        for pid, text in ((5, APP_USER_MODEL_ID), (3, ico), (4, APP_DISPLAY_NAME)):
            pk = _PROPERTYKEY(fmtid, pid)
            pv = _PROPVARIANT()
            pv.vt = 31  # VT_LPWSTR
            pv.pwszVal = text
            set_value(store, ctypes.byref(pk), ctypes.byref(pv))
        commit(store)
    finally:
        release(store)


def apply_window_icon(widget: QWidget) -> None:
    """Apply Freedive's icon at both Qt and native Win32/taskbar layers."""
    widget.setWindowIcon(app_icon())
    if sys.platform != "win32":
        return
    app = QApplication.instance()
    if app is None or app.platformName().lower() != "windows":
        return
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return
        h_big, h_sm = _load_win_hicons()
        user32 = ctypes.windll.user32
        if h_big:
            user32.SendMessageW(wintypes.HWND(hwnd), 0x0080, 1, h_big)  # WM_SETICON, ICON_BIG
        if h_sm:
            user32.SendMessageW(wintypes.HWND(hwnd), 0x0080, 0, h_sm)  # WM_SETICON, ICON_SMALL
        _set_win_taskbar_identity(hwnd)
    except Exception:
        pass


class _NoWheelFilter(QObject):
    """Prevent mouse-wheel scrolling inside QScrollArea from accidentally mutating ComboBox/SpinBox."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and isinstance(obj, (QComboBox, QSpinBox)) and not obj.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(obj, event)


def _scroll_wrap(widget: QWidget) -> QScrollArea:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setWidget(widget)
    return scroll


def _screen_available(widget: QWidget | None = None):
    screen = (widget.screen() if widget is not None else None) or QApplication.primaryScreen()
    return screen.availableGeometry() if screen is not None else None


def make_tray_icon(color: str = "#38bdf8") -> QIcon:
    # Draw the connection indicator at each tray size, keeping the wing visible.
    source = app_icon()
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64):
        pix = source.pixmap(size, size)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setWindow(0, 0, 64, 64)
        painter.setBrush(QColor(color))
        painter.setPen(QColor("#091329"))
        painter.drawEllipse(43, 43, 17, 17)
        painter.end()
        icon.addPixmap(pix)
    return icon


class SettingsDialog(QDialog):
    _check_done = Signal(bool, str)
    _vocab_heard = Signal(str, str)

    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lang = norm_lang(getattr(settings, "language", "zh"))
        self.setWindowTitle(tr(self._lang, "settings_title"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMaximizeButtonHint)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(480, 400)
        self.setStyleSheet(DARK_QSS)
        self._wheel_guard = _NoWheelFilter(self)
        self._icon_applied = False
        apply_window_icon(self)
        self._settings = settings
        self._vocab_entries: list[VocabEntry] = load_vocab()
        self._vocab_stream = None
        self._vocab_chunks: list[bytes] = []
        self._vocab_recording = False
        self._vocab_timer = QTimer(self)
        self._vocab_timer.setSingleShot(True)
        self._vocab_timer.timeout.connect(self._stop_vocab_record)
        secrets = load_secrets()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        general, painting = QWidget(), QWidget()
        tabs.addTab(_scroll_wrap(general), tr(self._lang, "tab_general"))
        tabs.addTab(_scroll_wrap(painting), tr(self._lang, "tab_painting"))
        speech = QWidget()
        tabs.addTab(_scroll_wrap(speech), tr(self._lang, "tab_voice"))
        vocab_page = QWidget()
        self._build_vocab_tab(vocab_page)
        tabs.addTab(_scroll_wrap(vocab_page), tr(self._lang, "tab_vocab"))
        self._compact_bar = QCheckBox(tr(self._lang, "compact_bar_chk"))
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
        self._stt_preset = QComboBox()
        for stt_lbl, stt_val in STT_PRESETS:
            self._stt_preset.addItem(stt_lbl, stt_val)
        self._stt_preset.addItem("自定义（以常规页 STT 输入框为准）", "")
        stt_idx = self._stt_preset.findData(settings.stt)
        self._stt_preset.setCurrentIndex(stt_idx if stt_idx >= 0 else self._stt_preset.count() - 1)
        self._stt_preset.currentIndexChanged.connect(
            lambda i: self._stt_edit.setText(str(self._stt_preset.itemData(i))) if self._stt_preset.itemData(i) else None
        )
        voice.addRow("语音识别预设", self._stt_preset)
        self._stt_base_url_edit = QLineEdit(getattr(settings, "stt_base_url", ""))
        self._stt_base_url_edit.setPlaceholderText("可选：云端/自建 STT 接口地址（如 SiliconFlow / Groq / 自建 Whisper）")
        voice.addRow("STT 接口地址", self._stt_base_url_edit)
        stt_note = QLabel(
            "强烈优先推荐：豆包语音 Seed-ASR 2.0（火山引擎控制台开通「豆包流式语音识别模型 2.0」获取 API Key，填到下方 DOUBAO_ASR_TOKEN，App ID 留空即可，中文最准、约 300–500ms）。"
            "纯离线且有独显可选 Qwen3-ASR 0.6B/1.7B 或 Whisper；无独显请优先用云端 STT。"
        )
        stt_note.setWordWrap(True)
        stt_note.setStyleSheet("color: #94a3b8; font-size: 11px;")
        voice.addRow(stt_note)

        # Voice output (TTS) engine, voice selector, speech rate & live preview
        self._tts_provider = QComboBox()
        self._tts_provider.addItem(tr(self._lang, "tts_engine_edge"), "edge")
        self._tts_provider.addItem(tr(self._lang, "tts_engine_sapi5"), "sapi5")
        self._tts_provider.addItem(tr(self._lang, "tts_engine_openai"), "openai")
        cur_tp = str(getattr(settings, "tts_provider", "edge") or "edge").strip().lower()
        tp_idx = self._tts_provider.findData(cur_tp)
        self._tts_provider.setCurrentIndex(tp_idx if tp_idx >= 0 else 0)

        self._sapi_voices = list_sapi_voices()
        self._tts_voice = QComboBox()
        self._tts_voice.setEditable(True)
        if self._tts_voice.lineEdit() is not None:
            self._tts_voice.lineEdit().setPlaceholderText(tr(self._lang, "tts_voice_ph"))
        self._populate_tts_voices(cur_tp, str(getattr(settings, "tts_voice", "") or ""))
        self._tts_provider.currentIndexChanged.connect(self._on_tts_provider_changed)

        self._tts_rate = QSpinBox()
        self._tts_rate.setRange(-5, 5)
        self._tts_rate.setValue(int(getattr(settings, "tts_rate", 0) or 0))
        self._tts_test_btn = QPushButton(tr(self._lang, "tts_test_btn"))
        self._tts_test_btn.setAutoDefault(False)
        self._tts_test_btn.clicked.connect(self._preview_tts)
        tts_rate_row = QHBoxLayout()
        tts_rate_row.addWidget(self._tts_rate)
        tts_rate_row.addWidget(self._tts_test_btn)
        tts_rate_row.addStretch(1)

        self._tts_model = QLineEdit(str(getattr(settings, "tts_model", "tts-1") or "tts-1"))
        self._tts_model.setPlaceholderText("tts-1 / tts-1-hd / gpt-4o-mini-tts")
        self._tts_base_url = QLineEdit(str(getattr(settings, "tts_base_url", "") or ""))
        self._tts_base_url.setPlaceholderText(tr(self._lang, "tts_url_ph"))
        self._sync_tts_cloud_fields()

        tts_hint = QLabel(tr(self._lang, "tts_voice_hint"))
        tts_hint.setWordWrap(True)
        tts_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        voice.addRow(tr(self._lang, "tts_engine_label"), self._tts_provider)
        voice.addRow(tr(self._lang, "tts_voice_label"), self._tts_voice)
        voice.addRow(tr(self._lang, "tts_rate_label"), tts_rate_row)
        voice.addRow(tr(self._lang, "tts_model_label"), self._tts_model)
        voice.addRow(tr(self._lang, "tts_url_label"), self._tts_base_url)
        voice.addRow(tts_hint)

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
        self._paint_provider.setPlaceholderText(tr(self._lang, "paint_model_ph"))
        art.addRow(tr(self._lang, "paint_model_label"), self._paint_provider)
        vision_hint = QLabel(tr(self._lang, "paint_model_hint"))
        vision_hint.setWordWrap(True)
        vision_hint.setStyleSheet("color: #94a3b8; font-size: 12px;")
        art.addRow(vision_hint)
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
        self._paint_ref_edit = QLineEdit(getattr(settings, "paint_reference_image", ""))
        self._paint_ref_edit.setPlaceholderText("留空按正常模式；选定本地图片后直接作为参考底图拆笔绘制")
        ref_row = QHBoxLayout()
        ref_row.addWidget(self._paint_ref_edit, 1)
        pick_ref_btn = QPushButton("选择底图")
        pick_ref_btn.setAutoDefault(False)
        pick_ref_btn.clicked.connect(self._pick_paint_ref)
        clear_ref_btn = QPushButton("清除")
        clear_ref_btn.setAutoDefault(False)
        clear_ref_btn.clicked.connect(self._paint_ref_edit.clear)
        ref_row.addWidget(pick_ref_btn)
        ref_row.addWidget(clear_ref_btn)
        art.addRow("参考底图（可选）", ref_row)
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
        self._stt_edit.setPlaceholderText("whisper:small / qwen3-asr:0.6b / qwen3-asr:1.7b / doubao:volc.seedasr.sauc.duration")
        self._base_url_edit = QLineEdit(settings.base_url)
        self._base_url_edit.setPlaceholderText("可选，例如 http://127.0.0.1:3425/v1")

        # OpenSky-inspired Check Model connectivity & latency probe row
        url_row = QHBoxLayout()
        url_row.addWidget(self._base_url_edit, 1)
        self._queqiao_btn = QPushButton("一键填鹊桥中转")
        self._queqiao_btn.setAutoDefault(False)
        self._queqiao_btn.setToolTip("自动填入鹊桥中转站地址 https://queqiaozhongzhuan.top/v1")
        self._queqiao_btn.setStyleSheet("background: #172554; border: 1px solid #38bdf8; color: #bae6fd; padding: 4px 8px; border-radius: 5px;")
        self._queqiao_btn.clicked.connect(self._apply_queqiao_preset)
        url_row.addWidget(self._queqiao_btn)
        self._check_btn = QPushButton("检测连通")
        self._check_btn.clicked.connect(self._run_model_check)
        url_row.addWidget(self._check_btn)

        self._check_label = QLabel("")
        self._check_label.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self._check_label.setWordWrap(True)
        self._check_done.connect(self._on_check_done)

        self._lang_choice = QComboBox()
        self._lang_choice.addItem(tr(self._lang, "lang_zh"), "zh")
        self._lang_choice.addItem(tr(self._lang, "lang_en"), "en")
        self._lang_choice.setCurrentIndex(max(0, self._lang_choice.findData(self._lang)))

        self._browser_choice = QComboBox()
        self._browser_choice.addItem(tr(self._lang, "browser_auto"), "auto")
        self._browser_choice.addItem(tr(self._lang, "browser_edge"), "edge")
        self._browser_choice.addItem(tr(self._lang, "browser_chrome"), "chrome")
        self._browser_choice.addItem(tr(self._lang, "browser_firefox"), "firefox")
        cur_browser = str(getattr(settings, "default_browser", "auto") or "auto").strip()
        self._browser_custom = QLineEdit("" if cur_browser.lower() in ("auto", "edge", "chrome", "firefox") else cur_browser)
        self._browser_custom.setPlaceholderText(tr(self._lang, "browser_custom_ph"))
        self._browser_choice.setCurrentIndex(max(0, self._browser_choice.findData(cur_browser.lower() if cur_browser.lower() in ("auto", "edge", "chrome", "firefox") else "auto")))
        browser_row = QHBoxLayout()
        browser_row.addWidget(self._browser_choice, 1)
        browser_row.addWidget(self._browser_custom, 1)
        browser_hint = QLabel(tr(self._lang, "browser_hint"))
        browser_hint.setWordWrap(True)
        browser_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")

        form.addRow(tr(self._lang, "lang_label"), self._lang_choice)
        form.addRow(tr(self._lang, "browser_label"), browser_row)
        form.addRow("", browser_hint)

        self._search_provider = QComboBox()
        self._search_provider.setMinimumContentsLength(18)
        self._search_provider.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for key in ("auto", "everything", "explorer", "local"):
            self._search_provider.addItem(tr(self._lang, f"search_tool_{key}"), key)
        cur_sp = str(getattr(settings, "file_search_provider", "auto") or "auto").strip().lower()
        sp_idx = self._search_provider.findData(cur_sp)
        self._search_provider.setCurrentIndex(sp_idx if sp_idx >= 0 else 0)
        self._everything_path = QLineEdit(str(getattr(settings, "everything_path", "") or ""))
        self._everything_path.setPlaceholderText(tr(self._lang, "search_ev_ph"))
        ev_browse = QPushButton(tr(self._lang, "search_browse"))
        ev_browse.setAutoDefault(False)
        ev_browse.clicked.connect(self._pick_everything_exe)
        ev_row = QHBoxLayout()
        ev_row.addWidget(self._everything_path, 1)
        ev_row.addWidget(ev_browse)
        self._search_roots = QLineEdit(str(getattr(settings, "file_search_roots", "") or ""))
        self._search_roots.setPlaceholderText(tr(self._lang, "search_roots_ph"))
        search_hint = QLabel(tr(self._lang, "search_hint"))
        search_hint.setWordWrap(True)
        search_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        form.addRow(tr(self._lang, "search_tool_label"), self._search_provider)
        form.addRow("Everything", ev_row)
        form.addRow(tr(self._lang, "search_roots_label"), self._search_roots)
        form.addRow("", search_hint)

        form.addRow("模型预设", self._preset)
        self._reasoning_choice = QComboBox()
        for eff_key in ("none", "minimal", "low", "medium", "high", "auto"):
            self._reasoning_choice.addItem(tr(self._lang, f"reasoning_{eff_key}"), eff_key)
        cur_eff = str(getattr(settings, "reasoning_effort", "none") or "none").strip().lower()
        eff_idx = self._reasoning_choice.findData(cur_eff)
        self._reasoning_choice.setCurrentIndex(eff_idx if eff_idx >= 0 else 0)
        reasoning_hint = QLabel(tr(self._lang, "reasoning_hint"))
        reasoning_hint.setWordWrap(True)
        reasoning_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        form.addRow("Planner 模型", self._provider_edit)
        form.addRow(tr(self._lang, "reasoning_label"), self._reasoning_choice)
        form.addRow("", reasoning_hint)
        form.addRow("Decider 模型", self._decider_edit)
        form.addRow("语音识别 (STT)", self._stt_edit)
        form.addRow("自定义 Base URL", url_row)
        form.addRow("", self._check_label)

        promo_settings_box = QVBoxLayout()
        promo_settings_box.setSpacing(6)
        promo_settings_lbl = QLabel(tr(self._lang, "promo_settings_hint"))
        promo_settings_lbl.setWordWrap(True)
        promo_settings_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
        promo_settings_row = QHBoxLayout()
        promo_settings_row.setSpacing(8)
        btn_s_relay = QPushButton(tr(self._lang, "promo_relay"))
        btn_s_relay.setAutoDefault(False)
        btn_s_relay.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_s_relay.setStyleSheet("background: #172554; border: 1px solid #38bdf8; color: #bae6fd; font-size: 11px; padding: 5px 10px; border-radius: 6px;")
        btn_s_relay.clicked.connect(lambda: _open_external_url(PROMO_RELAY_URL))
        btn_s_tools = QPushButton(tr(self._lang, "promo_tools"))
        btn_s_tools.setAutoDefault(False)
        btn_s_tools.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        btn_s_tools.setStyleSheet("background: #0f2937; border: 1px solid #34d399; color: #a7f3d0; font-size: 11px; padding: 5px 10px; border-radius: 6px;")
        btn_s_tools.clicked.connect(lambda: _open_external_url(PROMO_TOOLS_URL))
        promo_settings_row.addWidget(btn_s_relay, 1)
        promo_settings_row.addWidget(btn_s_tools, 1)
        promo_settings_box.addWidget(promo_settings_lbl)
        promo_settings_box.addLayout(promo_settings_row)
        form.addRow("", promo_settings_box)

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
            elif env_name == "DOUBAO_ASR_APP_ID":
                ed.setPlaceholderText("可选：旧版双密钥模式填 App ID，单 Key 模式留空")
                voice.addRow("DOUBAO_ASR_APP_ID", ed)
            elif env_name == "DOUBAO_ASR_TOKEN":
                ed.setPlaceholderText("豆包 API Key（单 Key 模式只需填此项，App ID 留空）")
                voice.addRow("DOUBAO_ASR_TOKEN", ed)
            elif env_name == "DEEPSEEK_API_KEY":
                ed.setPlaceholderText("DeepSeek 官方 Key（用于 deepseek:deepseek-flash 等，DPAPI 加密保存）")
                form.addRow(env_name, ed)
            elif env_name == "GROQ_API_KEY":
                ed.setPlaceholderText("使用 Groq Whisper Turbo 时填写（Windows DPAPI 加密保存）")
                voice.addRow(env_name, ed)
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

        self._allow_drive = QCheckBox(tr(self._lang, "allow_drive_chk"))
        self._allow_drive.setChecked(settings.allow_drive)
        self._confirmations = QCheckBox(tr(self._lang, "confirm_chk"))
        self._confirmations.setChecked(settings.confirmations)
        self._tts = QCheckBox(tr(self._lang, "tts_chk"))
        self._tts.setChecked(settings.tts_enabled)
        self._auto_brain = QCheckBox(tr(self._lang, "auto_brain_chk"))
        self._auto_brain.setChecked(settings.auto_start_brain)

        general_layout.addLayout(form)
        general_layout.addSpacing(6)
        general_layout.addWidget(self._allow_drive)
        general_layout.addWidget(self._confirmations)
        general_layout.addWidget(self._compact_bar)
        general_layout.addWidget(self._tts)
        general_layout.addWidget(self._auto_brain)
        general_layout.addStretch(1)

        # Prevent wheel scrolling inside tabs from accidentally altering dropdowns/spinboxes,
        # and prevent wide ComboBox items from causing horizontal overflow in Settings.
        for ctrl in (*self.findChildren(QComboBox), *self.findChildren(QSpinBox)):
            ctrl.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            ctrl.installEventFilter(self._wheel_guard)
            if isinstance(ctrl, QComboBox):
                ctrl.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                if ctrl.minimumContentsLength() < 12:
                    ctrl.setMinimumContentsLength(16)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        if btn_save := buttons.button(QDialogButtonBox.StandardButton.Save):
            btn_save.setText(tr(self._lang, "btn_save"))
            btn_save.setObjectName("primaryBtn")
        if btn_cancel := buttons.button(QDialogButtonBox.StandardButton.Cancel):
            btn_cancel.setText(tr(self._lang, "btn_cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        geo = _screen_available(parent)
        if geo is not None:
            w = min(640, max(480, geo.width() - 48))
            h = min(640, max(420, int(geo.height() * 0.80)))
            self.resize(w, h)
            self.move(geo.left() + (geo.width() - w) // 2, geo.top() + (geo.height() - h) // 2)
        else:
            self.resize(600, 600)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._icon_applied:
            self._icon_applied = True
            apply_window_icon(self)

    def _apply_queqiao_preset(self) -> None:
        self._base_url_edit.setText(f"{PROMO_RELAY_URL}/v1")
        self._check_label.setText(
            f"已填入鹊桥中转站地址 {PROMO_RELAY_URL}/v1 — 请按站内实际支持的模型列表填写上方 Planner 模型与 API Key（并非所有厂商模型均有上架）"
        )
        self._check_label.setStyleSheet("color: #38bdf8; font-size: 12px;")
        if ed := self._key_edits.get("OPENAI_API_KEY"):
            ed.setFocus()

    def _run_model_check(self) -> None:
        provider_spec = self._provider_edit.text().strip()
        base_url = self._base_url_edit.text().strip().rstrip("/")
        key_snapshot = {k: ed.text().strip() for k, ed in self._key_edits.items()}
        self._check_btn.setEnabled(False)
        self._check_label.setText("正在探测模型端点连通性与响应延迟...")
        self._check_label.setStyleSheet("color: #38bdf8; font-size: 12px;")

        def worker() -> None:
            import httpx
            from ..config import DEFAULT_BASE_URLS, DEFAULT_KEY_ENVS

            vendor, _, model_id = provider_spec.partition(":")
            vendor = vendor.strip().lower()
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
            url = (base_url or DEFAULT_BASE_URLS.get(vendor, "")).rstrip("/")
            if not url:
                self._check_done.emit(False, f"未填写 Base URL，无法探测 {provider_spec}")
                return
            api_key = ""
            for env_k in DEFAULT_KEY_ENVS.get(vendor, ["OPENAI_API_KEY"]):
                api_key = key_snapshot.get(env_k) or os.environ.get(env_k, "")
                if api_key:
                    break
            if not api_key and vendor == "openai-compatible":
                api_key = key_snapshot.get("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
            headers = {}
            probe_url = f"{url}/models"
            if vendor == "gemini":
                if api_key:
                    headers["x-goog-api-key"] = api_key
            elif vendor == "anthropic":
                if api_key:
                    headers["x-api-key"] = api_key
                    headers["anthropic-version"] = "2023-06-01"
            elif api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            t0 = time.perf_counter()
            try:
                resp = httpx.get(probe_url, headers=headers, timeout=8.0)
                ms = (time.perf_counter() - t0) * 1000.0
                if resp.status_code >= 400:
                    self._check_done.emit(False, f"HTTP {resp.status_code} ({ms:.0f} ms)")
                    return
                body = resp.json()
                raw_items = body.get("data") or body.get("models") or []
                ids = [str(m.get("id") or m.get("name") or "") for m in raw_items if isinstance(m, dict)]
                if model_id and ids:
                    if model_id in ids or f"models/{model_id}" in ids:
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

    def _build_vocab_tab(self, page: QWidget) -> None:
        vlay = QVBoxLayout(page)
        vlay.setSpacing(10)
        intro = QLabel(tr(self._lang, "vocab_intro"))
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        vlay.addWidget(intro)

        row1 = QHBoxLayout()
        self._vocab_spoken = QLineEdit()
        self._vocab_spoken.setPlaceholderText(tr(self._lang, "vocab_spoken_ph"))
        self._vocab_rec_btn = QPushButton(tr(self._lang, "vocab_record"))
        self._vocab_rec_btn.setAutoDefault(False)
        self._vocab_rec_btn.clicked.connect(self._toggle_vocab_record)
        row1.addWidget(QLabel(tr(self._lang, "vocab_spoken_lbl")))
        row1.addWidget(self._vocab_spoken, 1)
        row1.addWidget(self._vocab_rec_btn)
        vlay.addLayout(row1)

        self._vocab_rec_status = QLabel(tr(self._lang, "vocab_rec_status_idle"))
        self._vocab_rec_status.setWordWrap(True)
        self._vocab_rec_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        vlay.addWidget(self._vocab_rec_status)

        row2 = QHBoxLayout()
        self._vocab_target = QComboBox()
        self._vocab_target.setEditable(True)
        self._vocab_target.lineEdit().setPlaceholderText(tr(self._lang, "vocab_target_ph"))
        for label, value in TARGET_PRESETS:
            self._vocab_target.addItem(f"{label} ({value})" if label != value else label, value)
        self._vocab_target.setCurrentText("")
        self._vocab_add_btn = QPushButton(tr(self._lang, "vocab_add"))
        self._vocab_add_btn.setObjectName("primaryBtn")
        self._vocab_add_btn.setAutoDefault(False)
        self._vocab_add_btn.clicked.connect(self._add_vocab_entry)
        row2.addWidget(QLabel(tr(self._lang, "vocab_target_lbl")))
        row2.addWidget(self._vocab_target, 1)
        row2.addWidget(self._vocab_add_btn)
        vlay.addLayout(row2)

        self._vocab_list = QListWidget()
        self._vocab_list.setMinimumHeight(140)
        self._vocab_list.itemClicked.connect(self._pick_vocab_entry)
        vlay.addWidget(self._vocab_list, 1)

        foot = QHBoxLayout()
        builtin = QLabel(tr(self._lang, "vocab_builtin_hint"))
        builtin.setWordWrap(True)
        builtin.setStyleSheet("color: #94a3b8; font-size: 11px;")
        self._vocab_del_btn = QPushButton(tr(self._lang, "vocab_delete"))
        self._vocab_del_btn.setAutoDefault(False)
        self._vocab_del_btn.clicked.connect(self._delete_vocab_entry)
        foot.addWidget(builtin, 1)
        foot.addWidget(self._vocab_del_btn)
        vlay.addLayout(foot)

        self._vocab_heard.connect(self._on_vocab_heard)
        self._refresh_vocab_list()

    def _refresh_vocab_list(self) -> None:
        self._vocab_list.clear()
        if not self._vocab_entries:
            empty = QListWidgetItem(tr(self._lang, "vocab_empty"))
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self._vocab_list.addItem(empty)
            return
        for entry in self._vocab_entries:
            item = QListWidgetItem(f"{entry.spoken}  →  {entry.target}")
            item.setData(Qt.ItemDataRole.UserRole, (entry.spoken, entry.target))
            self._vocab_list.addItem(item)

    def _pick_vocab_entry(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self._vocab_spoken.setText(data[0])
            self._vocab_target.setCurrentText(data[1])

    def _add_vocab_entry(self) -> None:
        spoken = self._vocab_spoken.text().strip()
        cur_text = self._vocab_target.currentText().strip()
        idx = self._vocab_target.currentIndex()
        target = self._vocab_target.itemData(idx) if idx >= 0 and self._vocab_target.itemText(idx) == cur_text else cur_text
        target = str(target or "").strip()
        if not spoken or not target:
            return
        self._vocab_entries = upsert_entry(self._vocab_entries, spoken, target)
        save_vocab(self._vocab_entries)
        self._vocab_spoken.clear()
        self._vocab_target.setCurrentText("")
        self._refresh_vocab_list()

    def _delete_vocab_entry(self) -> None:
        item = self._vocab_list.currentItem()
        if not item:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        spoken = data[0]
        self._vocab_entries = [e for e in self._vocab_entries if e.spoken != spoken]
        save_vocab(self._vocab_entries)
        self._refresh_vocab_list()

    def _toggle_vocab_record(self) -> None:
        if self._vocab_recording:
            self._stop_vocab_record()
            return
        try:
            import sounddevice as sd
            from .voice_input import RATE, open_stream
            self._vocab_chunks = []
            self._vocab_recording = True

            def cb(indata, frames, time_info, status):
                if self._vocab_recording and len(indata):
                    self._vocab_chunks.append(bytes(indata))

            mic = self._mic_choice.currentData() if hasattr(self, "_mic_choice") else self._settings.microphone
            self._vocab_stream = open_stream(sd, mic, cb, filter_system_audio=False)
            self._vocab_stream.start()
            self._vocab_rec_btn.setText(tr(self._lang, "vocab_recording"))
            self._vocab_rec_btn.setStyleSheet("background: #dc2626; border: none; color: #fff;")
            self._vocab_rec_status.setText(tr(self._lang, "vocab_rec_status_on"))
            self._vocab_timer.start(6000)
        except Exception as exc:
            self._vocab_recording = False
            self._vocab_rec_status.setText(f"无法打开麦克风: {exc}")

    def _stop_vocab_record(self) -> None:
        if not self._vocab_recording:
            return
        self._vocab_timer.stop()
        self._vocab_recording = False
        stream, self._vocab_stream = self._vocab_stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        pcm = b"".join(self._vocab_chunks)
        self._vocab_chunks = []
        self._vocab_rec_btn.setText(tr(self._lang, "vocab_record"))
        self._vocab_rec_btn.setStyleSheet("")
        self._vocab_rec_btn.setEnabled(False)
        self._vocab_rec_status.setText(tr(self._lang, "vocab_rec_status_busy"))
        stt_spec = self._stt_edit.text().strip() or self._settings.stt
        stt_base = self._stt_base_url_edit.text().strip().rstrip("/")
        key_snapshot = {k: ed.text().strip() for k, ed in self._key_edits.items()}

        def recognize():
            import asyncio
            try:
                from ..audio.stt import make_stt
                from ..config import Config
                from .voice_input import RATE

                cfg = Config(stt=stt_spec)
                if stt_base:
                    vendor = stt_spec.partition(":")[0].strip().lower()
                    if vendor:
                        cfg.base_urls[vendor] = stt_base
                prev_env = {}
                injected = {k: v for k, v in key_snapshot.items() if v}
                if stt_base:
                    injected["FREEFALL_STT_BASE_URL"] = stt_base
                if injected.get("OPENAI_API_KEY") and not injected.get("OPENAI_COMPATIBLE_API_KEY"):
                    injected["OPENAI_COMPATIBLE_API_KEY"] = injected["OPENAI_API_KEY"]
                try:
                    for k, v in injected.items():
                        prev_env[k] = os.environ.get(k)
                        os.environ[k] = v
                    eng = make_stt(stt_spec, cfg)
                finally:
                    for k, old in prev_env.items():
                        if old is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = old
                text = asyncio.run(eng.transcribe(pcm, RATE)).strip().rstrip("。！.!")
                self._vocab_heard.emit(text, "")
            except Exception as exc:
                self._vocab_heard.emit("", str(exc))

        threading.Thread(target=recognize, daemon=True).start()

    def _on_vocab_heard(self, text: str, err: str) -> None:
        self._vocab_rec_btn.setEnabled(True)
        if err:
            self._vocab_rec_status.setText(f"识别失败: {err}")
        elif not text:
            self._vocab_rec_status.setText(tr(self._lang, "vocab_rec_status_empty"))
        else:
            self._vocab_spoken.setText(text)
            self._vocab_rec_status.setText(tr(self._lang, "vocab_rec_status_ok", text=text))

    def done(self, result: int) -> None:
        prev = getattr(self, "_preview_speaker", None)
        if prev is not None:
            prev.close()
            self._preview_speaker = None
        self._vocab_timer.stop()
        if self._vocab_recording:
            self._vocab_recording = False
            if self._vocab_stream is not None:
                try:
                    self._vocab_stream.stop()
                    self._vocab_stream.close()
                except Exception:
                    pass
                self._vocab_stream = None
        super().done(result)

    def _populate_tts_voices(self, provider: str, selected: str = "") -> None:
        self._tts_voice.blockSignals(True)
        self._tts_voice.clear()
        if provider == "edge":
            for vid, label in EDGE_TTS_VOICES:
                self._tts_voice.addItem(label, vid)
            idx = self._tts_voice.findData(selected or DEFAULT_EDGE_VOICE)
            if idx >= 0:
                self._tts_voice.setCurrentIndex(idx)
            elif selected and "microsoft " not in selected.casefold():
                self._tts_voice.setCurrentText(selected)
            else:
                self._tts_voice.setCurrentIndex(0)
        elif provider == "openai":
            for v in OPENAI_TTS_VOICES:
                self._tts_voice.addItem(v, v)
            self._tts_voice.setCurrentText(selected or "alloy")
        else:
            self._tts_voice.addItem(tr(self._lang, "tts_voice_default"), "")
            for desc in self._sapi_voices:
                self._tts_voice.addItem(desc, desc)
            idx = self._tts_voice.findData(selected)
            if idx >= 0:
                self._tts_voice.setCurrentIndex(idx)
            elif selected:
                self._tts_voice.setCurrentText(selected)
            else:
                self._tts_voice.setCurrentIndex(0)
        self._tts_voice.blockSignals(False)

    def _sync_tts_cloud_fields(self) -> None:
        is_cloud = str(self._tts_provider.currentData() or "edge") == "openai"
        self._tts_model.setEnabled(is_cloud)
        self._tts_base_url.setEnabled(is_cloud)

    def _on_tts_provider_changed(self) -> None:
        provider = str(self._tts_provider.currentData() or "edge")
        self._populate_tts_voices(provider, "")
        self._sync_tts_cloud_fields()

    def _selected_tts_voice(self) -> str:
        text = self._tts_voice.currentText().strip()
        idx = self._tts_voice.currentIndex()
        if idx >= 0 and self._tts_voice.itemText(idx) == text:
            return str(self._tts_voice.itemData(idx) or "")
        return text

    def _preview_tts(self) -> None:
        provider = str(self._tts_provider.currentData() or "edge")
        voice = self._selected_tts_voice()
        rate = self._tts_rate.value()
        model = self._tts_model.text().strip() or "tts-1"
        base_url = self._tts_base_url.text().strip() or self._base_url_edit.text().strip()
        api_key = self._key_edits.get("OPENAI_API_KEY").text().strip() if "OPENAI_API_KEY" in self._key_edits else ""
        sample = "Freedive voice preview is ready." if self._lang == "en" else "你好，这是 Freedive 语音播报试听。"
        prev = getattr(self, "_preview_speaker", None)
        if prev is not None:
            prev.close()
        self._preview_speaker = WindowsSpeaker(
            enabled=True, provider=provider, voice=voice, rate=rate,
            model=model, base_url=base_url, api_key=api_key,
        )
        self._preview_speaker.speak(sample)

    def _pick_everything_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Everything.exe", "", "Executable (*.exe)"
        )
        if path:
            self._everything_path.setText(path)

    def _pick_paint_ref(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择绘画参考底图", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self._paint_ref_edit.setText(path)

    def _on_preset_changed(self, idx: int) -> None:
        val = self._preset.itemData(idx)
        if val:
            self._provider_edit.setText(str(val))

    def apply_to(self, settings: AppSettings) -> AppSettings:
        settings.provider = self._provider_edit.text().strip() or "fake:demo"
        settings.decider = self._decider_edit.text().strip() or "local"
        settings.stt = self._stt_edit.text().strip() or "whisper:small"
        settings.stt_base_url = self._stt_base_url_edit.text().strip().rstrip("/")
        settings.paint_reference_image = self._paint_ref_edit.text().strip()
        settings.microphone = self._mic_choice.currentData()
        settings.filter_system_audio = self._filter_system_audio.isChecked()
        settings.voice_captions = self._captions.isChecked()
        settings.fast_dictation = self._fast_dictation.isChecked()
        settings.voice_screens = self._voice_screens.isChecked()
        settings.voice_prelook = settings.voice_screens and self._voice_prelook.isChecked()
        settings.compact_bar = self._compact_bar.isChecked()
        settings.language = str(self._lang_choice.currentData() or "zh")
        custom_br = self._browser_custom.text().strip()
        settings.default_browser = custom_br or str(self._browser_choice.currentData() or "auto")
        settings.file_search_provider = str(self._search_provider.currentData() or "auto")
        settings.everything_path = self._everything_path.text().strip()
        settings.file_search_roots = self._search_roots.text().strip()
        settings.reasoning_effort = str(self._reasoning_choice.currentData() or "none")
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
        settings.tts_provider = str(self._tts_provider.currentData() or "sapi5")
        settings.tts_voice = self._selected_tts_voice()
        settings.tts_rate = self._tts_rate.value()
        settings.tts_model = self._tts_model.text().strip() or "tts-1"
        settings.tts_base_url = self._tts_base_url.text().strip().rstrip("/")
        settings.auto_start_brain = self._auto_brain.isChecked()
        if not settings.allow_drive and settings.mode == "drive":
            settings.mode = "dry-run"
        save_secrets({k: ed.text() for k, ed in self._key_edits.items()})
        return settings


def _status_text(label: str, lang: str = "zh") -> str:
    return status_label(lang, label)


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
        self.setFixedWidth(380)
        frame = QWidget()
        frame.setObjectName("caption")
        frame.setStyleSheet("""
            #caption { background: rgba(16, 29, 49, 218); border-radius: 12px; border: 1px solid rgba(56, 189, 248, 95); }
            QLabel { color: #f8fafc; background: transparent; font: 14px 'Microsoft YaHei UI'; }
            QProgressBar { background: #30425a; border: none; border-radius: 3px; }
            QProgressBar::chunk { background: #34d399; border-radius: 3px; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(frame)
        body = QVBoxLayout(frame)
        body.setContentsMargins(12, 8, 12, 9)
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
            self._timer.start(7000 if tag in ("error", "partial", "answered", "paint_waiting") else 4000)
        self._position()

    def _position(self):
        bar = self._bar
        screen = bar.screen() if bar.isVisible() else QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self.setFixedWidth(min(380, geo.width() - 24))
        self.adjustSize()
        anchor = bar.frameGeometry() if bar.isVisible() else geo
        x = anchor.center().x() - self.width() // 2
        y = anchor.top() - self.height() - 10 if bar.isVisible() else geo.bottom() - self.height() - 32
        if y < geo.top():
            y = anchor.bottom() + 10
        self.move(
            max(geo.left() + 8, min(x, geo.right() - self.width() - 8)),
            max(geo.top() + 8, min(y, geo.bottom() - self.height() - 8)),
        )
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
        self.setWindowTitle("Freedive Dive Bar")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(480)
        self._drag_offset: QPoint | None = None
        self._user_moved = False
        self._icon_applied = False
        apply_window_icon(self)
        self._recording = False
        self._hands_free = False
        self._captions_enabled = settings.voice_captions
        self._busy_since: float | None = None
        self._provider = settings.provider
        self._mode = settings.mode
        self._effort = str(getattr(settings, "reasoning_effort", "none") or "none")
        self._lang = norm_lang(getattr(settings, "language", "zh"))
        self._last_status_key = "Listening"

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        card = QWidget()
        self._card = card
        card.setObjectName("diveBarCard")
        card.setStyleSheet(
            """
            #diveBarCard {
                background-color: rgba(15, 23, 42, 196);
                border: 1px solid rgba(56, 189, 248, 120);
                border-radius: 14px;
            }
            #diveBarCard:hover {
                background-color: rgba(15, 23, 42, 235);
                border: 1px solid rgba(56, 189, 248, 200);
            }
            QLineEdit#barInput {
                background: transparent;
                border: none;
                color: #f8fafc;
                font-family: 'Segoe UI', 'Microsoft YaHei UI';
                font-size: 12px;
                padding: 2px 4px;
            }
            QPushButton#barIconBtn {
                background: rgba(30, 41, 59, 170);
                border: 1px solid rgba(51, 65, 85, 190);
                border-radius: 9px;
                color: #cbd5e1;
                font-size: 11px;
                font-weight: 600;
                padding: 3px 7px;
            }
            QPushButton#barIconBtn:hover { background: #334155; color: #ffffff; }
            QPushButton#barMicBtn {
                background: #0284c7;
                border: none;
                border-radius: 11px;
                color: #ffffff;
                font-size: 11px;
                font-weight: 700;
                padding: 4px 10px;
            }
            QPushButton#barMicBtn:hover { background: #0369a1; }
            QPushButton#barStopBtn {
                background: #dc2626;
                border: none;
                border-radius: 10px;
                color: #ffffff;
                font-size: 11px;
                font-weight: 700;
                padding: 3px 8px;
            }
            """
        )

        outer = QVBoxLayout(card)
        outer.setContentsMargins(10, 5, 8, 5)
        outer.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(6)

        self._grip = QLabel("⋮⋮")
        self._grip.setStyleSheet("color: #64748b; font-size: 12px; font-weight: 700; padding: 0 2px; background: transparent;")
        self._grip.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        self._grip.setToolTip(tr(self._lang, "bar_drag_tip"))

        self._dot = QLabel("●")
        self._dot.setStyleSheet("color: #38bdf8; font-size: 14px; background: transparent;")
        self._dot.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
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
        top.addWidget(self._grip)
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
        self._meta_left = QLabel(f"{self._provider} · {self._mode} · {effort_label(self._lang, self._effort)}")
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
        for drag_w in (card, self._grip, self._dot, self._meta_left, self._meta_right, self._input_level):
            drag_w.installEventFilter(self)
        self._has_feedback = False
        self._compact = False
        self.set_compact(settings.compact_bar)

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(250)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

    def reset_position(self) -> None:
        """Place the floating bar at the Skydive-style top-center default position."""
        self._user_moved = False
        geo = _screen_available(self)
        if geo is not None:
            x = geo.left() + (geo.width() - self.width()) // 2
            y = geo.top() + 12
            self.move(x, y)

    def _keep_on_screen(self, center_x: int | None = None, top_y: int | None = None) -> None:
        geo = _screen_available(self)
        if geo is None:
            return
        x = (center_x - self.width() // 2) if center_x is not None else self.x()
        y = top_y if top_y is not None else self.y()
        x = max(geo.left() + 4, min(x, geo.right() - self.width() - 4))
        y = max(geo.top() + 4, min(y, geo.bottom() - self.height() - 4))
        self.move(x, y)

    def set_compact(self, compact: bool) -> None:
        old_center_x = self.x() + self.width() // 2 if self._user_moved else None
        old_top_y = self.y() if self._user_moved else None
        self._compact = compact
        self._fold.setText(tr(self._lang, "bar_expand") if compact else tr(self._lang, "bar_fold"))
        self._input.setPlaceholderText(tr(self._lang, "bar_input_compact") if compact else tr(self._lang, "bar_input_full"))
        for widget in (self._console_btn, self._settings_btn):
            widget.setVisible(not compact)
        self.setFixedWidth(368 if compact else 512)
        self._sync_details()
        self.adjustSize()
        if self._user_moved:
            self._keep_on_screen(old_center_x, old_top_y)
        else:
            self.reset_position()

    def apply_language(self, lang: str) -> None:
        self._lang = norm_lang(lang)
        self._grip.setToolTip(tr(self._lang, "bar_drag_tip"))
        self._stop_btn.setText(tr(self._lang, "bar_stop"))
        self._hf_btn.setText(tr(self._lang, "bar_live_on") if self._hands_free else tr(self._lang, "bar_live"))
        self._hf_btn.setToolTip(tr(self._lang, "bar_live_tip"))
        self._console_btn.setText(tr(self._lang, "bar_console"))
        self._console_btn.setToolTip(tr(self._lang, "bar_console_tip"))
        self._settings_btn.setText(tr(self._lang, "bar_settings"))
        self._fold.setToolTip(tr(self._lang, "bar_fold_tip"))
        self._mic_btn.setToolTip(tr(self._lang, "bar_mic_tip"))
        if not self._recording:
            self._mic_btn.setText(tr(self._lang, "bar_mic"))
        self._idle_label = f"{_status_text(self._last_status_key, self._lang)} · {tr(self._lang, 'bar_idle_suffix')}"
        if not self._recording and self._busy_since is None:
            self._meta_right.setText(self._idle_label)
        if not self._has_feedback:
            self._meta_left.setText(f"{self._provider} · {self._mode} · {effort_label(self._lang, self._effort)}")
        self.set_compact(self._compact)

    def _sync_details(self):
        # Keep live voice, microphone, and emergency stop always visible even when folded.
        active = self._hands_free or self._recording or self._busy_since is not None
        self._meta_left.setVisible(not self._compact or self._has_feedback)
        self._meta_right.setVisible(not self._compact or (active and not self._has_feedback))
        self._hf_btn.setVisible(True)
        if self._has_feedback:
            width = self.width() - (30 if self._compact else 180)
            if not self._input_level.isHidden():
                width -= 68
            self._meta_left.setText(self._meta_left.fontMetrics().elidedText(
                self._meta_left.toolTip(), Qt.TextElideMode.ElideRight, width))
        self.layout().itemAt(0).widget().layout().activate()
        self.layout().invalidate()
        self.adjustSize()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._icon_applied:
            self._icon_applied = True
            apply_window_icon(self)
            app = QApplication.instance()
            if app is not None and app.platformName().lower() == "windows":
                exclude_from_capture(self)

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype == QEvent.Type.MouseButtonDblClick and obj is self._grip and event.button() == Qt.MouseButton.LeftButton:
            self.reset_position()
            return True
        if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._grip.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            return True
        if etype == QEvent.Type.MouseMove and self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._user_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            return True
        if etype == QEvent.Type.MouseButtonRelease and self._drag_offset is not None:
            self._drag_offset = None
            self._grip.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
            return True
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._grip.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._user_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        self._grip.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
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
        self._meta_left.setText(f"{self._provider} · {self._mode} · {effort_label(self._lang, self._effort)}")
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

    def set_meta(self, provider: str, mode: str, effort: str | None = None) -> None:
        self._provider = provider
        self._mode = mode
        if effort is not None:
            self._effort = effort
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
            if label in ("Listening", "Done", "Paused", "Connected") and self._has_feedback and not self._feedback.isActive():
                self._feedback.start(4500)
        self._last_status_key = label
        self._idle_label = f"{_status_text(label, self._lang)} · {tr(self._lang, 'bar_idle_suffix')}"
        self._meta_right.setText(self._idle_label)
        if label == "Listening":
            self.show_listening()
        self._sync_details()

    def _tick_elapsed(self) -> None:
        if self._busy_since is not None:
            dt = time.monotonic() - self._busy_since
            self._meta_right.setText(tr(self._lang, "bar_elapsed", dt=dt))

    def set_recording(self, active: bool, *, trial=False) -> None:
        self._recording = active
        if active:
            self._mic_btn.setText(tr(self._lang, "bar_mic_end_trial") if trial else tr(self._lang, "bar_mic_send"))
            self._mic_btn.setStyleSheet(
                "background: #dc2626; border: none; border-radius: 11px; color: #ffffff; font-size: 11px; font-weight: 700; padding: 4px 10px;"
            )
            self._meta_right.setText(tr(self._lang, "bar_trial") if trial else tr(self._lang, "bar_recording"))
        else:
            self._mic_btn.setText(tr(self._lang, "bar_mic"))
            self._mic_btn.setStyleSheet("")
        self._sync_details()

    def show_listening(self, silent: bool = False) -> None:
        if self._hands_free and not self._recording and self._busy_since is None:
            self._meta_right.setText(tr(self._lang, "bar_silent") if silent else tr(self._lang, "bar_listening"))

    def set_input_level(self, value: int) -> None:
        if self._hands_free:
            self._input_level.setValue(value)

    def set_hands_free_ui(self, active: bool) -> None:
        self._hands_free = active
        self._input_level.setValue(0)
        self._input_level.setVisible(active and self._captions_enabled)
        if active:
            self.show_listening()
            self._hf_btn.setText(tr(self._lang, "bar_live_on"))
            self._hf_btn.setStyleSheet(
                "background: #059669; border: none; border-radius: 9px; color: #ffffff; font-size: 11px; font-weight: 700; padding: 3px 7px;"
            )
        else:
            if not self._recording and self._busy_since is None:
                self._meta_right.setText(self._idle_label)
            self._hf_btn.setText(tr(self._lang, "bar_live"))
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
    confirm_toggled = Signal(bool)
    language_toggled = Signal(str)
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
        self.setWindowTitle("Freedive for Windows")
        self.setMinimumSize(460, 420)
        self.setStyleSheet(DARK_QSS)
        self._icon_applied = False
        apply_window_icon(self)
        self._mode_buttons: dict[str, QPushButton] = {}
        self._mode = settings.mode
        self._lang = norm_lang(getattr(settings, "language", "zh"))
        self._confirmations_on = settings.confirmations
        self._provider = settings.provider
        self._decider = settings.decider
        self._effort = str(getattr(settings, "reasoning_effort", "none") or "none")
        self._last_status_key = "Connecting"
        self._trial_active = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        icon_lbl = QLabel()
        icon_lbl.setPixmap(app_icon().pixmap(22, 22))
        icon_lbl.setFixedSize(24, 24)
        title = QLabel(tr(self._lang, "app_title"))
        self._title_lbl = title
        title.setStyleSheet("font-size: 17px; font-weight: 700; color: #f8fafc;")
        self._status_pill = QLabel("正在连接…")
        self._status_pill.setStyleSheet(
            "background: #1e293b; border: 1px solid #334155; border-radius: 10px; "
            "padding: 3px 10px; font-size: 12px; color: #38bdf8;"
        )
        self._lang_btn = QPushButton(tr(self._lang, "lang_toggle_btn"))
        self._lang_btn.setToolTip(tr(self._lang, "lang_toggle_tip"))
        self._lang_btn.clicked.connect(lambda: self.language_toggled.emit("en" if self._lang == "zh" else "zh"))
        self._compact_btn = QPushButton(tr(self._lang, "pop_compact"))
        self._compact_btn.clicked.connect(self.compact_requested.emit)
        self._settings_btn = QPushButton(tr(self._lang, "pop_settings"))
        self._settings_btn.clicked.connect(self.settings_requested.emit)
        hdr.addWidget(icon_lbl)
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self._status_pill)
        hdr.addWidget(self._lang_btn)
        hdr.addWidget(self._compact_btn)
        hdr.addWidget(self._settings_btn)
        self._quit_btn = QPushButton(tr(self._lang, "pop_quit"))
        self._quit_btn.setToolTip(tr(self._lang, "pop_quit_tip"))
        self._quit_btn.clicked.connect(self.quit_requested.emit)
        hdr.addWidget(self._quit_btn)
        root.addLayout(hdr)

        self._provider_label = QLabel(
            tr(self._lang, "pop_provider_fmt", provider=self._provider, effort=effort_label(self._lang, self._effort), decider=self._decider)
        )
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
        self._confirm_btn = QPushButton()
        self._confirm_btn.setCheckable(True)
        self._confirm_btn.setToolTip("关闭后自动执行转交/删除/发送，仍拦截危险命令行")
        self._confirm_btn.toggled.connect(self.confirm_toggled.emit)
        self.set_confirmations(settings.confirmations)
        mode_row.addWidget(self._confirm_btn)
        root.addLayout(mode_row)

        # Ask input row
        ask_row = QHBoxLayout()
        self._ask_input = QLineEdit()
        self._ask_input.setPlaceholderText("例如，让 DeepSeek 帮我规划测试，或直接提问“屏幕上这个报错是什么意思？”")
        self._ask_input.returnPressed.connect(self._submit)
        self._ask_screen_btn = QPushButton(tr(self._lang, "ask_screen_btn"))
        self._ask_screen_btn.setToolTip(tr(self._lang, "ask_screen_tip"))
        self._ask_screen_btn.clicked.connect(self._prepare_screen_question)
        send_btn = self._send_btn = QPushButton("执行")
        send_btn.setObjectName("primaryBtn")
        send_btn.clicked.connect(self._submit)
        self._ask_input.textChanged.connect(self._update_submit)
        ask_row.addWidget(self._ask_input, 1)
        ask_row.addWidget(self._ask_screen_btn)
        ask_row.addWidget(send_btn)
        root.addLayout(ask_row)

        # Dedicated grounded Q&A reply card (visible whenever assistant answers via say)
        self._answer_card = QFrame()
        self._answer_card.setObjectName("answerCard")
        self._answer_card.setStyleSheet(
            "#answerCard { background: #162238; border: 1px solid #38bdf8; border-radius: 10px; }"
        )
        ans_lay = QVBoxLayout(self._answer_card)
        ans_lay.setContentsMargins(10, 8, 10, 8)
        ans_lay.setSpacing(6)
        ans_hdr = QHBoxLayout()
        self._answer_title = QLabel(tr(self._lang, "answer_title"))
        self._answer_title.setStyleSheet("color: #7dd3fc; font-size: 12px; font-weight: 700; background: transparent;")
        self._answer_copy_btn = QPushButton(tr(self._lang, "answer_copy"))
        self._answer_copy_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self._answer_copy_btn.clicked.connect(self._copy_answer)
        ans_close = QPushButton("×")
        ans_close.setFixedWidth(26)
        ans_close.setStyleSheet("padding: 2px 4px; font-size: 12px;")
        ans_close.clicked.connect(self._answer_card.hide)
        ans_hdr.addWidget(self._answer_title)
        ans_hdr.addStretch(1)
        ans_hdr.addWidget(self._answer_copy_btn)
        ans_hdr.addWidget(ans_close)
        self._answer_text = QLabel("")
        self._answer_text.setWordWrap(True)
        self._answer_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._answer_text.setStyleSheet("color: #f8fafc; font-size: 13px; background: transparent;")
        ans_lay.addLayout(ans_hdr)
        ans_lay.addWidget(self._answer_text)
        self._answer_card.hide()
        root.addWidget(self._answer_card)

        targets = QHBoxLayout()
        self._handoff_lbl = QLabel(tr(self._lang, "pop_handoff_lbl"))
        targets.addWidget(self._handoff_lbl)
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
        self._ptt_btn = QPushButton(tr(self._lang, "pop_ptt_idle"))
        self._ptt_btn.clicked.connect(self._toggle_ptt)
        self._hf_btn = QPushButton(tr(self._lang, "pop_hf_off"))
        self._hf_btn.clicked.connect(self._toggle_hands_free)
        self._stop_btn = QPushButton(tr(self._lang, "pop_stop"))
        self._stop_btn.setObjectName("dangerBtn")
        self._stop_btn.clicked.connect(self.stop_requested.emit)
        self._trial_btn = QPushButton(tr(self._lang, "pop_trial"))
        self._trial_btn.setToolTip("仅在本机识别，不执行指令。再点一次结束。")
        self._trial_btn.clicked.connect(self.trial_requested.emit)
        ctrl_row.addWidget(self._ptt_btn, 1)
        ctrl_row.addWidget(self._trial_btn)
        ctrl_row.addWidget(self._hf_btn)
        ctrl_row.addWidget(self._stop_btn)
        root.addLayout(ctrl_row)

        # Console Log + Persistent Run History Tabs (OpenSky Tasks sidebar pattern)
        tabs = self._tabs = QTabWidget()

        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.document().setMaximumBlockCount(6000)
        self._log.setPlaceholderText("指令日志、安全判定与语音播报将显示在这里...")
        tabs.addTab(self._log, tr(self._lang, "pop_tab_log"))

        hist_page = QWidget()
        hist_layout = QVBoxLayout(hist_page)
        hist_layout.setContentsMargins(6, 6, 6, 6)
        hist_layout.setSpacing(6)
        hist_bar = QHBoxLayout()
        self._hist_hint = QLabel(tr(self._lang, "pop_hist_hint"))
        self._hist_hint.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self._clear_btn = QPushButton(tr(self._lang, "pop_hist_clear"))
        self._clear_btn.clicked.connect(self.clear_history_requested.emit)
        hist_bar.addWidget(self._hist_hint)
        hist_bar.addStretch(1)
        hist_bar.addWidget(self._clear_btn)
        self._history_list = QListWidget()
        self._history_list.itemDoubleClicked.connect(self._on_history_replay)
        hist_layout.addLayout(hist_bar)
        hist_layout.addWidget(self._history_list, 1)
        tabs.addTab(hist_page, tr(self._lang, "pop_tab_hist"))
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
        self._zoom = QPushButton(tr(self._lang, "pop_zoom_in"))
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
        tabs.addTab(painting, tr(self._lang, "pop_tab_paint"))

        root.addWidget(tabs, 1)

        # Featured promotion bar (clean, scannable, non-intrusive)
        promo_card = QFrame()
        promo_card.setObjectName("promoCard")
        promo_card.setStyleSheet(
            "#promoCard { background: #132036; border: 1px solid #263a59; border-radius: 10px; }"
        )
        promo_row = QHBoxLayout(promo_card)
        promo_row.setContentsMargins(10, 6, 10, 6)
        promo_row.setSpacing(8)
        self._promo_lbl = QLabel(tr(self._lang, "promo_label"))
        self._promo_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 700; background: transparent;")
        self._promo_tools_btn = QPushButton(tr(self._lang, "promo_tools"))
        self._promo_tools_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._promo_tools_btn.setToolTip(PROMO_TOOLS_URL)
        self._promo_tools_btn.setStyleSheet(
            "QPushButton { background: #0f2e2b; border: 1px solid #14b8a6; color: #99f6e4; "
            "border-radius: 7px; padding: 4px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #134e4a; color: #ffffff; }"
        )
        self._promo_tools_btn.clicked.connect(lambda: _open_external_url(PROMO_TOOLS_URL))
        self._promo_relay_btn = QPushButton(tr(self._lang, "promo_relay"))
        self._promo_relay_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self._promo_relay_btn.setToolTip(PROMO_RELAY_URL)
        self._promo_relay_btn.setStyleSheet(
            "QPushButton { background: #172554; border: 1px solid #38bdf8; color: #bae6fd; "
            "border-radius: 7px; padding: 4px 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #1e3a8a; color: #ffffff; }"
        )
        self._promo_relay_btn.clicked.connect(lambda: _open_external_url(PROMO_RELAY_URL))
        promo_row.addWidget(self._promo_lbl)
        promo_row.addWidget(self._promo_tools_btn, 1)
        promo_row.addWidget(self._promo_relay_btn, 1)
        root.addWidget(promo_card)

        self._hint_lbl = QLabel(tr(self._lang, "pop_hint"))
        self._hint_lbl.setWordWrap(True)
        self._hint_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
        root.addWidget(self._hint_lbl)

        geo = _screen_available(self)
        if geo is not None:
            self.resize(min(580, max(460, geo.width() - 48)), min(620, max(420, int(geo.height() * 0.80))))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._icon_applied:
            self._icon_applied = True
            apply_window_icon(self)
            app = QApplication.instance()
            if app is not None and app.platformName().lower() == "windows":
                exclude_from_capture(self)

    def set_connected(self, ready: bool) -> None:
        for widget in (self._ask_input, self._send_btn, self._ptt_btn, self._trial_btn, self._hf_btn, self._history_list, *self._destinations):
            widget.setEnabled(ready)

    def restore_desktop(self, text: str) -> None:
        if not self._ask_input.text() and parse_desktop_task(text):
            self._ask_input.setText(text)

    def _update_submit(self) -> None:
        task = parse_desktop_task(self._ask_input.text())
        key = "pop_exec"
        if task:
            if self._mode != "drive":
                key = "pop_preview"
            elif not task.prompt:
                key = "pop_open"
            else:
                key = "pop_submit" if task.submit else "pop_fill"
        self._send_btn.setText(tr(self._lang, key))

    def _prepare_screen_question(self) -> None:
        cur = self._ask_input.text().strip()
        if not cur:
            self._ask_input.setText("请问当前屏幕上显示的是什么？")
            self._ask_input.setFocus()
            self._ask_input.selectAll()
        else:
            if not cur.startswith(("请问", "帮我看")):
                self._ask_input.setText(f"请问当前屏幕：{cur}")
            self._submit()

    def show_answer(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        self._answer_text.setText(cleaned)
        self._answer_copy_btn.setText(tr(self._lang, "answer_copy"))
        self._answer_card.show()

    def _copy_answer(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._answer_text.text())
            self._answer_copy_btn.setText(tr(self._lang, "answer_copied"))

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
            self._hf_btn.setText(tr(self._lang, "pop_hf_on"))
            self._hf_btn.setStyleSheet("background-color: #059669; border: none; color: #ffffff; font-weight: 700;")
        else:
            self._hf_btn.setText(tr(self._lang, "pop_hf_off"))
            self._hf_btn.setStyleSheet("")

    def _toggle_ptt(self) -> None:
        if not self._recording:
            self.ptt_pressed.emit()
        else:
            self.set_recording(False)
            self.ptt_released.emit()

    def set_recording(self, active: bool, *, trial=False) -> None:
        self._recording = active
        self._trial_active = bool(active and trial)
        self._trial_btn.setText(tr(self._lang, "pop_trial_end") if active and trial else tr(self._lang, "pop_trial"))
        self._trial_btn.setEnabled((not active or trial) and self._ask_input.isEnabled())
        if active:
            self._ptt_btn.setText(tr(self._lang, "pop_ptt_trial") if trial else tr(self._lang, "pop_ptt_rec"))
            self._ptt_btn.setStyleSheet("background-color: #dc2626; border: none; color: #ffffff; font-weight: 700;")
        else:
            self._ptt_btn.setText(tr(self._lang, "pop_ptt_idle"))
            self._ptt_btn.setStyleSheet("")

    def _submit(self) -> None:
        text = self._ask_input.text().strip()
        if text:
            self._ask_input.clear()
            self.append_log("you", text)
            self.send_requested.emit(text)

    def set_status(self, text: str, color: str = "#38bdf8") -> None:
        self._last_status_key = text
        self._status_pill.setText(_status_text(text, self._lang))
        self._status_pill.setStyleSheet(
            f"background: #1e293b; border: 1px solid {color}; border-radius: 10px; "
            f"padding: 3px 10px; font-size: 12px; color: {color};"
        )

    def set_provider_info(self, provider: str, decider: str, effort: str | None = None) -> None:
        self._provider = provider
        self._decider = decider
        if effort is not None:
            self._effort = effort
        self._provider_label.setText(
            tr(self._lang, "pop_provider_fmt", provider=self._provider, effort=effort_label(self._lang, self._effort), decider=self._decider)
        )

    def set_confirmations(self, enabled: bool) -> None:
        self._confirmations_on = enabled
        self._confirm_btn.blockSignals(True)
        self._confirm_btn.setChecked(enabled)
        self._confirm_btn.setText(tr(self._lang, "pop_confirm_on") if enabled else tr(self._lang, "pop_confirm_off"))
        self._confirm_btn.setToolTip(tr(self._lang, "pop_confirm_tip"))
        self._confirm_btn.setStyleSheet(
            "" if enabled else "background-color: #065f46; border: 1px solid #34d399; color: #ecfdf5;"
        )
        self._confirm_btn.blockSignals(False)

    def apply_language(self, lang: str) -> None:
        self._lang = norm_lang(lang)
        self._title_lbl.setText(tr(self._lang, "app_title"))
        self._lang_btn.setText(tr(self._lang, "lang_toggle_btn"))
        self._lang_btn.setToolTip(tr(self._lang, "lang_toggle_tip"))
        self._compact_btn.setText(tr(self._lang, "pop_compact"))
        self._settings_btn.setText(tr(self._lang, "pop_settings"))
        self._quit_btn.setText(tr(self._lang, "pop_quit"))
        self._quit_btn.setToolTip(tr(self._lang, "pop_quit_tip"))
        self._mode_buttons["dry-run"].setText(tr(self._lang, "pop_mode_dry"))
        self._mode_buttons["drive"].setText(tr(self._lang, "pop_mode_drive"))
        self._mode_buttons["guide"].setText(tr(self._lang, "pop_mode_guide"))
        self._ask_input.setPlaceholderText(tr(self._lang, "pop_ask_ph"))
        self._ask_screen_btn.setText(tr(self._lang, "ask_screen_btn"))
        self._ask_screen_btn.setToolTip(tr(self._lang, "ask_screen_tip"))
        self._answer_title.setText(tr(self._lang, "answer_title"))
        self._answer_copy_btn.setText(tr(self._lang, "answer_copy"))
        self._promo_lbl.setText(tr(self._lang, "promo_label"))
        self._promo_tools_btn.setText(tr(self._lang, "promo_tools"))
        self._promo_relay_btn.setText(tr(self._lang, "promo_relay"))
        self._handoff_lbl.setText(tr(self._lang, "pop_handoff_lbl"))
        self._stop_btn.setText(tr(self._lang, "pop_stop"))
        self._tabs.setTabText(0, tr(self._lang, "pop_tab_log"))
        self._tabs.setTabText(1, tr(self._lang, "pop_tab_hist"))
        self._tabs.setTabText(2, tr(self._lang, "pop_tab_paint"))
        self._hist_hint.setText(tr(self._lang, "pop_hist_hint"))
        self._clear_btn.setText(tr(self._lang, "pop_hist_clear"))
        self._zoom.setText(tr(self._lang, "pop_zoom_out") if self._zoom.isChecked() else tr(self._lang, "pop_zoom_in"))
        self._hint_lbl.setText(tr(self._lang, "pop_hint"))
        self._update_submit()
        self.set_confirmations(self._confirmations_on)
        self.set_hands_free_ui(self._hands_free)
        self.set_recording(self._recording, trial=self._trial_active)
        self._provider_label.setText(
            tr(self._lang, "pop_provider_fmt", provider=self._provider, effort=effort_label(self._lang, self._effort), decider=self._decider)
        )
        self._status_pill.setText(_status_text(self._last_status_key, self._lang))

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
        self._zoom.setText(tr(self._lang, "pop_zoom_out") if enabled else tr(self._lang, "pop_zoom_in"))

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
        self.tray.setToolTip(tr("zh", "tray_tooltip"))
        menu = self._menu = QMenu()

        act_bar = QAction("显示/隐藏 悬浮指令条", menu)
        act_bar.triggered.connect(self._toggle_bar)
        act_show = QAction("打开完整控制台与历史", menu)
        act_show.triggered.connect(self._toggle_console)
        act_settings = QAction("设置...", menu)
        act_settings.triggered.connect(on_open_settings)
        act_tools = QAction("实用工具站 (veryusefultools.com)", menu)
        act_tools.triggered.connect(lambda: _open_external_url(PROMO_TOOLS_URL))
        act_relay = QAction("鹊桥中转站 (queqiaozhongzhuan.top)", menu)
        act_relay.triggered.connect(lambda: _open_external_url(PROMO_RELAY_URL))
        act_stop = QAction("急停 (Esc×2)", menu)
        act_stop.triggered.connect(on_stop)
        act_quit = QAction("退出 Freedive", menu)
        act_quit.triggered.connect(on_quit)

        menu.addAction(act_bar)
        menu.addAction(act_show)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_tools)
        menu.addAction(act_relay)
        menu.addSeparator()
        menu.addAction(act_stop)
        menu.addAction(act_quit)

        self._act_bar = act_bar
        self._act_show = act_show
        self._act_settings = act_settings
        self._act_tools = act_tools
        self._act_relay = act_relay
        self._act_stop = act_stop
        self._act_quit = act_quit
        self._popover = popover
        self._bar = dive_bar
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.show()

    def apply_language(self, lang: str) -> None:
        code = norm_lang(lang)
        self.tray.setToolTip(tr(code, "tray_tooltip"))
        self._act_bar.setText(tr(code, "tray_bar"))
        self._act_show.setText(tr(code, "tray_console"))
        self._act_settings.setText(tr(code, "tray_settings"))
        self._act_tools.setText(tr(code, "promo_tools"))
        self._act_relay.setText(tr(code, "promo_relay"))
        self._act_stop.setText(tr(code, "tray_stop"))
        self._act_quit.setText(tr(code, "tray_quit"))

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
