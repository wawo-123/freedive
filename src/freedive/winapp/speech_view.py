"""Local-only speech/screen alignment. No partial transcript enters the command stream."""
from dataclasses import dataclass, field
import re
import uuid


_VISUAL = re.compile(
    r"屏幕|界面|窗口|画面|画布|面板|弹窗|弹框|菜单|按钮|选项|图标|时间线|剪映|视频|这一帧|上一帧|"
    r"刚才|刚刚|之前那个|这个|那个|这里|那里|这儿|那儿|鼠标|左边|右边|上面|下面|选中|选项卡|"
    r"点击|点一下|点开|拖到|拖动|看一下|看下|帮我看|对比|变化|"
    r"\b(screen|window|click|drag|this|that|here|there|previous|earlier|timeline|button)\b", re.I)


def visual_request(text):
    return bool(_VISUAL.search(text))


@dataclass
class SpeechWindow:
    record: int
    generation: int
    hwnd: int
    key: str = field(default_factory=lambda: uuid.uuid4().hex)
    invalid: bool = False
    prelook: bool = False
    seq: int = 0
    captured: float = 0.0
    count: int = 0

    def matches(self, hwnd, generation):
        if not hwnd or hwnd != self.hwnd or generation != self.generation:
            self.invalid = True
        return not self.invalid


def visible_target(elements, text):
    """Show an unambiguous control match as feedback only. Never click from this."""
    matches = set()
    for item in elements:
        if not item.get("enabled") or item.get("role") not in {
                "AXButton", "AXMenuItem", "AXTab", "AXCheckBox", "AXRadioButton"}:
            continue
        title = item.get("title", "").strip()
        if 2 <= len(title) <= 14 and title.casefold() in text.casefold():
            matches.add(title)
    return next(iter(matches)) if len(matches) == 1 else ""
