"""Instant commands: a small English grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""
from __future__ import annotations

import ast
import math
import re
import sys
import urllib.parse
from dataclasses import dataclass

from .act.keys import parse_combo
from .commands import MAX_TYPE_CHARS, quote

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
MAX_PAINT_CHARS = 360

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+)+", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(double[\s-]?click|right[\s-]?click|click)(?:\s+(?:here|there|it|that))?$", re.I)
_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat | paint | batch
    text: str = ""  # open: the name; type: the text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    lines: tuple[str, ...] = ()  # batch: multi-step instant command sequence
    editor: str = ""  # type: direct dictation target, or current focused field
    check_edit: bool = False  # conditional phrasing needs confirmation in Drive
    utility: str = ""  # Windows-only batches bound to one verified app


def _clean(text: str) -> str:
    s = text.strip().replace("’", "'")
    s = _POLITE.sub("", s)
    s = re.sub(r"\s+please$", "", s, flags=re.I)
    return s.rstrip(" .!").strip()


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and s[0] == "“" and s[-1] == "”":
        return s[1:-1]
    return None


_ZH_HOMOPHONES: tuple[tuple[str, str], ...] = (
    ("摆渡", "百度"),
    ("白度", "百度"),
    ("壁影", "必应"),
    ("古歌", "谷歌"),
    ("话图", "画图"),
    ("划图", "画图"),
    ("既是本", "记事本"),
    ("计事本", "记事本"),
    ("计识本", "记事本"),
    ("记事板", "记事本"),
    ("上下滚动", "向下滚动"),
)
_ZH_OPEN_EXACT = ("画图", "画板", "记事本", "计算器", "浏览器", "设置", "资源管理器")

_ZH_POLITE = re.compile(r"^(?:请|帮我|麻烦|给我|我想|我要|能不能|可以)+")
_ZH_COUNTS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_ZH_SHORTCUTS = {
    "复制": "control+c",
    "粘贴": "control+v",
    "全选": "control+a", "切换窗口": "option+tab",
    "新建标签页": "control+t", "打开新标签页": "control+t",
    "恢复标签页": "control+shift+t", "重新打开关闭的标签页": "control+shift+t",
    "聚焦地址栏": "control+l", "刷新页面": "control+r", "刷新": "f5",
    "页内查找": "control+f", "上一页": "pageup", "下一页": "pagedown",
    "回到顶部": "control+home", "回到底部": "control+end",
}
_ZH_NAV_NAMES = {
    "设置": ("设置", "settings"), "settings": ("settings", "设置"),
    "搜索": ("搜索", "search"), "search": ("search", "搜索"),
    "查找": ("查找", "find"), "find": ("find", "查找"),
    "帮助": ("帮助", "help"), "help": ("help", "帮助"),
    "首页": ("首页", "主页", "home"), "home": ("home", "首页", "主页"),
    "返回": ("返回", "back"), "后退": ("后退", "返回", "back"),
    "back": ("back", "返回", "后退"), "forward": ("forward", "前进"),
    "前进": ("前进", "forward"), "刷新": ("刷新", "refresh", "reload"),
    "refresh": ("refresh", "reload", "刷新"), "reload": ("reload", "refresh", "刷新"),
}
_NAV_ROLES = frozenset({"AXButton", "AXTab", "AXMenuItem", "AXMenuButton"})
_ZH_SEARCH = re.compile(
    r"^(?:(?:打开|用|在)?(?:浏览器|谷歌浏览器|edge|chrome)(?:并|去|来|的)?[，,、 ]*)?"
    r"(?:(?:打开|用|在)?(百度|必应|谷歌|google|bing|baidu)(?:并|去|来)?)?"
    r"(?:搜索一下|搜索|搜一下|查一下|查找|查询)[，,、 ]*(.+)$",
    re.I,
)
_EN_SEARCH = re.compile(
    r"^(?:(?:open\s+(?:the\s+)?(?:browser|chrome|edge)\s+(?:and\s+)?)?search(?:\s+for)?)\s+(.+)$",
    re.I,
)
_ZH_PAINT_ADD = re.compile(
    r"^(?:在)?(右上角|右上方|左上角|左上方|右下角|右下方|左下角|左下方|正上方|顶部|上面|上方|正下方|底部|下面|下方|右边|右侧|左边|左侧|中间|旁边)[里上]?"
    r"(?:帮我|给我|请)?(?:再)?(?:加|添|添加|补画|画|绘)(?:一幅|一张|一朵|一只|一个|几只|几滴|几朵|幅|张|朵|只|个)?(.+)$"
)
_ZH_PAINT_STYLE = re.compile(
    r"^(?:用)?(素描|简笔画|线稿|速写|水墨|国画|油画|水彩)(?:风格)?(?:画|绘制|绘)?(?:一幅|一张|一朵|一只|一个|幅|张|朵|只|个)?(.+)$"
)
_ZH_PAINT_SAVE = re.compile(
    r"^(?:把?(?:这幅|当前)?(?:画|画作|图片|作品)?)?保存(?:这幅|当前)?(?:画|画作|图片|作品)?(?:到(桌面|图片|文档))?(?:(?:为|叫|命名为|成)\s*([\w.\-\u4e00-\u9fff]+))?$"
)
_ZH_PAINT = re.compile(
    r"^(?:帮我|给我|请)?(?:再)?(?:精绘|绘制|画|手绘)\s*"
    r"(?:一幅|一张|一朵|一只|一个|幅|张|朵|只|个)?+(.+)$"
)
_EN_PAINT = re.compile(
    r"^(?:(?:open\s+paint\s+(?:and\s+)?)?(?:paint|draw)(?:\s+me)?)\s+(?:a|an|the)?\s*(.+)$",
    re.I,
)
_ZH_OPEN = re.compile(r"^(?:打开|启动|运行)\s*(?:一下|我的|这个|那个)?\s*(.+?)(?:软件|程序|应用|工具|文件夹)?$")
_ZH_TYPE = re.compile(r"^(?:输入(?!框)|键入|打字|写下)\s*(.*)$")
_ZH_SCROLL = re.compile(
    r"^再?(?:向|往)?(上|下)(?:滚|翻|划|滑)(?:动)?"
    r"(?:(?P<count>[一二两三四五六七八九十]|\d{1,2})(?:下|次|行)?|(?P<small>一?点儿?|一些))?$"
)
_ZH_REPEAT = re.compile(r"^(再来一次|再滚一次|继续滚动|再滚一下|再滑一次)|(再(?:滚动?|滑动?|划动?)一?点儿?)$")
_ZH_PAINT_LEAD = re.compile(
    r"^(?:(?:在|用|打开|启动)\s*(?:一下|我的)?\s*)?(?:windows\s*)?(?:画图|画板)"
    r"(?:软件|程序|工具)?(?:界面)?(?:里面|里|中|上|内)?[，,、。:：\s]*"
    r"(?:(?:然后|接着|并|再|去|来|帮我|给我|请)[，,、。\s]*)*",
    re.I,
)
_ZH_PAINT_MODE = re.compile(
    r"^(?:请|帮我|给我)?用?(直接运笔|自由运笔|多轮运笔|不用模板|不生图|不要参考图|不用参考图|参考图|几何模板)[，,、。\s]*"
)
_ZH_CALC = re.compile(
    r"^(?:(?:打开|启动|用|使用)?(?:一下|我的)?计算器(?:软件|程序|工具)?[，,、\s]*(?:然后|并|帮我|给我|来|去)?)?"
    r"(?:帮我|给我|请)?(?:再|接着)?(?:计算一下|计算|算一下|算一算|算下|算)[，,、\s]*"
    r"(.+?)(?:等于多少|等于几|是多少|等于)?(?:[，,、\s]*(?:用|使用)计算器(?:算|计算)?)?$"
)
_EN_CALC = re.compile(
    r"^(?:(?:open\s+(?:the\s+)?calculator\s*(?:and\s+)?)?(?:calculate|compute|eval)\s+)([0-9+\-*/×÷xX().\s]+)$",
    re.I,
)
_ZH_NOTEPAD_WRITE = re.compile(
    r"^(?:打开|启动|用)(?:一下|我的)?记事本(?:软件|程序)?[，,、\s]*(?:请|并|帮我|给我|去|来)*(?:一下)?"
    r"(?:新建(?:一个)?(?:文档|文件|标签页?|空白页?)?(?:并|来|去)?)?"
    r"(?:记一下|记录一下|记录|写一下|写下|输入|写|记)\s*(.*)$"
)


def _normalize_math_expr(raw: str) -> str | None:
    s = re.sub(r"\s+", "", raw)
    if len(s) > 128 or re.search(r"\d\s+\d", raw):
        return None
    # Do not merge separate numbers, e.g. a list or a thousands separator.
    s = re.sub(r"(?<=[0-9）)])[，,、](?=加|减|乘|除|[+*/×÷-])", "", s)
    s = re.sub(r"[左前开][括扩]号", "(", s)
    s = re.sub(r"[右后闭][括扩]号", ")", s)
    # Spoken “乘以个括号五加二” scopes the final sum only.
    s = re.sub(r"((?:乘以?|除以?|[×÷*/]))(?:一?个)?[括扩]号(\d+(?:[加减+-]\d+)+)$", r"\1(\2)", s)
    for a, b in (
        ("乘以", "*"), ("乘", "*"), ("×", "*"), ("✕", "*"), ("＊", "*"), ("x", "*"), ("X", "*"),
        ("除以", "/"), ("除", "/"), ("÷", "/"), ("／", "/"),
        ("加上", "+"), ("加", "+"), ("＋", "+"),
        ("减去", "-"), ("减", "-"), ("－", "-"), ("—", "-"),
        ("（", "("), ("）", ")"), ("点", "."),
    ):
        s = s.replace(a, b)
    s = re.sub(r"\s+", "", s)
    if not s or len(s) > 48 or not re.fullmatch(r"[0-9+\-*/().]+", s):
        return None
    if not any(op in s for op in "+-*/"):
        return None
    return s


def _safe_eval_math(expr: str) -> float | None:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def _ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            v = _ev(node.operand)
            return v if isinstance(node.op, ast.UAdd) else -v
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            lv, rv = _ev(node.left), _ev(node.right)
            if isinstance(node.op, ast.Add):
                return lv + rv
            if isinstance(node.op, ast.Sub):
                return lv - rv
            if isinstance(node.op, ast.Mult):
                return lv * rv
            if abs(rv) < 1e-12:
                raise ZeroDivisionError
            return lv / rv
        raise ValueError("unsupported math node")

    try:
        val = _ev(tree)
        return val if math.isfinite(val) else None
    except Exception:
        return None


def _calc_batch_intent(raw_expr: str) -> Intent | None:
    expr = _normalize_math_expr(raw_expr)
    if not expr:
        return None
    val = _safe_eval_math(expr)
    if val is None:
        return None
    ans_str = str(int(round(val))) if abs(val - round(val)) < 1e-9 else f"{val:.6g}"
    need_sci = "(" in expr or (any(c in expr for c in "+-") and any(c in expr for c in "*/"))
    lines = ['open "计算器"', "wait 550"]
    if need_sci:
        lines.append("press alt+2")
        lines.append("wait 120")
    lines.append("press escape")
    lines.append("type " + quote(expr))
    lines.append("press return")
    lines.append("say " + quote(f"{expr.replace('*', '×').replace('/', '÷')} 等于 {ans_str}"))
    return Intent("batch", text=expr, lines=tuple(lines), utility="calculator")


def calculation(text: str) -> Intent | None:
    if not text or len(text) > 200:
        return None
    phrase = _ZH_POLITE.sub("", text.strip()).rstrip("。！! ")
    m = _ZH_CALC.fullmatch(phrase)
    if m:
        return _calc_batch_intent(m[1])
    if re.match(r"^\d+\s*(?:乘|除|[×÷])", phrase) and re.search(r"[括扩]号", phrase):
        return _calc_batch_intent(phrase)
    return None


def windows_utility(text: str) -> Intent | None:
    """Local operations negotiated by compatible Windows clients only."""
    phrase = _ZH_POLITE.sub("", text.strip()).strip().rstrip("。！! ")
    if re.fullmatch(r"(?:查看|打开|看一下|看看|显示)(?:一下)?任务管理器(?:中|里面|里)?的?进程(?:列表|页|选项卡)?", phrase):
        return Intent("batch", lines=('open "任务管理器"',), utility="processes")
    if phrase == "关闭刚才搜索的Everything窗口":
        return Intent("batch", lines=("press alt+f4",), utility="close_previous")
    if phrase.startswith("在Everything中换成"):
        term = phrase.removeprefix("在Everything中换成").strip()
        if term and len(term) <= 256 and term.isprintable() and not re.search(
                r"然后|接着|再打开|并打开|并删除|回车|[，,；;。]", term):
            return Intent("batch", text=term, lines=("type " + quote(term),), utility="replace_search")
        return None
    if re.fullmatch(r"(?:关闭|关掉)\s*everything(?:窗口)?", phrase, re.I):
        return Intent("batch", lines=("press alt+f4",), utility="close_search")
    m = re.fullmatch(r"(?:打开|用|使用|在|启动)?\s*everything(?:里|中)?[，,、\s]*(?:帮我|给我|然后)?"
                     r"(?:搜索|搜|查找|查)(?:一下)?[，,、：:\s]*(.+)", phrase, re.I)
    if m and len(m[1]) <= 256 and m[1].isprintable() and not re.search(
            r"然后|接着|再打开|并打开|并删除|回车|[，,；;。]", m[1]):
        return Intent("batch", text=m[1], lines=('open "Everything"', 'type ' + quote(m[1])),
                      utility="file_search")
    return None


def _search_url(query: str, engine: str = "") -> str:
    q = urllib.parse.quote_plus(query.strip())
    eng = (engine or "").lower()
    if eng in ("百度", "baidu"):
        return f"https://www.baidu.com/s?wd={q}"
    if eng in ("谷歌", "google"):
        return f"https://www.google.com/search?q={q}"
    return f"https://www.bing.com/search?q={q}"


def shortcut(text: str) -> Intent | None:
    """An explicit whole-phrase Windows shortcut; questions, negatives and tasks return None."""
    if sys.platform != "win32" or not isinstance(text, str) or len(text) > 40:
        return None
    s = text.strip().rstrip(" .。!！").strip()
    s = re.sub(r"^(?:请|帮我|麻烦|给我)+", "", s).strip()
    candidate = re.sub(r"(?:一下|吧)$", "", s).strip()
    if candidate not in _ZH_SHORTCUTS:
        return None
    keys = parse_combo(_ZH_SHORTCUTS[candidate])
    return Intent("press", keys=tuple(keys)) if keys else None


def navigation_names(text: str) -> tuple[str, ...] | None:
    """Only allowlisted navigation phrases benefit from waiting for UIA."""
    if not isinstance(text, str) or len(text) > 40:
        return None
    s = re.sub(r"^(?:请|帮我|麻烦)+", "", text.strip()).rstrip("。！! .").strip()
    m = re.fullmatch(r"(?:(?:请|帮我|麻烦)?(?:点击|单击|点一下|点开))\s*([\w\u4e00-\u9fff]+?)\s*(?:按钮|标签页?|菜单项?)?", s, re.I)
    if not m or (m.group(1) in {"一下", "一点", "开"}):
        return None
    return _ZH_NAV_NAMES.get(m.group(1).casefold())


def navigation(text: str, table) -> int | None:
    """A unique, enabled visible local control explicitly requested by name."""
    names = navigation_names(text)
    if not names or table.truncated:
        return None
    matches = [n for n, el in table.elements.items()
               if el.get("enabled") is not False and el.get("role") in _NAV_ROLES
               and isinstance(el.get("title"), str) and el["title"].strip().casefold() in names]
    return matches[0] if len(matches) == 1 else None


# Focused dictation never launches, submits, or replays a previous task. The
# wording decides whether the text is literal and whether it needs confirmation.
_EDIT_PREFIX = re.compile(
    r"^(?P<conditional>如果|假如|要是)?(?:我让你|让你|请你|请|麻烦|帮我|给我|我)?\s*+"
    r"(?:(?:在|对着|往)?\s*+(?:(?:我的?|现在|目前|当前|这个|这一|这|这里|的)\s*+){0,10}"
    r"(?P<app>codex|chat\s*+gpt|gpt|antigravity|deepseek(?:\s*+harness)?)?\s*+"
    r"(?:的)?(?:页面|网页|页|界面|见面|窗口|输入框|文本框|框)?(?:上|里|中|内)?\s*+"
    r"(?:(?:的)?(?:输入框|文本框|框)(?:里|中|内)?\s*+)?(?:[，,、]\s*+)?)?"
    r"(?:直接|帮我|给我)?(?:输入(?!框)|键入|打字|写下)\s*+(?P<rest>.*)$", re.I,
)


def focused_edit(text: str) -> Intent | None:
    """Recognize focused dictation. Empty bodies are previews, never submissions."""
    if not isinstance(text, str) or len(text) > MAX_TYPE_CHARS + 80:
        return None
    raw = text.strip()
    if not raw.isprintable():
        return None
    if re.fullmatch(r"(?:请|帮我)?(?:按下|按一下|按|敲)?回车(?:键)?[。.!！]?", raw):
        return Intent("press", keys=("return",), editor="current", check_edit=True)
    m = _EDIT_PREFIX.fullmatch(raw)
    if not m:
        return None
    rest = m["rest"]
    # A delimiter starts literal dictation, including any polite words or app names.
    rest = re.sub(r"^(?:一段[话画]|一段文字|一句话|这段话|一下)(?=[，,、。.:：\s]|$)", "", rest)
    if m["conditional"] and rest and not re.match(r"^\s*[，,、。.:：]", rest):
        return None
    body = re.sub(r"^\s*[，,、。.:：]?\s*", "", rest)
    if len(body) > MAX_TYPE_CHARS:
        return None
    app = (m["app"] or "").casefold()
    if app.startswith("deepseek"):
        target = "deepseek"
    elif app == "antigravity":
        target = "antigravity"
    else:
        target = "chatgpt" if app else "current"
    return Intent("type", text=body, editor=target, check_edit=bool(m["conditional"]))


def short_dictation(text: str) -> bool:
    """Only a complete, literal, short edit may shorten the silence window."""
    intent = focused_edit(text)
    if not intent or intent.kind != "type" or intent.check_edit or intent.editor != "current":
        return False
    body = intent.text.strip()
    if not body.endswith(("。", ".", "！", "!", "？", "?")):
        return False
    body = body.rstrip("。.!！?？ ").strip()
    return (4 <= len(body) <= 28 and sum(c.isalnum() for c in body) >= 4
            and not re.search(r"[,，、:：；;…]|然后|接着|并且|再把|发给|提交|发送|回车|不要|取消|等等|不对", body)
            and not body.endswith(("的", "和", "或", "但是", "因为", "所以", "如果", "还有", "跟", "以及",
                                   "在", "到", "把", "为", "是", "叫", "说", "给", "一个", "一下", "输入")))


_ZH_TASKY = re.compile(r"[,，、；;！？!?]|然后|并且|接着|再去|顺便|写下|记一下|记录|画一|画个|输入|点击|搜索|查找|发送|删除|保存")


def _is_simple_zh_open_target(name: str) -> bool:
    if not name or len(name) > 16 or _ZH_TASKY.search(name):
        return False
    if sys.platform == "win32":
        from .act.win_open import resolve_target

        return resolve_target(name) is not None
    return len(name) <= 10


def app_clarification(text: str) -> str:
    """Keep an uncertain short app name away from both direct launch and planning."""
    if sys.platform != "win32":
        return ""
    phrase = _ZH_POLITE.sub("", text.strip()).strip().rstrip("。！.!")
    if not phrase.startswith(("打开", "启动", "运行")):
        return ""
    target = _ZH_OPEN.fullmatch(phrase)
    if not target or len(target[1]) > 24 or _ZH_TASKY.search(target[1]) or match(text):
        return ""
    from .act.win_open import unresolved_hint
    return unresolved_hint(target[1].strip())


def _match_zh(text: str) -> Intent | None:
    from .audio.notepad import repair_app_prefix
    from .audio.voice_commands import repair_spoken_command

    s = _ZH_POLITE.sub("", text.strip()).strip()
    s = repair_app_prefix(re.sub(r"^开一下", "打开", s))
    s = repair_spoken_command(s)
    # Match the command first. Never apply app-name corrections to dictated text.
    m = _ZH_NOTEPAD_WRITE.match(s)
    if m:
        body = m[1].lstrip("，,、。:： ").rstrip("。！？.!?").strip()
        if not body or len(body) > MAX_TYPE_CHARS:
            return None
        return Intent("batch", text=body, lines=(
            'open "记事本"', "wait 220", "press control+n", "wait 280",
            "type " + quote(body), 'say "已新建记事本并记下"',
        ))
    if _ZH_TYPE.match(s):
        edit = focused_edit(s)
        return Intent("type", text=edit.text) if edit and edit.text else None
    if s.endswith(("?", "？", "吗", "吗。")):
        return None
    action = shortcut(text)
    if action:
        return action
    s = s.rstrip("。！？.!?").strip()
    for wrong, right in _ZH_HOMOPHONES:
        s = s.replace(wrong, right)
    if not s:
        return None

    if calc_intent := calculation(s):
        return calc_intent

    m = _ZH_SEARCH.match(s)
    if m:
        engine = m.group(1) or ""
        query = m.group(2).strip(" ：:")
        if query:
            return Intent("open", text=_search_url(query, engine))

    # Continuous canvas voice controls (undo, redo, clear canvas, save artwork, incremental region add)
    if re.fullmatch(r"(?:撤销|撤消|撤回)(?:上一步|刚才那一步|刚才那步|一步|一下)?", s):
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "z"))
    if re.fullmatch(r"(?:重做|恢复上一步|恢复刚才那步|取消撤销)(?:一下)?", s):
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "y"))
    if re.fullmatch(r"(?:清空|清除|全部清除)(?:画布|画板|画面)?", s) and s not in ("清空", "清除"):
        return Intent("batch", text="清空画布", lines=("press control+a", "wait 60", "press forwarddelete", "wait 60", "press escape"))

    m = _ZH_PAINT_SAVE.match(s)
    if m and (m.group(1) or m.group(2) or "画" in s or "作品" in s):
        from pathlib import Path

        where = m.group(1) or "桌面"
        fname = (m.group(2) or f"freefall_art_{int(__import__('time').time()) % 10000}.png").strip()
        if "." not in fname:
            fname += ".png"
        sub = {"桌面": "Desktop", "图片": "Pictures", "文档": "Documents"}.get(where, "Desktop")
        full_path = str(Path.home() / sub / fname)
        return Intent(
            "batch",
            text=full_path,
            lines=(
                "press control+s",
                "wait 650",
                "type " + quote(full_path),
                "wait 120",
                "press return",
                "say " + quote(f"已保存到{where}，文件名 {fname}"),
            ),
        )

    # Ignore trailing invisible separators pasted with an art brief.
    art_text = s.rstrip("\u200b\u200c\u200d\u2060\u2063\ufeff").strip()
    if "画" in art_text or "绘" in art_text:
        s = art_text
    # Keep detailed art direction on the same path as a short voice command.
    s = re.sub(r"^(?:那你|你)?(?:请|帮我|给我)?用\s*freefall\s*(?=(?:帮我|给我|请)?(?:在画图|画|绘|手绘|直接运笔|自由运笔|多轮运笔|自主绘画|用参考图|不生图|不用模板|用几何模板))", "", s, flags=re.I)
    lead = _ZH_PAINT_LEAD.match(s)
    has_art_prefix = bool(lead and lead.end() < len(s))
    if lead:
        if has_art_prefix:
            s = s[lead.end():]
        elif s in ("画图", "画板"):
            return Intent("open", text=s)
        elif not _ZH_OPEN.fullmatch(s):
            return None
    if re.search(r"(?:然后|接着|顺便|并且|再|并|画完|画好|[，,、。；;])\s*(?:后|以后|之后)?"
                 r"(?:帮我|给我|自动|再)?(?:保存|另存|打开|发送|上传|分享|关闭|复制|删除|点击|撤销|撤回|重做|清空)", s):
        return None
    s = re.sub(r"^((?:帮我|给我|请)?)自主绘画[，, ]*(?:画)?", r"\1自由运笔画", s)
    prefix = ""
    route = _ZH_PAINT_MODE.match(s)
    if route:
        prefix = {"参考图": "reference:", "几何模板": "geometry:"}.get(route[1], "direct:")
        s = s[route.end():]
    m = _ZH_PAINT_ADD.match(s)
    if m:
        reg_kw, sub = m.group(1).strip(), m.group(2).strip()
        if sub and len(sub) >= 1 and len(sub) <= MAX_PAINT_CHARS:
            return Intent("paint", text=f"{prefix}add:{reg_kw}:{sub}")

    m = _ZH_PAINT_STYLE.match(s)
    if m:
        st_kw, sub = m.group(1).strip(), m.group(2).strip()
        if sub and len(sub) >= 1 and len(sub) <= MAX_PAINT_CHARS:
            return Intent("paint", text=f"{prefix}{st_kw}{sub}")

    m = _ZH_PAINT.match(s)
    if m:
        subject = m.group(1).strip()
        if subject and len(subject) <= MAX_PAINT_CHARS and (len(subject) >= 2 or subject not in ("图", "板", "面", "布", "画")):
            return Intent("paint", text=prefix + subject)

    # A qualifier belongs to the drawing request. Never execute its tail as
    # an unrelated command on whichever window happens to be focused.
    if route or has_art_prefix:
        return None

    m = _ZH_OPEN.match(s)
    if m:
        name = m[1].strip()
        return Intent("open", text=name) if _is_simple_zh_open_target(name) else None
    if s in _ZH_OPEN_EXACT:
        return Intent("open", text=s)

    m = _ZH_SCROLL.match(s)
    if m:
        sign = 1 if m.group(1) == "下" else -1
        count = m.group("count")
        notches = 1 if m["small"] else DEFAULT_NOTCHES
        if count:
            notches = _ZH_COUNTS[count] if count in _ZH_COUNTS else int(count)
        notches = max(1, min(MAX_NOTCHES, notches))
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    if s in ("放大", "放大一点"):
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "="))
    if s in ("缩小", "缩小一点"):
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "-"))
    if s in ("下一个标签页", "下个标签页", "切换下一个标签"):
        return Intent("press", keys=("control", "tab"))
    if s in ("上一个标签页", "上个标签页", "切换上一个标签"):
        return Intent("press", keys=("control", "shift", "tab"))
    if s in ("点击", "单击", "点一下"):
        return Intent("click", button="left", count=1)
    if s in ("双击", "点两下"):
        return Intent("click", button="left", count=2)
    if s in ("右键", "右击", "右键点击"):
        return Intent("click", button="right", count=1)
    return None


def resume_paint(text: str) -> bool:
    """Only used when a specific painting is waiting at the save prompt."""
    phrase = re.sub(r"[\s，,、。！!.\u200b-\u200d\u2063\u2060]", "", text)
    return bool(re.fullmatch(
        r"(?:(?:我)?(?:已经|已)?(?:把)?(?:那张图|这张图|图片|画作|图)?"
        r"(?:保存|存|保证|处理)(?:好|完)?(?:了|啦)?)?"
        r"(?:那你|你|请你|请|帮我)?(?:可以)?(?:接着继续|继续|接着)"
        r"(?:画(?:图|画)?|绘画|画完|完成)?(?:刚才的(?:画|任务|绘画))?(?:吧|啊|呀|了)?",
        phrase))


def match(text: str, *, last_scroll: tuple[float, int, int] | None = None, now: float | None = None) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    zh = _match_zh(text)
    if zh is not None:
        return zh
    s = _clean(text)
    if not s:
        return None
    m_en_calc = _EN_CALC.match(s)
    if m_en_calc:
        calc_intent = _calc_batch_intent(m_en_calc.group(1))
        if calc_intent is not None:
            return calc_intent
    m_en_search = _EN_SEARCH.match(s)
    if m_en_search:
        query = m_en_search.group(1).strip()
        if query:
            return Intent("open", text=_search_url(query))
    m_en_paint = _EN_PAINT.match(s)
    if m_en_paint:
        subject = m_en_paint.group(1).strip()
        if subject and len(subject) <= MAX_PAINT_CHARS and not re.search(r"\b(?:then|and) (?:save|share|send|open|upload)\b", subject, re.I):
            return Intent("paint", text=subject)
    low = s.lower()
    verb, _, rest = s.partition(" ")
    verb = verb.lower()
    rest = rest.strip()

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s+(app|application)$", "", name, flags=re.I).strip()
        name = re.sub(r"\s+folder$", "", name, flags=re.I).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "=") if m.group(1) == "in" else (mod, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s+(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        word = m.group(1).replace("-", "").replace(" ", "")
        if word == "doubleclick":
            return Intent("click", count=2)
        if word == "rightclick":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low) or _ZH_REPEAT.fullmatch(low.rstrip("。！"))
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "scroll":
        return [f"scroll {x} {y} {intent.dx} {intent.dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        return ["open " + quote(intent.text)]
    if k == "paint":
        return ["paint " + quote(intent.text)]
    if k == "batch":
        return list(intent.lines)
    if k == "click":
        if pointer is None:
            raise InstantError("Point at what to click, then hold the talk keys and say “click”: "
                               "the pointer is not over the screen Freefall sees.")
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)
