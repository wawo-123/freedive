"""Built-in post-ASR correction for explicit desktop commands.

This is a self-contained port of the useful, conservative parts of the
Skydive-CUA corrector: high-confidence Chinese/English homophones for common
Windows apps, a small set of English app-name patterns, and pinyin repair for
short navigation commands. It never imports an external package or touches
dictation payloads, quoted text, URLs, or ordinary questions.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from functools import lru_cache
import re
from typing import Sequence

# High-precision spoken Chinese slips -> canonical desktop terms. Only applied
# to command-like text (see _COMMAND_HINT); literal/dictation text is skipped
# before any replacement runs.
_HOMOPHONE_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    # Engineering / developer apps (common ZH+EN code-switching slips)
    ("维瓦多", "Vivado"),
    ("微瓦多", "Vivado"),
    ("伟瓦多", "Vivado"),
    ("唯瓦多", "Vivado"),
    ("维华多", "Vivado"),
    ("微华多", "Vivado"),
    ("未瓦多", "Vivado"),
    ("威瓦多", "Vivado"),
    ("维瓦度", "Vivado"),
    ("维瓦杜", "Vivado"),
    ("威提斯", "Vitis"),
    ("维蒂斯", "Vitis"),
    ("微蒂斯", "Vitis"),
    ("麦特拉布", "MATLAB"),
    ("马特拉布", "MATLAB"),
    ("卖特拉布", "MATLAB"),
    ("迈特拉布", "MATLAB"),
    ("麦特莱布", "MATLAB"),
    ("阿尔提姆", "Altium"),
    ("奥提姆", "Altium"),
    ("威斯扣德", "VS Code"),
    ("微斯扣德", "VS Code"),
    ("派查姆", "PyCharm"),
    ("拍查姆", "PyCharm"),
    ("吉特哈布", "GitHub"),
    ("给特哈布", "GitHub"),
    ("斯蒂姆", "Steam"),
    ("史蒂姆", "Steam"),
    ("布伦德", "Blender"),
    # Browsers, sites and page controls
    ("谷歌浏览起", "谷歌浏览器"),
    ("孤哥浏览器", "谷歌浏览器"),
    ("古歌浏览器", "谷歌浏览器"),
    ("古哥浏览器", "谷歌浏览器"),
    ("骨哥浏览器", "谷歌浏览器"),
    ("谷哥浏览器", "谷歌浏览器"),
    ("谷歌流览器", "谷歌浏览器"),
    ("谷歌游览器", "谷歌浏览器"),
    ("克罗姆", "Chrome"),
    ("逛b站", "打开B站"),
    ("打开比站", "打开B站"),
    ("打开逼站", "打开B站"),
    ("打开必站", "打开B站"),
    ("打开币站", "打开B站"),
    ("打开笔站", "打开B站"),
    ("打开闭站", "打开B站"),
    ("打开壁站", "打开B站"),
    ("打开地站", "打开B站"),
    ("打开哔哩哔哩", "打开B站"),
    ("开打开", "打开"),
    ("关闭当前页没", "关闭当前页面"),
    ("当前页没", "当前页面"),
    ("B哔哩", "B站"),
    ("b哔哩", "B站"),
    ("B哩哔哩", "B站"),
    ("b哩哔哩", "B站"),
    ("哔哔哩", "B站"),
    ("比哔哩", "B站"),
    ("哔哩哔哩", "B站"),
    # System and daily Chinese apps
    ("计蒜器", "计算器"),
    ("计算气", "计算器"),
    ("计算起", "计算器"),
    ("基算器", "计算器"),
    ("及算器", "计算器"),
    ("资本器", "计算器"),
    ("机算器", "计算器"),
    ("记算器", "计算器"),
    ("计算及", "计算器"),
    ("鸡算器", "计算器"),
    ("计事本", "记事本"),
    ("计势本", "记事本"),
    ("计示本", "记事本"),
    ("计识本", "记事本"),
    ("济世本", "记事本"),
    ("计示,本", "记事本"),
    ("计示，本", "记事本"),
    ("纪事本", "记事本"),
    ("既事本", "记事本"),
    ("技事本", "记事本"),
    ("解事本", "记事本"),
    ("记事本儿", "记事本"),
    ("计时的", "记事本"),
    ("记时的", "记事本"),
    ("计时本", "记事本"),
    ("计事的", "记事本"),
    ("几事本", "记事本"),
    ("威信", "微信"),
    ("微辛", "微信"),
    ("微心", "微信"),
    ("微新", "微信"),
    ("鹏友圈", "朋友圈"),
    ("视屏号", "视频号"),
    ("文件传输入助手", "文件传输助手"),
    ("建映", "剪映"),
    ("剪硬", "剪映"),
    ("剪印", "剪映"),
    ("建硬", "剪映"),
    ("剪笔画", "简笔画"),
    ("毕竟搜索", "必应搜索"),
    ("花图", "画图"),
    ("画土", "画图"),
    ("斗包", "豆包"),
    ("逗包", "豆包"),
    ("网抑云", "网易云音乐"),
    ("进城管理器", "进程管理器"),
    ("进程管里器", "进程管理器"),
    ("晋城管理器", "进程管理器"),
    ("人务管理器", "任务管理器"),
    ("任务管里器", "任务管理器"),
    ("任物管理器", "任务管理器"),
    ("资源管里器", "资源管理器"),
    ("置源管理器", "资源管理器"),
    ("控制面版", "控制面板"),
    ("空制面板", "控制面板"),
    ("设备管里器", "设备管理器"),
    ("截涂工具", "截图工具"),
    ("接图工具", "截图工具"),
    ("打开键贴板", "打开剪贴板"),
    ("打开紧贴板", "打开剪贴板"),
    ("键贴板", "剪贴板"),
    ("紧贴板", "剪贴板"),
    ("简贴板", "剪贴板"),
    ("聚焦地址蓝", "聚焦地址栏"),
    ("望仪云音乐", "网易云音乐"),
    ("反中立", "反重力"),
    ("惊动", "京东"),
    ("五角形", "五角星"),
    ("保随一下", "保存一下"),
    ("夜内查找", "页内查找"),
    ("索平", "锁屏"),
    ("又分屏", "右分屏"),
    ("接评", "截屏"),
    ("追效花闯扣", "最小化窗口"),
    ("追小花闯扣", "最小化窗口"),
    ("切换闯扣", "切换窗口"),
    ("锁片", "锁屏"),
    ("新界标签页", "新建标签页"),
    ("回到第一步", "回到底部"),
    # Spoken math operators
    ("成以", "乘以"),
    ("城以", "乘以"),
    ("除于", "除以"),
    ("乘于", "乘以"),
    ("加商", "加上"),
)

# English app names used for phonetic matching after an explicit launch verb.
CANONICAL_ENGLISH_TERMS: tuple[str, ...] = (
    "Vivado", "Vitis", "MATLAB", "Altium Designer", "DeepSeek", "ChatGPT", "Claude",
    "Gemini", "Perplexity", "Chrome", "Edge", "Firefox", "VS Code", "PyCharm",
    "GitHub", "Steam", "WeGame", "Blender", "Skydive", "Freefall", "Antigravity",
    "Cursor", "Codex", "Docker", "Python", "PowerShell", "Notion", "Figma",
    "Discord", "Telegram", "Spotify", "YouTube", "Bilibili", "Photoshop",
    "Premiere", "OBS", "Trae CN", "Qianwen", "Grok", "Claude Code",
)

# Regex slips around English names; ASCII boundaries are used because CJK
# characters count as word characters in Python's `\b`.
_REGEX_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<![A-Za-z])(?:viva\s*do|vibado|vivato|vivido|vivad|vi\s*vado|wwado|wawado|wivado|vavado)(?![A-Za-z])", re.I), "Vivado"),
    (re.compile(r"(?<![A-Za-z])(?:deep\s*sick|deep\s*seek|dip\s*seek|deep\s*sec|deepsick)(?![A-Za-z])", re.I), "DeepSeek"),
    (re.compile(r"(?<![A-Za-z])(?:mat\s*lab|mlab|madlab|madlap|mat\s*lap)(?![A-Za-z])", re.I), "MATLAB"),
    (re.compile(r"(?<![A-Za-z])(?:crome|chrom|chorme|krome)(?![A-Za-z])", re.I), "Chrome"),
    (re.compile(r"(?<![A-Za-z])(?:vs\s*code|vscode)(?![A-Za-z])", re.I), "VS Code"),
    (re.compile(r"(?<![A-Za-z])git\s*hub(?![A-Za-z])", re.I), "GitHub"),
    (re.compile(r"(?<![A-Za-z])sky\s*dive(?![A-Za-z])", re.I), "Skydive"),
    (re.compile(r"(?<![A-Za-z])free\s*dive(?![A-Za-z])", re.I), "Freedive"),
    (re.compile(r"(?<![A-Za-z])anti\s*gravity(?![A-Za-z])", re.I), "Antigravity"),
    (re.compile(r"(?<![A-Za-z])we\s*chat(?![A-Za-z])", re.I), "微信"),
    # Screen-annotation ASR slip (Doubao sometimes hears 圈出 as 卷出, 应付金额 as 应用经, 高亮出 as 高粱初)
    (re.compile(r"卷出(?=.{0,6}(?:红|蓝|绿|黄|黑|白|橙|紫|这|那|警告|按钮|提示|区域|数字|价格|金额|图标|错误|报错|搜索|输入框|卡片|文字|位置))"), "圈出"),
    (re.compile(r"高粱[初出](?=.{0,8}(?:红|蓝|绿|黄|这|那|终端|报错|错误|代码|文字|行|区域|按钮|提示|标题))"), "高亮出"),
    (re.compile(r"(?<=报错)那一[情型]|(?<=错误)那一[情型]|(?<=代码)那一[情型]"), "那一行"),
    (re.compile(r"(?<=里的)应用经|(?<=页面)应用经|应负金额|应付款额"), "应付金额"),
)

# Text that carries literal speech/dictation or is quoted must stay verbatim.
_LITERAL = re.compile(
    r"输入(?!框)|键入|打字|听写|记下|记录|写下|写上|翻译|发给|告诉|改成|替换|"
    r"[「“『\"《]|://"
)

# Corrections only run when the utterance looks like an explicit desktop command.
_COMMAND_HINT = re.compile(
    r"打开|启动|运行|切换到|切到|切换|进入|关闭|关掉|关了|退出|回到|返回|往上|往下|向上|向下|"
    r"用|全屏|清空|最小化|最大化|暂停|继续|快进|快退|点赞|收藏|弹幕|评论|"
    r"浏览器|搜索|查询|查找|计算|音量|静音|截图|截屏|画图|记事本|计算器|"
    r"圈出|卷出|高亮|高粱初|高粱出|标注|标记|"
    r"脚本|代码|工程|项目|编辑器|IDE"
)

_LAUNCH_SPAN = re.compile(
    r"(?P<prefix>(?:打开|启动|运行|切换到|切到|进入)\s*)"
    r"(?P<span>[A-Za-z][A-Za-z0-9\s\-]{3,26}[A-Za-z0-9])"
    r"(?=$|[，,。.!！?？、;；\s])"
)
_BROWSER_SPAN = re.compile(
    r"(?P<prefix>(?:在|用)\s*)"
    r"(?P<span>[A-Za-z][A-Za-z0-9\-]{3,26}[A-Za-z0-9])"
    r"(?P<suffix>\s*(?:里|中|上|浏览器))"
)

_TAG = re.compile(r"<\|[^|]+\|>")
_MATH_SPACING = re.compile(r"(\d)\s*([＋\+－\-×\*÷/加减乘除])\s*(\d)")


def phonetic_key(text: str) -> str:
    """Collapse common English spelling/pronunciation differences."""
    s = re.sub(r"[^a-z0-9]", "", (text or "").lower())
    if not s:
        return ""
    s = s.replace("ph", "f").replace("ck", "k").replace("qu", "kw")
    s = s.replace("ee", "i").replace("ea", "i").replace("oo", "u")
    s = s.replace("w", "v").replace("c", "k").replace("y", "i").replace("z", "s")
    out: list[str] = []
    for ch in s:
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def fuzzy_match_english_term(
    span: str,
    candidates: Sequence[str] = CANONICAL_ENGLISH_TERMS,
    *,
    min_ratio: float = 0.84,
) -> str | None:
    """Match a noisy English span to a known app name with a high threshold."""
    raw = (span or "").strip()
    if len(raw) < 5:
        return None
    low = raw.lower()
    pk = phonetic_key(raw)
    if len(pk) < 4:
        return None
    best_term: str | None = None
    best_score = 0.0
    for term in candidates:
        t_clean = str(term).strip()
        if not t_clean or not t_clean.isascii() or len(t_clean) < 4:
            continue
        t_low = t_clean.lower()
        if low == t_low:
            return t_clean
        tpk = phonetic_key(t_clean)
        if not tpk:
            continue
        if pk == tpk:
            return t_clean
        r_ph = SequenceMatcher(None, pk, tpk).ratio()
        r_raw = SequenceMatcher(None, low.replace(" ", ""), t_low.replace(" ", "")).ratio()
        first_bonus = 0.06 if pk[0] == tpk[0] else 0.0
        score = max(r_ph, r_raw) + first_bonus
        if score > best_score:
            best_score, best_term = score, t_clean
    return best_term if best_term is not None and best_score >= min_ratio else None


# Short navigation commands whose homophone garbling is common in ASR.
_PINYIN_SHORT_COMMANDS: dict[str, str] = {
    "wangshangla": "往上拉", "wangshanglai": "往上拉", "wangshangle": "往上拉",
    "wangshanghua": "往上滑", "wangshangfan": "往上翻",
    "wangshanggundong": "向上滚动", "xiangshanggundong": "向上滚动",
    "wangxiala": "往下拉", "wangxialai": "往下拉", "wangxiale": "往下拉",
    "wangxiahua": "往下滑", "wangxiafan": "往下翻",
    "wangxiagundong": "向下滚动", "xiangxiagundong": "向下滚动",
    "tuichuquanping": "退出全屏", "tuiquanping": "退出全屏",
    "tuichuquanpin": "退出全屏", "tuiququanping": "退出全屏",
    "quanpingbofang": "全屏播放", "wangyequanping": "网页全屏",
    "guanbidanmu": "关闭弹幕", "guandanmu": "关闭弹幕",
    "dakaidanmu": "打开弹幕", "kaidanmu": "打开弹幕",
    "yijiansanlian": "一键三连", "kanpinglun": "看评论区", "kanpinglunqu": "看评论区",
    "dakaipinglun": "看评论区", "dakaipinglunqu": "看评论区", "ladaopinglun": "看评论区",
    "qingkongshurukuang": "清空输入框", "xingkongshurukuang": "清空输入框",
    "guanbidangqianyemian": "关闭当前页面", "guanbizhegeyemian": "关闭当前页面",
    "guanbibiaoqianye": "关闭标签页", "zuixiaohuayemian": "最小化",
    "zuixiaohuachuangkou": "最小化", "suoxiaochuangkou": "最小化",
    "zuidahuachuangkou": "最大化", "dakaipengyouquan": "打开朋友圈",
    "dakaishipinhao": "打开视频号", "dakaisouyisou": "打开搜一搜",
    "dianjisouyisou": "打开搜一搜", "dakaitongxunlu": "打开通讯录",
    "dakaishoucang": "打开收藏", "dakaifaxian": "打开发现",
    "dakaiwenjianchuanshuzhushou": "打开文件传输助手",
    "huidaodingbu": "回到顶部", "ladaozuishangmian": "回到顶部",
    "gundongdaozuishangbian": "回到顶部", "huidaodibu": "滑到底部",
    "huadaodibu": "滑到底部", "ladaozuixiabian": "滑到底部",
    "huidaozhuomian": "回到桌面", "fanhui": "返回", "fanhuishangyiye": "返回上一页",
    "caohui": "返回", "zantingbofang": "暂停播放", "jixubofang": "继续播放",
    "zanting": "暂停", "kuaijinshimiao": "快进十秒", "kuaituishimiao": "快退十秒",
    "dianzan": "点赞", "qingkong": "清空", "pengyouquan": "朋友圈",
    "shipinhao": "视频号", "souyisou": "搜一搜", "tongxunlu": "通讯录",
    "shoucang": "收藏",
}


@lru_cache(maxsize=256)
def _pinyin(text: str) -> str:
    try:
        from pypinyin import lazy_pinyin
        return "".join(lazy_pinyin(text))
    except Exception:
        return ""


def _fix_english_match(match: re.Match[str]) -> str:
    span = match.group("span").strip()
    matched = fuzzy_match_english_term(span)
    if not matched:
        return match.group(0)
    start = match.start("span") - match.start()
    end = match.end("span") - match.start()
    whole = match.group(0)
    return whole[:start] + matched + whole[end:]


def _repair_short_command_by_pinyin(text: str) -> str:
    raw = (text or "").strip()
    core = raw.rstrip("。！!？?").strip()
    if not core or len(core) > 12:
        return raw
    punct = raw[len(core):]
    prefix = ""
    m_pre = re.match(r"^(请帮我|帮我|请|给我|再)\s*", core)
    body = core
    if m_pre:
        prefix = m_pre.group(1)
        body = core[m_pre.end():].strip()
    body_clean = re.sub(r"[，,、\s啊呀吧呢啦哦]+$", "", body)
    body_clean = re.sub(r"^(往上|往下)[啊呀啦呢\s]+(?=\1)", "", body_clean)
    if not body_clean or not all(("\u4e00" <= c <= "\u9fff") or c.isspace() for c in body_clean):
        return raw
    py = _pinyin(body_clean)
    if not py:
        return raw
    if py in _PINYIN_SHORT_COMMANDS:
        fixed = _PINYIN_SHORT_COMMANDS[py]
        if fixed != body:
            return f"{prefix}{fixed}{punct}"
    if py.startswith("kanpinglun") and len(body_clean) <= 5:
        return f"{prefix}看评论区{punct}"
    return raw


def _repair_spelled_character(text: str) -> str:
    """Use an explicit spelling clue only when exactly one character matches."""
    def replace(match: re.Match[str]) -> str:
        word, heard = match.group(2), match.group(3)
        if heard in word:
            return match.group(0)
        sound = _pinyin(heard)
        choices = {ch for ch in word if sound and _pinyin(ch) == sound}
        if len(choices) != 1:
            return match.group(0)
        return match.group(1) + word + "的" + choices.pop()

    return re.sub(
        r"((?:第[一二三四五六七八九十百\d]+个字|这个字|那个字|最后一个字|首字)(?:是|改成|换成))"
        r"([\u4e00-\u9fff]{2,4})的([\u4e00-\u9fff])(?=[，,。！？!\s]|$)",
        replace,
        text,
    )


def correct_command_text(raw: str) -> str:
    """Correct ASR slips only in explicit desktop commands.

    Literal dictation, quoted payloads, URLs and ordinary questions are returned
    unchanged. The function is idempotent.
    """
    if not isinstance(raw, str) or not raw:
        return raw
    s = _TAG.sub("", raw).strip()
    if not s or _LITERAL.search(s):
        return raw
    command_like = bool(_COMMAND_HINT.search(s))
    if command_like:
        for wrong, right in _HOMOPHONE_REPLACEMENTS:
            if wrong in s:
                s = s.replace(wrong, right)
        for pattern, right in _REGEX_REPLACEMENTS:
            s = pattern.sub(right, s)
        s = _LAUNCH_SPAN.sub(_fix_english_match, s)
        s = _BROWSER_SPAN.sub(_fix_english_match, s)
        s = _MATH_SPACING.sub(r"\1\2\3", s)
    fixed_short = _repair_short_command_by_pinyin(s)
    if fixed_short != s:
        s = fixed_short
    return _repair_spelled_character(s)
