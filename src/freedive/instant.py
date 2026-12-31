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
_POLITE = re.compile(r"^(?:please\s+|hey\s+(?:freefall|freedive)[,\s]+|(?:freefall|freedive)[,\s]+|can you\s+|could you\s+)+", re.I)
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
    duration_ms: int = 0  # timed_scroll: total duration in milliseconds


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
    ("谷哥", "谷歌"),
    ("erjie浏览器", "edge浏览器"),
    ("鹅捷浏览器", "edge浏览器"),
    ("爱捷浏览器", "edge浏览器"),
    ("爱界浏览器", "edge浏览器"),
    ("艾吉浏览器", "edge浏览器"),
    ("二姐浏览器", "edge浏览器"),
    ("火湖浏览器", "火狐浏览器"),
    ("比利比利", "bilibili"),
    ("比例比例", "bilibili"),
    ("话图", "画图"),
    ("划图", "画图"),
    ("既是本", "记事本"),
    ("计事本", "记事本"),
    ("计识本", "记事本"),
    ("记事板", "记事本"),
    ("上下滚动", "向下滚动"),
)
_ZH_OPEN_EXACT = ("画图", "画板", "记事本", "计算器", "浏览器", "设置", "资源管理器",
                  "edge", "edge浏览器", "chrome", "chrome浏览器", "firefox", "火狐", "火狐浏览器",
                  "bilibili", "b站", "github")

_ZH_POLITE = re.compile(r"^(?:(?:咳咳|咳|呃|额|嗯|啊|喂|请|帮我|麻烦|给我|我想|我要|能不能|可以)[，,、\s]*)+")
_ZH_COUNTS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_ZH_SHORTCUTS = {
    "复制": "control+c",
    "粘贴": "control+v",
    "全选": "control+a", "切换窗口": "option+tab",
    "新建标签页": "control+t", "打开新标签页": "control+t", "开个新标签页": "control+t", "再开个标签页": "control+t",
    "关闭当前标签页": "control+w", "关闭标签页": "control+w", "关掉标签页": "control+w", "关掉当前标签页": "control+w",
    "关掉这个标签页": "control+w", "关闭这个标签页": "control+w", "把这个标签页关掉": "control+w",
    "把当前标签页关掉": "control+w", "把标签页关掉": "control+w", "把当前标签页关闭": "control+w", "把标签页关闭": "control+w",
    "关闭当前页面": "control+w", "关掉当前页面": "control+w", "关掉这个页面": "control+w", "关闭这个页面": "control+w",
    "把这个页面关掉": "control+w", "把当前页面关掉": "control+w",
    "恢复标签页": "control+shift+t", "重新打开关闭的标签页": "control+shift+t",
    "恢复关闭的标签页": "control+shift+t", "恢复刚才关闭的标签页": "control+shift+t",
    "新建无痕窗口": "control+shift+n", "打开无痕窗口": "control+shift+n",
    "新建隐私窗口": "control+shift+n", "打开隐私窗口": "control+shift+n",
    "后退": "alt+left", "返回上一页": "alt+left", "后退一页": "alt+left", "网页后退": "alt+left",
    "前进": "alt+right", "前进一页": "alt+right", "网页前进": "alt+right",
    "放大页面": "control+=", "页面放大": "control+=", "把网页放大": "control+=", "把网页放大一点": "control+=",
    "把页面放大": "control+=", "把页面放大一点": "control+=", "网页放大": "control+=",
    "缩小页面": "control+-", "页面缩小": "control+-", "把网页缩小": "control+-", "把网页缩小一点": "control+-",
    "把页面缩小": "control+-", "把页面缩小一点": "control+-", "网页缩小": "control+-",
    "重置缩放": "control+0", "恢复默认大小": "control+0", "缩放重置": "control+0", "恢复默认缩放": "control+0",
    "打开历史记录": "control+h", "历史记录": "control+h", "查看历史记录": "control+h",
    "打开历史页面": "control+h", "看历史记录": "control+h",
    "打开下载记录": "control+j", "下载记录": "control+j", "查看下载": "control+j",
    "打开下载页面": "control+j", "查看下载记录": "control+j",
    "打开收藏夹": "control+shift+o", "打开书签": "control+shift+o", "查看书签": "control+shift+o", "查看收藏夹": "control+shift+o",
    "加入书签": "control+d", "添加书签": "control+d", "收藏当前网页": "control+d", "收藏这个页面": "control+d", "收藏网页": "control+d", "加入收藏": "control+d",
    "全屏浏览": "f11", "进入全屏": "f11", "退出全屏": "f11", "切换全屏": "f11",
    "重新加载": "control+r", "重新加载页面": "control+r", "刷新网页": "control+r",
    "往上翻一页": "pageup", "向上翻页": "pageup", "往上翻页": "pageup",
    "往下翻一页": "pagedown", "向下翻页": "pagedown", "往下翻页": "pagedown",
    "保存": "control+s", "保存文件": "control+s", "保存当前文件": "control+s", "保存一下": "control+s",
    "聚焦地址栏": "control+l", "刷新页面": "control+r", "刷新": "f5",
    "页内查找": "control+f", "上一页": "pageup", "下一页": "pagedown",
    "回到顶部": "control+home", "回到底部": "control+end",
    "滑到顶部": "control+home", "滑到底部": "control+end",
    "显示桌面": "win+d", "最小化所有窗口": "win+d", "回到桌面": "win+d", "返回桌面": "win+d",
    "区域截图": "win+shift+s", "截屏": "win+shift+s", "截图": "win+shift+s",
    "打开剪贴板": "win+v", "剪贴板历史": "win+v", "查看剪贴板": "win+v",
    "打开操作中心": "win+a", "打开快捷设置": "win+a", "打开通知中心": "win+n",
    "左分屏": "win+left", "分屏到左边": "win+left", "窗口靠左": "win+left",
    "右分屏": "win+right", "分屏到右边": "win+right", "窗口靠右": "win+right",
    "最大化窗口": "win+up", "最大化当前窗口": "win+up", "最大化": "win+up",
    "最小化窗口": "win+down", "最小化当前窗口": "win+down", "最小化": "win+down",
    "关闭窗口": "alt+f4", "关掉窗口": "alt+f4", "锁屏": "win+l", "锁定屏幕": "win+l",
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
_ZH_BROWSER_SITE = re.compile(
    r"^(?:(?:再|然后)?(?:打开|启动|用|在|切到|切换到)?(?:一下|我的|那个|这个)?(?:浏览器|edge(?:浏览器)?|chrome(?:浏览器)?|谷歌浏览器|firefox(?:浏览器)?|火狐(?:浏览器)?)"
    r"[，,、\s]*(?:并|并且|然后|接着|再|去|来|顺便)*[，,、\s]*(?:在(?:里面|里|其中|上面)|里面|里|中)?[，,、\s]*"
    r"(?:进入到?|打开|访问|跳转到?|前往|上|去|到)[到]?[，,、\s]*(?:一下)?)"
    r"(bilibili|b站|哔哩哔哩|比利比利|github|baidu|百度网站|百度网志|百度网页|百度|bing|必应|google|谷歌|youtube|油管|zhihu|知乎|weibo|微博|douyin|抖音|taobao|淘宝|jd|京东|https?://\S+)$",
    re.I,
)
_ZH_SITE_URLS: dict[str, str] = {
    "bilibili": "https://www.bilibili.com", "b站": "https://www.bilibili.com",
    "哔哩哔哩": "https://www.bilibili.com", "比利比利": "https://www.bilibili.com",
    "github": "https://github.com", "baidu": "https://www.baidu.com", "百度": "https://www.baidu.com",
    "百度网站": "https://www.baidu.com", "百度网志": "https://www.baidu.com", "百度网页": "https://www.baidu.com",
    "bing": "https://www.bing.com", "必应": "https://www.bing.com",
    "google": "https://www.google.com", "谷歌": "https://www.google.com",
    "youtube": "https://www.youtube.com", "油管": "https://www.youtube.com",
    "zhihu": "https://www.zhihu.com", "知乎": "https://www.zhihu.com",
    "weibo": "https://weibo.com", "微博": "https://weibo.com",
    "douyin": "https://www.douyin.com", "抖音": "https://www.douyin.com",
    "taobao": "https://www.taobao.com", "淘宝": "https://www.taobao.com",
    "jd": "https://www.jd.com", "京东": "https://www.jd.com",
    "工具站": "https://veryusefultools.com", "实用工具站": "https://veryusefultools.com",
    "veryusefultools": "https://veryusefultools.com", "veryusefultools.com": "https://veryusefultools.com",
    "中转站": "https://queqiaozhongzhuan.top", "鹊桥中转站": "https://queqiaozhongzhuan.top",
    "queqiaozhongzhuan": "https://queqiaozhongzhuan.top", "queqiaozhongzhuan.top": "https://queqiaozhongzhuan.top",
}
_ZH_SEARCH = re.compile(
    r"^(?:再|然后|接着|嗯|呃|啊)?[，,、 ]*"
    r"(?:(?:打开|启动|用|在)?(?:浏览器|谷歌浏览器|火狐浏览器|edge(?:浏览器)?|chrome(?:浏览器)?|firefox(?:浏览器)?)(?:里|中|上)?(?:并|去|来|的)?[，,、 ]*)?"
    r"(?:(?:打开|启动|用|在)?(百度|必应|谷歌|google|bing|baidu|bilibili|b站|哔哩哔哩|知乎|zhihu|github|油管|youtube|淘宝|taobao|京东|jd)(?:里|中|上)?(?:并|去|来|然后)?)?"
    r"[，,、 ]*(?:再|去)?(?:搜索一下|搜一下|搜一搜|搜索|搜|查询一下|查一下|查一查|查询)[，,、 ]*(.+)$",
    re.I,
)
_EN_SEARCH = re.compile(
    r"^(?:(?:open\s+(?:the\s+)?(?:browser|chrome|edge)\s+(?:and\s+)?)?search(?:\s+for)?)\s+(.+)$",
    re.I,
)
_ZH_PAINT_ADD = re.compile(
    r"^(?:在)?(右上角|右上方|左上角|左上方|右下角|右下方|左下角|左下方|正上方|顶部|上面|上方|正下方|底部|下面|下方|右边|右侧|左边|左侧|中间|旁边)[里上]?"
    r"(?:帮我|给我|请)?(?:再)?(?:添加|加|添|补画|画|绘)(?:一幅|一张|一朵|一只|一个|几只|几滴|几朵|幅|张|朵|只|个)?(.+)$"
)
_ZH_PAINT_STYLE = re.compile(
    r"^(?:用)?(素描|简笔画|线稿|速写|水墨|国画|油画|水彩)(?:风格)?(?:画|绘制|绘)?(?:一幅|一张|一朵|一只|一个|幅|张|朵|只|个)?(.+)$"
)
_ZH_PAINT_SAVE = re.compile(
    r"^(?:把?(?:这幅|这个|当前)?(?:画|画作|图片|作品|文件|文档|笔记|文本)?)?保存(?:这幅|这个|当前)?(?:画|画作|图片|作品|文件|文档|笔记|文本)?(?:到(桌面|图片|文档|下载))?(?:(?:为|叫|命名为|成)\s*([\w.\-\u4e00-\u9fff]+))?$"
)
_ZH_PAINT = re.compile(
    r"^(?:帮我|给我|请)?(?:再)?(?:精绘|绘制|画(?!面|质|风|幅|像|廊|册|框|报|家|师|笔|法|具|室|展|外)|手绘)\s*"
    r"(?:一幅|一张|一朵|一只|一个|幅|张|朵|只|个)?+(.+)$"
)
_EN_PAINT = re.compile(
    r"^(?:(?:open\s+paint\s+(?:and\s+)?)?(?:paint|draw)(?:\s+me)?)\s+(?:a|an|the)?\s*(.+)$",
    re.I,
)
_ZH_OPEN = re.compile(r"^(?:再)?(?:打开|启动|运行)\s*(?:一下|我的|这个|那个)?\s*(.+?)(?:软件|程序|应用|工具|文件夹)?$")
_ZH_TYPE = re.compile(r"^(?:输入(?!框)|键入|打字|写下)\s*(.*)$")
_ZH_SCROLL = re.compile(
    r"^再?(?:向|往)?(上|下)(?:多(?P<more>[滑划画])|(?:滚|翻|划|滑)(?:动)?)"
    r"(?:(?P<count>[一二两三四五六七八九十]|\d{1,2})(?:下|次|行)?|(?P<small>一?点儿?|一些|一个))?(?:了|啦|啊|吧|一下)?$"
)
_ZH_TIMED_SCROLL = re.compile(
    r"^(?:请|帮我|给我)?(?:(?P<slow>慢慢地?|缓慢地?|慢一点|慢点)|(?P<fast>快速地?|快一点|快点)|(?![不别没勿])[\u3400-\u9fff]{2})?"
    r"(?:持续|一直|不停地?)?(?:向|往)(?P<dir>上|下)"
    r"(?:(?P<slow2>慢慢地?|缓慢地?|慢一点|慢点)|(?P<fast2>快速地?|快一点|快点))?"
    r"(?:滚|翻|划|滑|拉)(?:动)?"
    r"[，,、\s]*(?:再?(?:滚|翻|划|滑|拉)(?:动)?(?:个|了|大约|大概)?)?"
    r"(?P<dur>半分钟|[一二两三四五六七八九十百\d]+(?:\.\d+)?\s*(?:秒钟?|分钟?))$"
)
_EN_TIMED_SCROLL = re.compile(
    r"^(?:(?P<slow>slowly)\s+|(?P<fast>quickly|fast)\s+)?"
    r"(?:keep\s+)?scroll(?:ing)?\s+(?P<dir>up|down)"
    r"(?:\s+(?:slowly|fast|quickly))?\s+(?:for\s+)?(?P<dur>\d+(?:\.\d+)?)\s*(?P<unit>s|sec|secs|second|seconds|m|min|mins|minute|minutes)$",
    re.I,
)


def _parse_zh_number(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if s in digits:
        return float(digits[s])
    total = 0
    cur = 0
    for ch in s:
        if ch in digits:
            cur = digits[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        else:
            return None
    return float(total + cur) if (total + cur) > 0 else None


def _parse_zh_duration_s(raw: str) -> float | None:
    s = (raw or "").strip()
    if s == "半分钟":
        return 30.0
    m = re.fullmatch(r"([一二两三四五六七八九十百\d]+(?:\.\d+)?)\s*(秒钟?|分钟?)", s)
    if not m:
        return None
    num = _parse_zh_number(m.group(1))
    if num is None or num <= 0:
        return None
    return num * 60.0 if m.group(2).startswith("分") else num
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
    r"^(?:(?:打开|启动|用|使用|来)?(?:一下|我的)?计算器(?:软件|程序|工具)?[，,、：:\s]*(?:然后|并|帮我|给我|来|去)?)?"
    r"(?:帮我|给我|请)?(?:再|接着)?(?:计算一下|计算|算一下|算一算|算下|算)[，,、：:\s]*"
    r"(.+?)(?:等于多少|等于几|是多少|等于)?(?:[，,、\s]*(?:用|使用)计算器(?:算|计算)?)?$"
)
_EN_CALC = re.compile(
    r"^(?:(?:open\s+(?:the\s+)?calculator\s*(?:and\s+)?)?(?:calculate|compute|eval)\s+)([0-9+\-*/×÷xX().\s]+)$",
    re.I,
)
_ZH_NOTEPAD_WRITE = re.compile(
    r"^(?:再)?(?:打开|启动|用|在)(?:一下|我的|那个|这个)?记事本(?:软件|程序)?(?:里|中)?[，,、\s]*(?:请|并|帮我|给我|去|来|然后|接着)*(?:一下)?"
    r"(?:新建(?:一个)?(?:文档|文件|标签页?|空白页?)?(?:并|来|去)?)?"
    r"(?:记一下|记录一下|记+一下|记录|写一下|写下|输入|写|记)[，,、\s]*(?:呃|额|嗯|啊)?[，,、\s]*(.*)$"
)
# Skip literal Notepad fast-paths when the dictated body refers back to a prior result or screen item.
_DEICTIC_NOTE_BODY = re.compile(
    r"^(?:呃|额|嗯|啊)?[，,、\s]*(?:刚才|刚刚|之前|上面|前面|上一步|上一轮|上个|这个|那个|它|该|当前|里面|那里|这边|那儿)"
    r".{0,18}(?:结果|数字|数值|得数|答案|计算器|计算|算出来|算的|输出|内容|文字|东西|信息|数据|显示|页面|截图|画面|报错|错误|代码|链接|网址|标题|摘要|总结|地址|电话|邮箱)"
    r"|^(?:这个|那个|它|刚才的?|刚刚的?|上面的?|前面的?|计算器的?|当前的?)(?:计算)?(?:结果|数字|数值|得数|答案|内容|东西|信息|文字|那个|这个)?$"
    r"|^(?:它|这个|那个|计算结果)$"
    r"|(?:计算器|算出来|屏幕|页面|浏览器)(?:里|上|中)?(?:那个|这个|的)?(?:计算)?(?:结果|数字|数值|得数|答案|内容|文字|报错)"
)


_ZH_NUM_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_ZH_NUM_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000, "亿": 100000000}
_ZH_NUM_TOKEN = re.compile(r"[零〇一二两三四五六七八九十百千万亿]+(?:[点.][零〇一二两三四五六七八九0-9]+)?")


def _parse_zh_int(token: str) -> str | None:
    if not token:
        return None
    if not any(ch in _ZH_NUM_UNITS for ch in token):
        if all(ch in _ZH_NUM_DIGITS for ch in token):
            return "".join(str(_ZH_NUM_DIGITS[ch]) for ch in token)
        return None
    total = 0
    section = 0
    num = 0
    has_num = False
    last_unit = 0
    had_zero = False
    for ch in token:
        if ch in _ZH_NUM_DIGITS:
            d = _ZH_NUM_DIGITS[ch]
            if d == 0:
                had_zero = True
                num = 0
                has_num = False
            else:
                num = d
                has_num = True
        elif ch in _ZH_NUM_UNITS:
            unit = _ZH_NUM_UNITS[ch]
            if unit >= 10000:
                section += num
                if section == 0:
                    section = 1
                if unit == 100000000:
                    total = (total + section) * unit
                else:
                    total += section * unit
                section = 0
            else:
                if not has_num and unit == 10:
                    num = 1
                section += num * unit
            num = 0
            has_num = False
            last_unit = unit
            had_zero = False
        else:
            return None
    if has_num:
        if not had_zero and last_unit >= 100:
            section += num * (last_unit // 10)
        else:
            section += num
    return str(total + section)


def _zh_num_to_arabic(token: str) -> str:
    if "点" in token or "." in token:
        sep = "点" if "点" in token else "."
        left, _, right = token.partition(sep)
        int_str = left if left.isdigit() else _parse_zh_int(left)
        if int_str is None or not right:
            return token
        frac = []
        for ch in right:
            if ch.isdigit():
                frac.append(ch)
            elif ch in _ZH_NUM_DIGITS:
                frac.append(str(_ZH_NUM_DIGITS[ch]))
            else:
                return token
        return f"{int_str}.{''.join(frac)}"
    parsed = _parse_zh_int(token)
    return parsed if parsed is not None else token


def _replace_zh_numbers(text: str) -> str:
    out = re.sub(r"(?<=\d)点(?=[零〇一二两三四五六七八九0-9])", ".", text)
    out = _ZH_NUM_TOKEN.sub(lambda m: _zh_num_to_arabic(m.group(0)), out)
    # Also convert trailing Chinese decimal digits after ASCII integer (e.g. "3.五" -> "3.5").
    return re.sub(
        r"(?<=\d\.)([零〇一二两三四五六七八九]+)",
        lambda m: "".join(str(_ZH_NUM_DIGITS[c]) for c in m.group(1)),
        out,
    )


def _normalize_math_expr(raw: str) -> str | None:
    s = re.sub(r"\s+", "", raw)
    if len(s) > 128 or re.search(r"\d\s+\d", raw):
        return None
    # Do not merge separate numbers, e.g. a list or a thousands separator.
    s = re.sub(r"(?<=[0-9零〇一二两三四五六七八九十百千万亿）)])[，,、](?=加|减|乘|除|[+*/×÷-])", "", s)
    s = re.sub(r"[左前开][括扩]号", "(", s)
    s = re.sub(r"[右后闭][括扩]号", ")", s)
    s = re.sub(r"[括扩]号([^()（）括扩]+?)[括扩]号", r"(\1)", s)
    # Strip spoken filler "个/一个/一下" between an operator and the next operand BEFORE Chinese number conversion
    # (so "乘以一个50" does not turn into "乘以1个50").
    s = re.sub(
        r"((?:乘以|乘上|乘|除以|除|加上|加到|加|减去|减掉|减|[×÷*/+\-]))(?:一?个|一下)(?=[0-9零〇一二两三四五六七八九十百千万亿(（])",
        r"\1",
        s,
    )
    s = _replace_zh_numbers(s)
    # Spoken “乘以个括号五加二” scopes the final sum only.
    s = re.sub(r"((?:乘以?|除以?|[×÷*/]))(?:一?个)?[括扩]号(\d+(?:[加减+-]\d+)+)$", r"\1(\2)", s)
    s = re.sub(r"(^|[+\-*/(])负(?=\d)", r"\1-", s)
    for a, b in (
        ("乘以", "*"), ("乘上", "*"), ("乘", "*"), ("×", "*"), ("✕", "*"), ("＊", "*"), ("x", "*"), ("X", "*"),
        ("除以", "/"), ("除", "/"), ("÷", "/"), ("／", "/"),
        ("加上", "+"), ("加到", "+"), ("加", "+"), ("＋", "+"),
        ("减去", "-"), ("减掉", "-"), ("减", "-"), ("－", "-"), ("—", "-"),
        ("（", "("), ("）", ")"), ("点", "."),
    ):
        s = s.replace(a, b)
    s = re.sub(r"\s+", "", s)
    if not s or len(s) > 48 or not re.fullmatch(r"[0-9+\-*/().]+", s):
        return None
    if not any(op in s for op in "+-*/"):
        return None
    return s


_OPERAND = r"[0-9]{1,16}(?:\.[0-9]{1,15})?"


def _scientific_calc(phrase: str) -> Intent | None:
    body = re.sub(
        r"^(?:(?:打开|使用|用|在)?(?:计算器|算算题|自算器)(?:里|中)?[，,、\s]*)?"
        r"(?:帮我|给我)?(?:算一下|计算一下|计算|算|求一下|求)?\s*", "", phrase)
    if not re.search(r"开根号|开方|平方根|根号|√|次方|幂|\^", body):
        return None
    body = _replace_zh_numbers(body)
    root = re.fullmatch(rf"(?:({_OPERAND})\s*的?\s*(?:开根号|开方|平方根)|(?:根号|√)\s*({_OPERAND}))", body)
    power = re.fullmatch(rf"({_OPERAND})(?:\s*的\s*|\s+|\s*\^\s*)({_OPERAND})(次方|幂)?", body)
    lines = ['open "计算器"', 'wait 550']
    if root:
        base = root[1] or root[2]
        expr = '√' + base
        lines.extend(('press escape', 'type ' + quote(base), 'press shift+2'))
    elif power and (power[3] or '^' in body):
        base, exponent = power[1], power[2]
        expr = base + '^' + exponent
        lines.extend(('press alt+2', 'wait 120', 'press escape', 'type ' + quote(base),
                      'press y', 'type ' + quote(exponent), 'press return'))
    else:
        return None
    value = _safe_eval_math(expr)
    if value is None:
        return None
    lines.append('say ' + quote(f'{expr} 等于 {value:.15g}'))
    return Intent('batch', text=expr, lines=tuple(lines), utility='calculator')


def _safe_eval_math(expr: str) -> float | None:
    try:
        if re.fullmatch(rf"√{_OPERAND}", expr):
            return math.sqrt(float(expr[1:]))
        if re.fullmatch(rf"{_OPERAND}\^{_OPERAND}", expr):
            base, exponent = map(float, expr.split('^'))
            result = math.pow(base, exponent)
            if not math.isfinite(result) or (result == 0 and base != 0) or base == exponent == 0:
                return None
            return result
        tree = ast.parse(expr, mode="eval")
    except (SyntaxError, OverflowError, ValueError):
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


def calculator_followup(text: str) -> tuple[str, str] | None:
    """Match short arithmetic continuations against an already-open Calculator.

    Returns ("op", "+500") for incremental ops or ("expr", "12*5") for a fresh calc.
    """
    if not text or len(text) > 120:
        return None
    phrase = _ZH_POLITE.sub("", text.strip()).strip().rstrip("。！!？? ").strip()
    phrase = re.sub(r"(?:等于多少|等于几|是多少|看看|一下|吧|呀|啊)$", "", phrase).strip()
    # Incremental: "再减去个90" / "再乘以六" / "再把它乘以个100" / "把这个值加到500" / "再接上一个加8"
    m = re.fullmatch(
        r"(?:再|接着|继续|然后(?:再)?|顺便(?:再)?)?"
        r"(?:接上(?:一?个)?|(?:把|将|给|拿|用|让)?(?:它|这个|那个|该|当前|上一个|刚才(?:那个|的)?|上面(?:那个|的)?)(?:值|结果|结构|数|数字|说|得数|答案)?)?"
        r"(?:再|接着|继续)?"
        r"(减去|减掉|剪去|剪掉|减|剪|加上|加到|加|乘以|乘上|乘|成以|城以|除以|除于|除)"
        r"(?:一?个|一下|上)?\s*([0-9零〇一二两三四五六七八九十百千万亿]+(?:[点.][0-9零〇一二两三四五六七八九]+)?)",
        phrase,
    )
    if m:
        op_word, raw_num = m.group(1), m.group(2)
        num = _replace_zh_numbers(raw_num)
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", num):
            op = "-" if op_word[0] in ("减", "剪") else "+" if op_word.startswith("加") else "*" if op_word[0] in ("乘", "成", "城") else "/"
            return ("op", f"{op}{num}")
    # English incremental: "multiply it by 100" / "divide by 2" / "plus 50" / "times 100"
    m_en = re.fullmatch(
        r"(?:now\s+|then\s+)?(?:(multiply|times|divide|add|plus|subtract|minus)\s+(?:(?:it|that|this)\s+)?(?:by\s+)?)"
        r"([0-9]+(?:\.[0-9]+)?)",
        phrase,
        re.I,
    )
    if m_en:
        w = m_en.group(1).lower()
        op = "*" if w in ("multiply", "times") else "/" if w == "divide" else "+" if w in ("add", "plus") else "-"
        return ("op", f"{op}{m_en.group(2)}")
    # Fresh calc continuation / spoken correction:
    # "接着计算38×5" / "再计算一下1906乘以个38" / "我说的是1906×38" / "改成1906×38" / bare "1906×38"
    m2 = re.fullmatch(
        r"(?:(?:接着|继续|再)(?:接上(?:一?个)?|计算一下|计算|算一下|算一算|算下|算)|"
        r"(?:我说的是|我说是|说的是|不是[，, ]*是?|不对[，, ]*是?|改成|改为|换成|重新计算|重新算|重算|"
        r"计算一下|计算|算一下|算一算|算下|算|求一下|求|应该是|是要算|要算|直接算))[，,、：:\s]*(.+)",
        phrase,
    )
    if m2:
        expr = _normalize_math_expr(m2.group(1))
        if expr and _safe_eval_math(expr) is not None:
            return ("expr", expr)
    m_ba = re.fullmatch(
        r"(?:把|将)\s*(.+?)\s*(?:给)?(?:计算一下|计算|算一下|算一算|算下|算|求一下|求)",
        phrase,
    )
    if m_ba:
        expr = _normalize_math_expr(m_ba.group(1))
        if expr and _safe_eval_math(expr) is not None:
            return ("expr", expr)
    bare_expr = _normalize_math_expr(phrase)
    if bare_expr and _safe_eval_math(bare_expr) is not None:
        return ("expr", bare_expr)
    return None


def calculation(text: str) -> Intent | None:
    if not text or len(text) > 200:
        return None
    phrase = _ZH_POLITE.sub("", text.strip()).rstrip("。！!？? ")
    m = _ZH_CALC.fullmatch(phrase)
    if m:
        return _calc_batch_intent(m[1]) or _scientific_calc(m[1])
    if scientific := _scientific_calc(phrase):
        return scientific
    if re.match(r"^[0-9零〇一二两三四五六七八九十百千万亿]+\s*(?:乘|除|[×÷])", phrase) and re.search(r"[括扩]号", phrase):
        return _calc_batch_intent(phrase)
    return None


def windows_utility(text: str) -> Intent | None:
    """Local operations negotiated by compatible Windows clients only."""
    phrase = _ZH_POLITE.sub("", text.strip()).strip().rstrip("。！! ")
    if re.fullmatch(r"(?:查看|打开|看一下|看看|显示)(?:一下)?任务管理器(?:中|里面|里)?的?进程(?:列表|页|选项卡)?", phrase):
        return Intent("batch", lines=('open "任务管理器"',), utility="processes")
    # Volume & media controls via Windows virtual keys (never disrupts foreground input)
    if re.fullmatch(r"(?:把?音量|声音)(?:调大|放大|增大|升高|加大|大一点|高一点|加)|(?:调大|增大|提高)(?:一下)?(?:音量|声音)", phrase):
        return Intent("batch", text="up", lines=('press volume_up',), utility="volume")
    if re.fullmatch(r"(?:把?音量|声音)(?:调小|放小|减小|降低|小一点|低一点|减)|(?:调小|减小|降低)(?:一下)?(?:音量|声音)", phrase):
        return Intent("batch", text="down", lines=('press volume_down',), utility="volume")
    if re.fullmatch(r"(?:开启|打开|切换|取消|关闭)?静音(?:一下)?|(?:电脑|系统)?静音", phrase):
        return Intent("batch", text="mute", lines=('press mute',), utility="volume")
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
    # Generic local file search (uses user-configured tool: auto / Everything / Explorer / local scan).
    if not re.search(r"百度|必应|谷歌|google|bing|baidu|知乎|b站|bilibili|github|淘宝|京东|网页|网上|浏览器", phrase, re.I):
        m_file = re.fullmatch(
            r"(?:在(?:电脑|本地|硬盘|磁盘|本机)(?:里|中|上)?(?:帮我|给我)?)?"
            r"(?:(?:找一下|找一找|找到|寻找|查找|搜一下|搜索)(?:一下)?(?:本地)?(?:文件|文档|资料|夹|文件夹)|"
            r"(?:在(?:电脑|本地|硬盘|磁盘|本机)(?:里|中|上)?)(?:找一下|找一找|找到|找|搜一下|搜索|查找)(?:一下)?|"
            r"(?:帮我|给我)?(?:找一下|找一找|找到|查找)(?:名为|叫)?)"
            r"[，,、：:\s]*([\w.\-\u4e00-\u9fff +]{1,120}?)(?:这个文件|文件|文件夹)?",
            phrase,
            re.I,
        )
        if m_file:
            term = m_file.group(1).strip().strip("《》\"'“”")
            if (term and not re.search(r"然后|接着|并打开|并删除|回车|[，,；;。？?]", term)
                    and term not in ("一下", "一个", "文件", "文件夹", "东西", "设置", "按钮")):
                return Intent("batch", text=term, lines=('open "Everything"', 'type ' + quote(term)),
                              utility="file_search")
    return None


def _web_search(query: str, engine: str = "") -> Intent | None:
    from .redact import redact

    if not query or len(query) > 256 or not query.isprintable() or redact(query) != query:
        return None
    if re.search(
        r"^(?:一下|一搜|一查|索|找|询|for)$|^(?:索框|索栏)"
        r"|本地|本机|文件夹|我的(?:电脑|文件|文档|下载|照片|邮件)|剪贴板|密码|验证码|密钥|身份证|银行卡|[a-z]:[\\/]|\\\\"
        r"|^(?:文件|文档|桌面|下载目录)|\.(?:docx?|xlsx?|pdf|txt|pptx?|zip|exe)\b"
        r"|\b(?:password|passcode|token|clipboard|api[ _-]?key|my files|local files|this pc)\b"
        r"|然后|接着|并打开|并删除|再打开|回车|[；;]|\bthen\b|\band (?:open|delete|send)\b", query, re.I):
        return None
    return Intent("open", text=_search_url(query, engine))


def _search_url(query: str, engine: str = "") -> str:
    q = urllib.parse.quote_plus(query.strip())
    eng = "".join((engine or "").lower().split())
    if eng in ("百度", "baidu"):
        return f"https://www.baidu.com/s?wd={q}"
    if eng in ("谷歌", "google"):
        return f"https://www.google.com/search?q={q}"
    if eng in ("bilibili", "b站", "哔哩哔哩", "比利比利"):
        return f"https://search.bilibili.com/all?keyword={q}"
    if eng in ("知乎", "zhihu"):
        return f"https://www.zhihu.com/search?q={q}"
    if eng == "github":
        return f"https://github.com/search?q={q}"
    if eng in ("油管", "youtube"):
        return f"https://www.youtube.com/results?search_query={q}"
    if eng in ("淘宝", "taobao"):
        return f"https://s.taobao.com/search?q={q}"
    if eng in ("京东", "jd"):
        return f"https://search.jd.com/Search?keyword={q}"
    return f"https://www.bing.com/search?q={q}"


def shortcut(text: str) -> Intent | None:
    """An explicit whole-phrase Windows shortcut; questions, negatives and tasks return None."""
    if sys.platform != "win32" or not isinstance(text, str) or len(text) > 40:
        return None
    s = text.strip().rstrip(" .。!！").strip()
    s = _ZH_POLITE.sub("", s).strip()
    candidate = re.sub(r"[，,、\s]*(?:谢谢你?|感谢|麻烦了|拜托了|一下|吧)$", "", s).strip()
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
    if not name or _ZH_TASKY.search(name):
        return False
    is_path_like = any(ch in name for ch in ("\\", "/", ":")) or name.startswith("~")
    if len(name) > (240 if is_path_like else 36):
        return False
    if sys.platform == "win32":
        from .act.win_open import resolve_target

        return resolve_target(name) is not None
    return len(name) <= 10


def question_mode(text: str) -> str:
    """Classify a read-only question: 'screen_qa', 'general_qa', or '' (actionable task)."""
    if not isinstance(text, str):
        return ""
    raw = text.strip()
    if not raw or len(raw) > 400 or "\n" in raw:
        return ""
    if focused_edit(raw) or screen_annotation(raw) or shortcut(raw) or calculation(raw) or windows_utility(raw):
        return ""
    s = _ZH_POLITE.sub("", raw).strip()
    if not s:
        return ""
    # Compound "一边 A 一边 B" tasks containing an explicit GUI action must run in Drive/orchestrator, not read-only Q&A.
    if re.search(r"一边.{0,40}(?:打开|启动|关闭|关掉|点击|输入|搜索|画|保存|删除|复制|粘贴|运行)", s):
        return ""
    # Explicit action imperatives belong to the desktop planner, not read-only Q&A.
    if re.match(
        r"^(?:打开|启动|运行|关闭|关掉|点击|单击|双击|右键|拖动|拖拽|滚动|往下|往上|输入|打字|写下|保存|删除|复制|粘贴|画|绘制|手绘|涂|填色|填充|切换|搜索|搜一下|找一下|查找|发送|提交|交给|填入|帮我点|帮我按|按下|撤回|撤销)",
        s,
        re.I,
    ):
        return ""
    if re.match(r"^(?:open|click|double|right|drag|scroll|type|press|draw|paint|save|delete|close|search|find|run|launch)\b", s, re.I):
        return ""
    # Actionable follow-ups, save-dialog replies, and complaints about a failed action
    # must go to the desktop planner (not read-only Q&A / Guide mode).
    if re.search(
        r"不保?保存|不要保存|别保存|关不掉|没关掉|关不了|打不开|点不了|点不到|没点到|没反应|你没听到|没听到吗|"
        r"我要让你(?:干|做|执行|帮)|我是让你(?:干|做|执行)|不是问你|你在开玩笑|帮我干这个|去执行|按刚才说的|照着做|"
        r"你来做|你来弄|你来操作|你替我|你帮我(?:做|干|画|改|调|点|关|开|按|写|删)|"
        r"你自己.{0,6}(?:关|点|开|做|按|改|删|写|画|调)|"
        r"你能不能.{0,6}(?:关|点|开|做|按|改|删|画|调)|"
        r"帮我.{0,4}(?:关|点|开|按|删|改|画|调)|"
        r"(?:把.+?|再.+?|帮我.+?)(?:画大|画小|放大|缩小|改大|改小|调大|调小|重画|画好|做好|关掉|关闭|打开|删掉|删除|移到|放到|挪到).{0,6}(?:行不行|好不好|可以吗|好吗|好吧|行吗|成不成)?",
        s,
        re.I,
    ):
        return ""
    # Polite Chinese action requests ending in 好吧/好吗/行不行/可以吗 are commands, not Q&A.
    if re.search(r"(?:好吧|好吗|好不好|行不行|行吗|可以吗|成不成)[？?。！!]*$", s) and re.search(
        r"做|干|画|点|开|关|按|写|删|改|调|移|放|搜|查|输|复制|粘贴|操作|执行", s
    ):
        return ""
    # Multi-clause utterances where a later clause is a concrete desktop command
    # (e.g. "如何打开记事本？记录一下三分钟后我要出发。") must execute, not just answer.
    clauses = [c.strip() for c in re.split(r"[？?。！!;；]+", s) if c.strip()]
    if len(clauses) >= 2 and any(
        re.match(
            r"^(?:请|帮我|给我|麻烦)?(?:打开|启动|运行|关闭|关掉|记录一下|记录|记一下|记下|写一下|写下|输入|打字|点击|搜索|画|保存|删除|复制|粘贴|提交|发送|执行|去做|做这个|干这个)",
            c,
            re.I,
        )
        for c in clauses[1:]
    ):
        return ""
    is_q = (
        s.endswith(("?", "？", "吗", "吗。", "呢", "呢。"))
        or bool(re.search(
            r"^(?:请问|问一下|问下|问(?:今天|明天|昨天|现在|星期|几号)|想知道|什么是|啥是|为什么|为啥|怎么|如何|哪里|哪个|哪儿|能不能解释|帮我解释|帮我总结|帮我翻译|帮我看看|看一下|看看|仔细看|看屏幕|讲解|讲一下|讲讲|解题|求解|解答|告诉我|介绍下|介绍一下|解释一下|分析一下|总结一下|读一下|念一下|念出来|读出来|读取)|"
            r"^(?:讲|说|来)(?:个|一个|段|一下).{0,16}(?:冷?笑话|故事|段子|脑筋急转弯)|"
            r"(?:是什么意思|是什么|怎么回事|咋回事|怎么解决|怎么解|解题思路|讲解一下|给我讲|怎么办|怎么用|有什么用|有什么区别|是多少|是什么软件|写的什么|讲的什么|报什么错|什么错误|哪里出错|星期几|今天几号|有哪些|有哪几个|哪几个|都有什么|干什么的|干嘛的|用来做什么|什么作用|什么功能)",
            s,
            re.I,
        ))
        or bool(re.match(r"^(?:what|why|how|who|where|when|explain|summarize|translate|describe|tell me|can you explain)\b", s, re.I))
    )
    if not is_q:
        return ""
    if re.search(
        r"屏幕|当前|这个|这里|这段|这张|这页|这道题|这题|题目|几何|图形|图中|图里|图表|架构图|流程图|拓扑图|节点|图标|对比|表里|公式|页面|网页|窗口|界面|画面|报错|错误|提示|日志|代码|图片|文档|表格|文章|邮件|上面|下面|左边|右边|左侧|右侧|顶部|底部|左上角|右上角|左下角|右下角|导航|菜单|按钮|输入框|搜索框|订单|金额|价格|软件|程序|"
        r"\b(?:screen|window|this|here|error|code|page|image|current|visible)\b",
        s,
        re.I,
    ):
        return "screen_qa"
    # Live / real-time lookups (weather, stocks, news, scores) belong to the browser/planner, not offline general_qa.
    if re.search(
        r"天气|气温|降雨|下雨|台风|空气质量|预报|股价|股票|汇率|比分|热搜|今日新闻|最新消息|快递|航班|车次|几点了|现在几点|"
        r"\b(?:weather|forecast|temperature|stock\s+price|exchange\s+rate|live\s+score)\b",
        s,
        re.I,
    ):
        return ""
    return "general_qa"


def search_clarification(text: str) -> str:
    """Keep incomplete searches and sensitive queries out of model fallback."""
    from .redact import redact
    phrase = _ZH_POLITE.sub('', text.strip()).strip().rstrip('。！!?？')
    if re.fullmatch(r'(?:再)?(?:查|查询|搜索|搜)(?:一下)?|search for', phrase, re.I):
        return '请补充要搜索的内容。'
    if (_ZH_SEARCH.match(phrase) or _EN_SEARCH.match(phrase) or phrase.startswith('查看')) and (
            redact(phrase) != phrase or re.search(
                r'密码|验证码|密钥|身份证|银行卡|\b(?:password|passcode|api[ _-]?key)\b', phrase, re.I)):
        return '搜索内容可能包含敏感信息，请去掉敏感内容再试。'
    return ''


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
    s = re.sub(r"[，,、\s]*(?:谢谢你?|感谢|麻烦了|拜托了)(?=[。.!！]?$)", "", s).strip()
    s = repair_app_prefix(
        re.sub(
            r"^开(?:一下)?(?=计算器|记事本|画图|画板|浏览器|设置|资源管理器|终端|任务管理器)",
            "打开",
            s,
        )
    )
    s = repair_spoken_command(s)
    # Match the command first. Never apply app-name corrections to dictated text.
    m = _ZH_NOTEPAD_WRITE.match(s)
    if m:
        body = m[1].lstrip("，,、。:： ").rstrip("。！？.!?").strip()
        if not body or len(body) > MAX_TYPE_CHARS or _DEICTIC_NOTE_BODY.search(body):
            return None
        return Intent("batch", text=body, lines=(
            'open "记事本"', "wait 220", "press control+n", "wait 280",
            "type " + quote(body), 'say "已新建记事本并记下"',
        ))
    if _ZH_TYPE.match(s):
        edit = focused_edit(s)
        if edit and edit.text and re.fullmatch(r"[0-9.]+\s*[+\-*/×÷加减乘除]", edit.text.strip()):
            return None
        return Intent("type", text=edit.text) if edit and edit.text else None
    if s.endswith(("?", "？", "吗", "吗。")):
        return None
    action = shortcut(text)
    if action:
        return action
    s = s.rstrip("。！？.!?").strip()
    # Collapse ITN spaces between CJK and Latin/digits (e.g. "打开 B 站" -> "打开B站", "打开 Edge 浏览器" -> "打开Edge浏览器").
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[A-Za-z0-9])", "", s)
    s = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff])", "", s)
    for wrong, right in _ZH_HOMOPHONES:
        s = s.replace(wrong, right)
    if not s:
        return None

    if calc_intent := calculation(s):
        return calc_intent

    m = _ZH_BROWSER_SITE.match(s)
    if m:
        dest = m.group(1).strip()
        url = dest if dest.lower().startswith(("http://", "https://")) else _ZH_SITE_URLS.get(dest.lower(), "")
        if url:
            return Intent("open", text=url)

    m = _ZH_SEARCH.match(s)
    if m:
        engine = m.group(1) or ""
        query = m.group(2).strip(" ：:")
        if windows_utility(s) or re.match(r"^(?:搜索框|搜索栏)", s):
            return None
        return _web_search(query, engine)

    # Voice transcripts frequently insert fillers between the verb and color.
    eyes = re.fullmatch(
        r"(?:嗯|呃|啊|那|你|再|请|帮我|给我|把|给|将|，|,|\s)*(?:这个|那个)?"
        r"(?:人物|角色|小人|笑脸|它|他|她)?的?(?:两只|两个|双)?(?:眼睛|眼珠|瞳孔)"
        r"(?:也|都|再|给它|那个|嗯|呃|，|,|\s)*(?:换|改|变|弄|涂|填充|填|染|上)(?:一下)?(?:成|为|上)?"
        r"(?:嗯|呃|啊|这个|，|,|\s)*(黑|蓝|红|绿|棕|紫|黄|粉)色(?:吧|啊)?", s)
    if eyes:
        return Intent("paint", text="colorize:eyes:" + eyes[1])

    # A follow-up colors the visible line art, never starts a new picture.
    if re.fullmatch(
        r"(?:在画图(?:里|中)?)?(?:再|接着|继续|然后|请|帮我|给我|你|，|,|\s)*"
        r"(?:把|给|为)?(?:刚才画的|刚画的|刚才的|当前的|这个|这张|这幅|这只|这)?"
        r"(?:漫画人物|人物|角色|小人|笑脸|漫画|线稿|画作|图画|画|图|它|他|她)?"
        r"(?:给它|给他|给她|给我|再|重新|，|,|\s)*(?:上|涂|填|着)(?:个|一下|点|一点|上)?(?:颜)?色(?:吧|啊|一下)?", s):
        return Intent("paint", text="colorize:current")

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
    if m and (m.group(1) or m.group(2) or any(k in s for k in ("画", "作品", "文件", "文档", "笔记", "文本"))):
        from pathlib import Path

        where = m.group(1) or "桌面"
        is_text = any(k in s for k in ("文件", "文档", "笔记", "文本")) or (
            not any(k in s for k in ("画", "图片", "作品")) and foreground_app_family() == "notepad"
        )
        default_ext = ".txt" if is_text else ".png"
        prefix = "freedive_note_" if is_text else "freedive_art_"
        raw_fname = (m.group(2) or f"{prefix}{int(__import__('time').time()) % 10000}{default_ext}").strip()
        fname = re.sub(r"\s*下划线\s*", "_", raw_fname).strip()
        if "." not in fname:
            fname += default_ext
        sub = {"桌面": "Desktop", "图片": "Pictures", "文档": "Documents", "下载": "Downloads"}.get(where, "Desktop")
        full_path = str(Path.home() / sub / fname)
        return Intent(
            "batch",
            text=full_path,
            lines=(
                "press control+s",
                "wait 800",
                "press control+a",
                "type " + quote(full_path),
                "wait 150",
                "press return",
                "say " + quote(f"已保存到{where}，文件名 {fname}"),
            ),
        )

    # Ignore trailing invisible separators pasted with an art brief.
    art_text = s.rstrip("\u200b\u200c\u200d\u2060\u2063\ufeff").strip()
    if "画" in art_text or "绘" in art_text:
        s = art_text
    # Keep detailed art direction on the same path as a short voice command.
    s = re.sub(r"^(?:那你|你)?(?:请|帮我|给我)?用\s*(?:freefall|freedive)\s*(?=(?:帮我|给我|请)?(?:在画图|画|绘|手绘|直接运笔|自由运笔|多轮运笔|自主绘画|用参考图|不生图|不用模板|用几何模板))", "", s, flags=re.I)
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
        _is_explicit_draw = bool(re.search(r"补画|画|绘", s[m.start():m.start(2)]))
        _looks_like_text = bool(re.match(r"^(?:一行|一句|一段|一条|一层|一列|一句话|行|句|段|文字|字|话|内容|标题|备注|记录|列表|事项|任务)", sub))
        if sub and len(sub) >= 1 and len(sub) <= MAX_PAINT_CHARS:
            visual = re.search(rf"(?:{_PAINT_SHAPES}|蝴蝶|云|小花)$", sub)
            if has_art_prefix or prefix or _is_explicit_draw or (not _looks_like_text and (visual or _is_paint_foreground())):
                return Intent("paint", text=f"{prefix}add:{reg_kw}:{sub}")

    _m_note_add = re.match(
        r"^(?:嗯|呃|那个|然后|接着|顺便|麻烦|请|帮我|给我)?[，,、\s]*"
        r"(?:在下面|在底下|下面|接下来|另外)?[，,、\s]*"
        r"(?:再|继续|又)?(?:记|写|加|添加|记录|补充)(?:一行|一句|一段|一条|一层)[，,：:\s]*(.+)$",
        s,
    )
    if _m_note_add and not has_art_prefix and not prefix and foreground_app_family() == "notepad":
        note_text = _m_note_add.group(1).strip()
        if note_text and len(note_text) <= MAX_TYPE_CHARS and not _DEICTIC_NOTE_BODY.search(note_text):
            return Intent(
                "batch",
                text=note_text,
                utility="notepad_append",
                lines=(
                    "press control+end",
                    "press return",
                    "type " + quote(note_text),
                ),
            )

    m = _ZH_PAINT_STYLE.match(s)
    if m:
        st_kw, sub = m.group(1).strip(), m.group(2).strip()
        _is_explicit_draw = bool(re.search(r"画|绘制|绘", s[m.end(1):m.start(2)]))
        _is_info_query = bool(re.search(r"(?:的历史|教程|介绍|百科|区别|特点|赏析|起源|发展|知识|技巧|视频|课程)$", s))
        if sub and len(sub) >= 1 and len(sub) <= MAX_PAINT_CHARS and not _is_info_query:
            if has_art_prefix or prefix or _is_explicit_draw or re.search(r"一[张幅朵只个条棵]", s) or _is_paint_foreground():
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

    if s in ("下一个标签页", "下个标签页", "切换下一个标签", "切换到下一个标签页", "切换到下个标签页"):
        return Intent("press", keys=("control", "tab"))
    if s in ("上一个标签页", "上个标签页", "切换上一个标签", "切换到上一个标签页", "切换到上个标签页"):
        return Intent("press", keys=("control", "shift", "tab"))
    m_close = re.fullmatch(
        r"(?:关闭|关掉|退出)(?:一下|我的|这个|那个)?\s*"
        r"(计算器|记事本|画图|画板|浏览器|微软浏览器|谷歌浏览器|火狐浏览器|火狐|edge(?:浏览器)?|chrome(?:浏览器)?|firefox|"
        r"ego(?:浏览器)?|豆包(?:浏览器)?|word|excel|ppt|powerpoint|wps|vscode|微信|wechat|"
        r"资源管理器|文件资源管理器|终端|powershell|cmd|任务管理器|进程管理器)",
        s,
        re.I,
    )
    if m_close:
        app = m_close.group(1).strip()
        return Intent("batch", text=app, lines=("close " + quote(app),))
    # Try exact phrase after "打开/启动/运行" or "切换到/切到/切回/回到/转到" (preserves names like "新建文件夹" or full paths).
    def _resolve_open_name(raw: str) -> str | None:
        if raw.lower() in _ZH_SITE_URLS:
            return _ZH_SITE_URLS[raw.lower()]
        if _is_simple_zh_open_target(raw):
            return raw
        if raw.endswith("浏览器") and len(stem := raw[:-3].strip()) >= 2 and _is_simple_zh_open_target(stem):
            return stem
        return None

    m_raw_open = re.fullmatch(r"(?:再)?(?:打开|启动|运行)\s*(?:一下|我的|这个|那个)?\s*(.+)", s)
    if m_raw_open:
        if resolved := _resolve_open_name(m_raw_open[1].strip()):
            return Intent("open", text=resolved)
    m_switch = re.fullmatch(r"(?:再)?(?:切换到|切换回|切到|切回|回到|转到)\s*(?:一下|我的|这个|那个)?\s*(.+)", s)
    if m_switch:
        sw_name = m_switch[1].strip()
        if (
            not re.search(r"标签页|标签|窗口|桌面|输入法|模式|静音|暗色|深色|浅色|中文|英文|上一个|下一个|上个|下个|刚才|前面|后面|顶部|底部|开头|结尾", sw_name)
        ):
            if resolved := _resolve_open_name(sw_name):
                return Intent("open", text=resolved)
    m = _ZH_OPEN.match(s)
    if m:
        name = re.sub(r"^(?:那个|这个|一下)\s*", "", m[1].strip())
        if resolved := _resolve_open_name(name):
            return Intent("open", text=resolved)
        return None
    low_s = s.lower()
    if low_s in _ZH_OPEN_EXACT:
        return Intent("open", text=_ZH_SITE_URLS.get(low_s, s))

    m = _ZH_TIMED_SCROLL.match(s)
    if m:
        secs = _parse_zh_duration_s(m.group("dur"))
        if secs is not None and 1.0 <= secs <= 120.0:
            sign = 1 if m.group("dir") == "下" else -1
            if m.group("slow") or m.group("slow2"):
                step_ms, dy = 500, sign * 120
            elif m.group("fast") or m.group("fast2"):
                step_ms, dy = 300, sign * 360
            else:
                step_ms, dy = 500, sign * 240
            count = max(1, int(round(secs * 1000.0 / step_ms)))
            return Intent("timed_scroll", dy=dy, count=count, duration_ms=int(round(secs * 1000.0)))

    m = _ZH_SCROLL.match(s)
    if m:
        sign = 1 if m.group(1) == "下" else -1
        count = m.group("count")
        notches = 1 if m["small"] else DEFAULT_NOTCHES
        if m.group("more") and not count and not m["small"]:
            notches = DEFAULT_NOTCHES
        if count:
            notches = _ZH_COUNTS[count] if count in _ZH_COUNTS else int(count)
        notches = max(1, min(MAX_NOTCHES, notches))
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    if s in (
        "暂停", "暂停一下", "暂停播放", "暂停视频", "把视频暂停", "先暂停", "先暂停一下",
        "播放", "继续播放", "恢复播放", "恢复视频", "播放视频", "接着放",
    ):
        return Intent("press", keys=("playpause",))
    if s in ("放大", "放大一点"):
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "="))
    if s in ("缩小", "缩小一点"):
        mod = "control" if sys.platform == "win32" else "cmd"
        return Intent("press", keys=(mod, "-"))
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
        r"(?:画(?:图|画)?|绘画|绘制|画完|完成)?(?:刚才的(?:画|任务|绘画))?(?:吧|啊|呀|了)?",
        phrase))


_PAINT_SHAPES = (
    r"三角形|直角三角形|等边三角形|等腰三角形|正方形|长方形|矩形|圆形|圆|椭圆形|椭圆|"
    r"菱形|梯形|平行四边形|五边形|六边形|多边形|五角星|六角星|星星|爱心|心形|箭头|直线|虚线|波浪线|笑脸|哭脸|"
    r"太阳|月亮|云朵|小房子|房子|大树|小树|花朵|玫瑰花|向日葵|小猫|小狗|小鱼|小鸟|蝴蝶|雪人|山峰|长城"
)
_PAINT_BARE_SHAPE = re.compile(
    rf"^(?:(?:一个|一只|一朵|一颗|一棵|一条|一根|一幅|一张|个)?(?:简单的|简单|大一点的|大的|小的|红色的|蓝色的|绿色的|黄色的|黑色的|彩色的|空心的|实心的)?)*(?:{_PAINT_SHAPES})$"
)


def paint_in_paint_app(text: str) -> str:
    """When Windows Paint is already foreground, turn a bare shape/subject (or onset-clipped ASR) into '画...'."""
    if not isinstance(text, str):
        return ""
    raw = text.strip().rstrip("。！!.？? ").strip()
    if not raw or len(raw) > 20 or match(raw) or shortcut(raw) or focused_edit(raw) or windows_utility(raw) or screen_annotation(raw):
        return ""
    if _PAINT_BARE_SHAPE.fullmatch(raw):
        return f"画{raw}"
    return ""


def browser_tab_action(text: str) -> str:
    """Detect deterministic browser bulk tab-close requests ('other', 'right', 'left')."""
    s = re.sub(r"[\s，。！？、,.!?]", "", (text or "").lower())
    if not s or not re.search(r"标签", s):
        return ""
    if re.search(r"记事本|微信|窗口|应用|程序", s):
        return ""
    if not re.search(r"(?:关闭|关掉|清理|清掉|清除|关了)", s):
        return ""
    if re.search(r"(?:其他|其它|别的|多余|其余|剩下以外|除此以外)", s):
        return "other"
    if re.search(r"(?:右侧|右边|下方|下面|以下)", s):
        return "right"
    if re.search(r"(?:左侧|左边|上方|上面|以上)", s):
        return "left"
    return ""


def self_ui_action(text: str) -> str:
    """Detect requests to open Freedive's own UI (hidden from capture via WDA_EXCLUDEFROMCAPTURE)."""
    raw = (text or "").strip()
    if raw.endswith(("?", "？", "吗", "吗。")) or re.match(r"^(?:怎么|如何|为什么|为啥|在哪|哪里)", raw):
        return ""
    s = re.sub(r"[\s，。！？、,.!?]", "", raw.lower())
    if not s or not re.search(r"(?:打开|展开|调出|显示|进入|切到|切换到|看下|看一下)", s):
        return ""
    if re.search(r"(?:windows|win|系统|蓝牙|wifi|网络|显示|声音|电源|edge|chrome|浏览器|记事本|画图)", s):
        return ""
    self_ref = re.search(r"(?:freedive|freedale|freefall|freeday|你自己|你的|自己|本助手|本软件|助手|飞跃)", s)
    if self_ref and re.search(r"(?:设置|配置|选项|参数|setting)", s):
        return "settings"
    if re.search(r"(?:主面板|控制台|freedive面板|freedale面板|你的面板|自己的面板)", s):
        return "panel"
    return ""


def screen_annotation(text: str) -> str:
    """Explicit on-screen guidance, separate from editing a drawing or dictating."""
    s = re.sub(r"[\s，。！？、,.!?]", "", text.lower())
    if re.fullmatch(r"(?:请|帮我|请帮我)?(?:清除|清空|取消|去掉|移除)(?:所有|全部)?(?:屏幕上?的?)?(?:标注|标记|箭头|高亮|圈选)", s):
        return "clear"
    if re.search(r"画图软件|画图里|画板|画布|绘图软件|在画图|打开画图|照片上|图片上|截图上|\bpaint\b", text, re.I) or re.match(r"(?:请)?(?:帮我)?(?:输入|写下|记下|打字|搜索|翻译|发送)", s):
        return ""
    screen = re.search(r"屏幕|桌面|界面|网页|页面|窗口|图中|图上", s)
    widget = re.search(r"按钮|按键|图标|选项|菜单|导航栏|导航|侧边栏|标题栏|状态栏|开关|输入框|搜索框|工具栏|入口|位置|标签页|卡片|提示|警告|报错|金额|价格|订单号|左侧|右侧|顶部|底部|左上角|右上角|左下角|右下角", s)
    if screen and (
        re.search(r"(?:画|绘制|标|标注|标记|贴|显示)(?:直接)?(?:在|到).{0,12}(?:屏幕|界面|页面|图)", s)
        or re.search(r"(?:在|往|到).{0,18}(?:屏幕|界面|页面).{0,8}(?:直接)?(?:画|绘制|标|标注)", s)
        or (
            "屏幕" in s
            and not re.search(r"代码|评论|回复|邮件|文章|作文|笔记|文档|日记|脚本|函数|标题|简介", s)
            and (
                re.search(r"写(?:直接)?(?:在|到).{0,12}屏幕", s)
                or re.search(r"(?:在|往|到).{0,18}屏幕.{0,8}(?:直接)?写", s)
            )
        )
    ):
        if re.search(r"爱心|心形|红心|桃心|\bheart\b", s):
            return "heart"
        if re.search(r"五角星|星星|星形|\bstar\b", s):
            return "star"
        if re.search(r"(?:圆|圈)(?:形)?|\bcircle\b", s):
            return "circle"
        if re.search(r"矩形|方框|框|\brect\b|\bbox\b", s):
            return "highlight"
        if re.search(r"箭头|\barrow\b", s):
            return "arrow"
        return "label"
    if screen and re.search(r"画(?:一?个)?(?:圆|圈)", s):
        return "circle"
    if screen and re.search(r"画(?:一?个)?(?:矩形|方框|框)", s):
        return "highlight"
    if re.search(r"箭头(?:指|标|提示)|用箭头|指给我看|给我指一下|point (?:out|to)|show me where", text, re.I):
        return "arrow"
    if re.search(r"圈出|圈起来|圈一下|画圈|圈住|用圆圈", s) and (widget or screen or '圈出' in s):
        return "circle"
    if re.search(r"高亮|框出|框起来|框选|框住", s) and (widget or screen or re.search(r"右上角|左上角|右下角|左下角", s)):
        return "highlight"
    if ((widget or screen) and re.search(r"指向|指一下|指出|标出|标注|标记|在哪|箭头|怎么点", s)) or re.search(r"该点哪|应该点哪|点哪里|哪里点", s):
        return "arrow"
    return ""


def foreground_app_family() -> str:
    """Classify the active Windows foreground window into a stable app family."""
    import sys as _sys
    if _sys.platform != "win32":
        return "general"
    try:
        import ctypes as _ct
        user32 = _ct.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "general"
        buf = _ct.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        title = buf.value.lower()
        pid = _ct.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, _ct.byref(pid))
        exe = ""
        if pid.value:
            k32 = _ct.windll.kernel32
            hproc = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if hproc:
                try:
                    pbuf = _ct.create_unicode_buffer(512)
                    plen = _ct.c_ulong(512)
                    if k32.QueryFullProcessImageNameW(hproc, 0, pbuf, _ct.byref(plen)):
                        exe = pbuf.value.lower()
                finally:
                    k32.CloseHandle(hproc)
        if exe.endswith(("\\mspaint.exe", "/mspaint.exe")):
            return "paint"
        if exe.endswith(("\\notepad.exe", "/notepad.exe")):
            return "notepad"
        if exe.endswith(("\\calculatorapp.exe", "/calculatorapp.exe", "\\calc.exe", "/calc.exe")):
            return "calculator"
        if exe.endswith(("\\chrome.exe", "/chrome.exe", "\\msedge.exe", "/msedge.exe", "\\firefox.exe", "/firefox.exe")):
            return "browser"
        if exe:
            return "general"
        if any(tok in title for tok in ("chrome", "edge", "firefox", "浏览器")):
            return "browser"
        if any(tok in title for tok in ("calculator", "计算器")):
            return "calculator"
        if any(tok in title for tok in ("paint", "画图")) and "freedive" not in title:
            return "paint"
        return "general"
    except Exception:
        return "general"


def _is_paint_foreground() -> bool:
    """True only when the active foreground window is Windows Paint (mspaint)."""
    return foreground_app_family() == "paint"


def match(text: str, *, last_scroll: tuple[float, int, int] | None = None, now: float | None = None) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    if screen_annotation(text):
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
        return _web_search(query)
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

    m = _EN_TIMED_SCROLL.match(low)
    if m:
        val = float(m.group("dur"))
        secs = val * 60.0 if m.group("unit").lower().startswith("m") else val
        if 1.0 <= secs <= 120.0:
            sign = 1 if m.group("dir").lower() == "down" else -1
            if m.group("slow") or "slow" in low:
                step_ms, dy = 500, sign * 120
            elif m.group("fast") or "fast" in low or "quick" in low:
                step_ms, dy = 300, sign * 360
            else:
                step_ms, dy = 500, sign * 240
            count = max(1, int(round(secs * 1000.0 / step_ms)))
            return Intent("timed_scroll", dy=dy, count=count, duration_ms=int(round(secs * 1000.0)))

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
    if k == "timed_scroll":
        count = max(1, intent.count)
        step_ms = max(100, int(round(intent.duration_ms / count))) if intent.duration_ms else 500
        out: list[str] = []
        for i in range(count):
            out.append(f"scroll {x} {y} {intent.dx} {intent.dy}")
            if i < count - 1:
                out.append(f"wait {step_ms}")
        return out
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
                               "the pointer is not over the screen Freedive sees.")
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
