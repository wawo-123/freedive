"""Transparent click-through Windows companion overlay and interactive confirmation pill."""
from __future__ import annotations

import collections
import ctypes
import math
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QPlainTextEdit,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

STATE_COLORS: dict[str, QColor] = {
    "Idle": QColor("#64748b"),
    "Listening": QColor("#38bdf8"),
    "Thinking": QColor("#a855f7"),
    "Working": QColor("#22c55e"),
    "Dry-run": QColor("#f59e0b"),
    "Guide": QColor("#06b6d4"),
    "Waiting for you": QColor("#f59e0b"),
    "Paused": QColor("#f97316"),
    "Done": QColor("#10b981"),
    "Error": QColor("#ef4444"),
}


@dataclass
class _InkItem:
    shape: str
    params: dict[str, Any]
    color: QColor
    expires_at: float
    label: str = ""


@dataclass
class _RippleItem:
    x: float
    y: float
    color: QColor
    started_at: float
    duration_s: float = 0.55


def exclude_from_capture(widget: QWidget) -> None:
    """Exclude Freedive UI/overlay windows from screen capture (Windows 10 2004+ WDA_EXCLUDEFROMCAPTURE=0x11)."""
    if sys.platform != "win32":
        return
    if os.environ.get("FREEDIVE_ALLOW_CAPTURE", "").strip().lower() in ("1", "true", "yes"):
        return
    try:
        hwnd = int(widget.winId())
        ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x00000011)
    except Exception:
        pass


_exclude_from_capture = exclude_from_capture


class CompanionOverlay(QWidget):
    """Fullscreen transparent click-through overlay for the Freefall companion orb & Guide ink."""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        screen = QApplication.primaryScreen()
        geo = screen.geometry() if screen else QRectF(0, 0, 1920, 1080).toRect()
        self.setGeometry(geo)
        self._origin_x = geo.x()
        self._origin_y = geo.y()

        self._cur_x = geo.width() * 0.5
        self._cur_y = geo.height() * 0.5
        self._dst_x = self._cur_x
        self._dst_y = self._cur_y
        self._state = "Idle"
        self._caption = ""
        self._has_target = False
        self._visible_until = 0.0
        self._phase = 0.0
        self._ink: list[_InkItem] = []
        self._ripples: list[_RippleItem] = []
        self._trail: collections.deque[tuple[float, float, float]] = collections.deque(maxlen=26)
        self._affinity_applied = False

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _ensure_shown(self) -> None:
        was_hidden = not self.isVisible()
        if was_hidden:
            self.show()
        if not self._affinity_applied:
            _exclude_from_capture(self)
            self._affinity_applied = True
        if was_hidden and sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                # Re-assert HWND_TOPMOST (-1) without activating so overlay stays above maximized apps.
                ctypes.windll.user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)
            except Exception:
                pass

    def move_companion(self, screen_x: float, screen_y: float, state: str, caption: str = "", ttl_s: float = 1.4) -> None:
        nx = (screen_x - self._origin_x) / self.devicePixelRatioF()
        ny = (screen_y - self._origin_y) / self.devicePixelRatioF()
        moved_far = math.hypot(nx - self._dst_x, ny - self._dst_y) >= 18.0
        self._dst_x = nx
        self._dst_y = ny
        self._has_target = True
        self._state = state
        self._caption = caption[:90]
        now = time.monotonic()
        self._visible_until = now + ttl_s
        if moved_far or state in ("Working", "Guide", "Dry-run"):
            col = STATE_COLORS.get(state, QColor("#38bdf8"))
            if not self._ripples or now - self._ripples[-1].started_at >= 0.14:
                self._ripples.append(_RippleItem(x=nx, y=ny, color=col, started_at=now))
                if len(self._ripples) > 10:
                    self._ripples = self._ripples[-10:]
        self._ensure_shown()
        self.update()

    def set_state(self, state: str, caption: str = "", ttl_s: float = 2.0) -> None:
        self._state = state
        if caption:
            self._caption = caption[:90]
        elif state in ("Idle", "Listening", "Done", "Paused"):
            self._caption = ""
        if state in ("Idle", "Listening", "Paused", "Done", "Thinking"):
            self._visible_until = 0.0
            self._has_target = False
            self._trail.clear()
        elif state in ("Working", "Waiting for you"):
            # Only keep the floating box visible when anchored to a real action coordinate.
            self._visible_until = (time.monotonic() + ttl_s) if self._has_target else 0.0
        else:
            self._visible_until = time.monotonic() + ttl_s if self._has_target else 0.0
        if self._visible_until > 0:
            self._ensure_shown()
        self.update()

    def add_ink(self, shape: str, params: dict[str, Any], color: str, ttl_ms: int) -> None:
        if shape == "clear":
            self._ink.clear()
            self.update()
            return
        # Win32 capture reports physical pixels. QPainter draws in logical pixels.
        scale = self.devicePixelRatioF()
        raw_params = params
        params = {k: float(v) / scale for k, v in raw_params.items()
                  if k in {"x", "y", "x1", "y1", "x2", "y2", "r", "w", "h"} and isinstance(v, (float, int))}
        label = str(raw_params.get("label", "") or "").strip()[:120]
        if shape == "pointer":
            x, y = params["x"], params["y"]
            dx = 92 if x < self.width() / 2 else -92
            dy = 62 if y < self.height() / 2 else -62
            shape = "arrow"
            params = {"x1": x + dx, "y1": y + dy, "x2": x, "y2": y}
        self._ink.append(
            _InkItem(
                shape=shape,
                params=params,
                color=QColor(color),
                expires_at=time.monotonic() + max(0.3, ttl_ms / 1000.0),
                label=label,
            )
        )
        self._ensure_shown()
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        self._phase = (self._phase + 0.12) % (math.tau)
        prev_x, prev_y = self._cur_x, self._cur_y
        self._cur_x += (self._dst_x - self._cur_x) * 0.28
        self._cur_y += (self._dst_y - self._cur_y) * 0.28
        if math.hypot(self._cur_x - prev_x, self._cur_y - prev_y) >= 2.0:
            self._trail.append((self._cur_x, self._cur_y, now))
        while self._trail and now - self._trail[0][2] > 0.45:
            self._trail.popleft()
        self._ink = [it for it in self._ink if it.expires_at > now]
        self._ripples = [rp for rp in self._ripples if (now - rp.started_at) < rp.duration_s]

        active = now < self._visible_until or bool(self._ink) or bool(self._ripples)
        if active:
            self._ensure_shown()
            self.update()
        elif self.isVisible():
            self._trail.clear()
            self.hide()

    def paintEvent(self, _event) -> None:
        now = time.monotonic()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 1. Draw Guide / Ink shapes
        for it in self._ink:
            alpha = min(1.0, max(0.0, (it.expires_at - now) / 0.6))
            col = QColor(it.color)
            col.setAlphaF(0.88 * alpha)
            pen = QPen(col, 3.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            p = it.params
            if it.shape == "circle":
                cx = float(p.get("x", 0)) - self._origin_x
                cy = float(p.get("y", 0)) - self._origin_y
                r = float(p.get("r", 32))
                painter.drawEllipse(QPointF(cx, cy), r, r)
            elif it.shape == "heart":
                cx = float(p.get("x", 0)) - self._origin_x
                cy = float(p.get("y", 0)) - self._origin_y
                r = max(20.0, float(p.get("r", 64)))
                path = QPainterPath()
                path.moveTo(cx, cy + r * 0.85)
                path.cubicTo(cx - r * 1.15, cy + r * 0.15, cx - r * 1.15, cy - r * 0.90, cx, cy - r * 0.30)
                path.cubicTo(cx + r * 1.15, cy - r * 0.90, cx + r * 1.15, cy + r * 0.15, cx, cy + r * 0.85)
                fill = QColor(col)
                fill.setAlphaF(0.36 * alpha)
                painter.setBrush(QBrush(fill))
                painter.setPen(QPen(col, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPath(path)
            elif it.shape == "star":
                cx = float(p.get("x", 0)) - self._origin_x
                cy = float(p.get("y", 0)) - self._origin_y
                r_out = max(20.0, float(p.get("r", 64)))
                r_in = r_out * 0.42
                pts = []
                for i in range(10):
                    ang = -math.pi / 2 + i * (math.pi / 5)
                    rad = r_out if i % 2 == 0 else r_in
                    pts.append(QPointF(cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
                fill = QColor(col)
                fill.setAlphaF(0.32 * alpha)
                painter.setBrush(QBrush(fill))
                painter.setPen(QPen(col, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPolygon(QPolygonF(pts))
            elif it.shape == "rect":
                x = float(p.get("x", 0)) - self._origin_x
                y = float(p.get("y", 0)) - self._origin_y
                w = float(p.get("w", 80))
                h = float(p.get("h", 40))
                fill = QColor(col)
                fill.setAlphaF(0.16 * alpha)
                painter.setBrush(QBrush(fill))
                painter.drawRoundedRect(QRectF(x, y, w, h), 8, 8)
            elif it.shape == "arrow":
                x1 = float(p.get("x1", 0)) - self._origin_x
                y1 = float(p.get("y1", 0)) - self._origin_y
                x2 = float(p.get("x2", 0)) - self._origin_x
                y2 = float(p.get("y2", 0)) - self._origin_y
                angle = math.atan2(y2 - y1, x2 - x1)
                head = min(20.0, math.hypot(x2 - x1, y2 - y1) * 0.55)
                p1 = QPointF(x2 - head * math.cos(angle - 0.45), y2 - head * math.sin(angle - 0.45))
                p2 = QPointF(x2 - head * math.cos(angle + 0.45), y2 - head * math.sin(angle + 0.45))
                tip = QPointF(x2, y2)
                outline = QColor(8, 24, 43, round(220 * alpha))
                for color, width in ((outline, 8.0), (col, 4.0)):
                    painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine,
                                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                    painter.setBrush(QBrush(color))
                    painter.drawLine(QPointF(x1, y1), tip)
                    painter.drawPolygon(QPolygonF([tip, p1, p2]))
            if it.label:
                if it.shape in {"circle", "heart", "star"}:
                    ax = float(p.get("x", 0)) - self._origin_x
                    ay = float(p.get("y", 0)) - self._origin_y - float(p.get("r", 32)) - 22
                elif it.shape == "rect":
                    ax = float(p.get("x", 0)) - self._origin_x + 8
                    ay = float(p.get("y", 0)) - self._origin_y - 20
                else:
                    ax = float(p.get("x1", 0)) - self._origin_x
                    ay = float(p.get("y1", 0)) - self._origin_y - 20
                font = QFont("Microsoft YaHei", 15, QFont.Weight.Bold)
                painter.setFont(font)
                fm = painter.fontMetrics()
                tw = fm.horizontalAdvance(it.label)
                th = fm.height()
                bw, bh = tw + 26.0, th + 14.0
                bx = max(12.0, min(self.width() - bw - 12.0, ax - bw / 2.0))
                by = max(12.0, min(self.height() - bh - 12.0, ay - bh / 2.0))
                bg = QColor(15, 23, 42, round(235 * alpha))
                border = QColor(col)
                border.setAlphaF(0.95 * alpha)
                painter.setPen(QPen(border, 2.5))
                painter.setBrush(QBrush(bg))
                painter.drawRoundedRect(QRectF(bx, by, bw, bh), 10.0, 10.0)
                txt_col = QColor(255, 255, 255, round(255 * alpha))
                painter.setPen(txt_col)
                painter.drawText(QRectF(bx, by, bw, bh), Qt.AlignmentFlag.AlignCenter, it.label)

        # 1b. Draw OpenSky-style expanding target ripples on active click/action targets
        for rp in self._ripples:
            prog = max(0.0, min(1.0, (now - rp.started_at) / rp.duration_s))
            fade = (1.0 - prog) ** 1.4
            r1 = 10.0 + prog * 34.0
            c1 = QColor(rp.color)
            c1.setAlphaF(0.85 * fade)
            painter.setPen(QPen(c1, max(1.2, 2.8 * fade)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(rp.x, rp.y), r1, r1)
            if prog > 0.15:
                r2 = 6.0 + (prog - 0.15) * 24.0
                c2 = QColor(rp.color)
                c2.setAlphaF(0.45 * fade)
                painter.setPen(QPen(c2, 1.5))
                painter.drawEllipse(QPointF(rp.x, rp.y), r2, r2)

        # 2. Draw glowing fading cursor trail + Companion orb + edge-aware label bubble
        if now < self._visible_until and not self._ink and self._has_target:
            base_col = STATE_COLORS.get(self._state, QColor("#38bdf8"))
            if len(self._trail) >= 2:
                pts = list(self._trail)
                for (x1, y1, t1), (x2, y2, t2) in zip(pts, pts[1:]):
                    age = max(0.0, 1.0 - (now - t2) / 0.45)
                    tcol = QColor(base_col)
                    tcol.setAlphaF(0.65 * age)
                    painter.setPen(QPen(tcol, max(1.5, 5.5 * age), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
            pulse = 1.0 + 0.14 * math.sin(self._phase)
            radius = 14.0 * pulse

            grad = QRadialGradient(QPointF(self._cur_x, self._cur_y), radius * 2.4)
            glow = QColor(base_col)
            glow.setAlpha(130)
            grad.setColorAt(0.0, glow)
            glow_end = QColor(base_col)
            glow_end.setAlpha(0)
            grad.setColorAt(1.0, glow_end)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(grad))
            painter.drawEllipse(QPointF(self._cur_x, self._cur_y), radius * 2.4, radius * 2.4)

            painter.setBrush(QBrush(base_col))
            painter.setPen(QPen(QColor("#ffffff"), 2.0))
            painter.drawEllipse(QPointF(self._cur_x, self._cur_y), 9.0, 9.0)

            label_text = f"{self._state}: {self._caption}" if self._caption else self._state
            font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(label_text) + 22
            th = 28
            # OpenSky edge-aware flip: flip left near right edge, drop below near top edge
            if self._cur_x + 18 + tw > self.width() - 12:
                bx = max(12.0, self._cur_x - tw - 18)
            else:
                bx = max(12.0, self._cur_x + 18)
            if self._cur_y < 52:
                by = min(self.height() - th - 12, self._cur_y + 20)
            else:
                by = min(self.height() - th - 12, max(12.0, self._cur_y - th / 2))

            path = QPainterPath()
            path.addRoundedRect(QRectF(bx, by, tw, th), 12, 12)
            painter.fillPath(path, QColor(15, 23, 42, 225))
            painter.setPen(QPen(base_col, 1.4))
            painter.drawPath(path)

            painter.setPen(QColor("#f8fafc"))
            painter.drawText(QRectF(bx + 11, by, tw - 22, th), Qt.AlignmentFlag.AlignVCenter, label_text)

        painter.end()


class ConfirmPill(QWidget):
    """Floating confirmation bar with countdown, Cancel, and Now buttons."""

    replied = Signal(str, bool)

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._confirm_id = ""
        self._summary = ""
        self._remaining = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        card = QWidget()
        card.setObjectName("confirmCard")
        card.setStyleSheet(
            """
            #confirmCard {
                background-color: rgba(15, 23, 42, 242);
                border: 1.5px solid #f59e0b;
                border-radius: 14px;
            }
            QLabel { color: #f8fafc; font-family: 'Segoe UI'; font-size: 13px; }
            QPushButton#cancelBtn {
                background: #334155; color: #f8fafc; border: none;
                border-radius: 8px; padding: 6px 14px; font-weight: 600;
            }
            QPushButton#cancelBtn:hover { background: #475569; }
            QPushButton#okBtn {
                background: #f59e0b; color: #0f172a; border: none;
                border-radius: 8px; padding: 6px 14px; font-weight: 700;
            }
            QPushButton#okBtn:hover { background: #fbbf24; }
            """
        )
        layout = QHBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)

        self._label = QLabel("确认操作")
        self._label.setTextFormat(Qt.TextFormat.PlainText)
        self._label.setWordWrap(True)
        self._label.setMaximumWidth(360)
        self._detail = QPlainTextEdit()
        self._detail.setReadOnly(True)
        self._detail.setFixedSize(360, 136)
        self._detail.setStyleSheet("color:#f8fafc; background:#1e293b; border:none; font-size:13px")
        self._detail.hide()
        self._cancel_btn = QPushButton("取消")
        self._cancel_btn.setObjectName("cancelBtn")
        self._ok_btn = QPushButton("确认")
        self._ok_btn.setObjectName("okBtn")
        self._lang = "zh"

        self._cancel_btn.clicked.connect(lambda: self._finish(False))
        self._ok_btn.clicked.connect(lambda: self._finish(True))

        layout.addWidget(self._detail)
        layout.addWidget(self._label, 1)
        layout.addWidget(self._cancel_btn)
        layout.addWidget(self._ok_btn)
        root.addWidget(card)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._countdown_tick)

    def ask(self, confirm_id: str, summary: str, countdown_s: int, x: float | None, y: float | None) -> None:
        if not summary and countdown_s == 0:
            # An old prompt may be dismissed before this queued event is drawn.
            if self._confirm_id == confirm_id:
                self._timer.stop()
                self._confirm_id = ""
                self.hide()
            return
        if self._confirm_id and self._confirm_id != confirm_id:
            self._finish(False)
        self._confirm_id = confirm_id
        long_text = len(summary) > 85 or summary.count("\n") >= 3
        self._detail.setVisible(long_text)
        self._detail.setPlainText(summary if long_text else "")
        self._summary = "" if long_text else summary
        self._remaining = max(1, countdown_s)
        self._update_text()
        self.adjustSize()

        screen = QApplication.screenAt(QPointF(x, y).toPoint()) if x is not None and y is not None else None
        screen = screen or QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QRectF(0, 0, 1920, 1080).toRect()
        px = int((x or (geo.width() // 2)) - self.width() // 2)
        py = int((y or 100) + 28)
        px = max(geo.left() + 16, min(geo.right() - self.width() - 16, px))
        py = max(geo.top() + 16, min(geo.bottom() - self.height() - 16, py))
        self.move(px, py)
        self.show()
        _exclude_from_capture(self)
        self.raise_()
        self._timer.start()

    def cancel_active(self) -> None:
        if self.isVisible() and self._confirm_id:
            self._finish(False)

    def dismiss(self, confirm_id: str = "") -> None:
        """Hide a stale confirmation pill without emitting a reply."""
        if confirm_id and self._confirm_id != confirm_id:
            return
        if self._confirm_id or self.isVisible():
            self._timer.stop()
            self._confirm_id = ""
            self.hide()

    def apply_language(self, lang: str) -> None:
        from .i18n import norm_lang, tr
        self._lang = norm_lang(lang)
        self._cancel_btn.setText(tr(self._lang, "confirm_cancel"))
        self._ok_btn.setText(tr(self._lang, "confirm_ok"))
        if not self._confirm_id:
            self._label.setText(tr(self._lang, "confirm_title"))

    def _update_text(self) -> None:
        self._label.setText(f"{self._summary} ({self._remaining}s)")

    def _countdown_tick(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            self._finish(False)
        else:
            self._update_text()

    def _finish(self, approved: bool) -> None:
        self._timer.stop()
        cid = self._confirm_id
        self._confirm_id = ""
        self.hide()
        if cid:
            self.replied.emit(cid, approved)
