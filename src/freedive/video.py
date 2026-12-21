"""Video editing vocabulary shared by the Windows client and the planner.

Only complete, unambiguous utterances may use the shortcut lane. Map a small
set of known commands, never arbitrary text from a keymap into key presses.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

APPS = {"jianying": "剪映专业版", "capcut": "CapCut", "premiere": "Premiere Pro",
        "resolve": "DaVinci Resolve", "shotcut": "Shotcut", "kdenlive": "Kdenlive"}
# Replay only fixed editing operations whose full meaning was already compiled
# into whitelisted commands. Free text, coordinates, field values and risky
# edits never become macros. The current keymap is checked again on use.
MACRO_MAX = 16
# Replay is limited to navigation. Explicit one-off shortcuts remain unchanged.
NAVIGATION_OPS = frozenset({
    "locateFirstFrame", "locateLastFrame", "prevCutPoint", "nextCutPoint",
    "prevTimeMark", "nextTimeMark", "prevFrame", "nextFrame", "quicklyAdjustZoomFit",
    "zoomIn", "zoomOut",
})
_ROUTINE_PREFIX = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我)?(?:在|用)剪映(?:专业版)?(?:[里中][，,]?|[，,])"
    r"(?P<verb>执行|运行|重放|回放|重复|保存|记住|列出|查看)(?:一下)?"
    r"(?P<last>刚才的|上次的)?(?:快捷)?流程[，,：:]?"
)
_ROUTINE_NAME = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_-]{1,24}")
# Terminal task notes carry the accepted result, distinct from a tentative
# 'done' command which may still be rejected or superseded by a correction.
RESULT = "模型复核 · "
QUESTION = "请补充 · "
# JianyingPro 10.1. These are allowed alternatives, not default bindings.
KEYS = {
    "locateFirstFrame": ("home",), "locateLastFrame": ("end",),
    "prevFrame": ("left",), "nextFrame": ("right",),
    "prevCutPoint": ("up",), "nextCutPoint": ("down",),
    "prevTimeMark": ("option+shift+m",), "nextTimeMark": ("shift+m",),
    "togglePlay": ("space",), "speedPlayPause": ("k",),
    "cutoff": ("control+b", "control+k"), "mark": ("m",),
    "undo": ("control+z",), "redo": ("control+shift+z", "control+y"),
    "zoomIn": ("control+=", "="), "zoomOut": ("control+-", "-"),
    "quicklyAdjustZoomFit": ("shift+z",),
}
PHRASES = {
    "locateFirstFrame": "回到开头|回到视频开头|回到视频的开头|跳到视频开头|播放头回到开头|把播放头移到时间线开头|回到片头|回到起点|回到开头位置|回到第一帧|跳到开头|回到最开始|回到时间线开头",
    "locateLastFrame": "跳到结尾|跳到视频结尾|跳到视频的结尾|跳到最后一帧|跳到末尾|跳到片尾|到最后一帧|回到片尾|跳到时间线末尾",
    "prevFrame": "上一帧|前一帧", "nextFrame": "下一帧|后一帧",
    "prevCutPoint": "上一个切点|上个剪辑点|上一个剪辑点|上个切点",
    "nextCutPoint": "下一个切点|下个剪辑点|下一个剪辑点|下个切点",
    "prevTimeMark": "上一个标记|上个标记点", "nextTimeMark": "下一个标记|下个标记点",
    "togglePlay": "播放暂停|切换播放|切换播放暂停|播放|开始播放|继续播放|预览一下|播放预览",
    "speedPlayPause": "暂停|暂停播放|暂停预览",
    "cutoff": "切一刀|剪一刀|切开|分割|分割一下|分割片段|切分|切分片段|分割选中片段|分割当前片段",
    "mark": "打个点|打点|添加标记|打个标记|打标记|加个标记|添加标记点|打一个标记",
    "undo": "撤销|撤销上一步|撤回上一步|撤销一下", "redo": "重做|恢复上一步|取消撤销",
    "zoomIn": "放大时间线|时间线放大|放大轨道", "zoomOut": "缩小时间线|时间线缩小|缩小轨道",
    "quicklyAdjustZoomFit": "适配时间线|显示完整时间线|显示全部时间线|时间线自适应",
}
_NAMES = {v: k for k, vs in PHRASES.items() for v in vs.split("|")}
_DIGITS = dict(zip("一二三四五六七八九十两", [*range(1, 11), 2]))
_FOLLOW = re.compile(r"^(?:再|接着|然后|继续|另外|补充|改成|改为|换成|不对|先不要|撤回|刚才|上一|这段|这一段|那段|把刚才|还是|先别|不要|别再)")
_DOMAIN = re.compile(r"剪映|剪辑|时间线|轨道|片段|字幕|转场|播放头|关键帧|片头|片尾|分割|切一刀|打标记|画面|音量|静音|原声|磨皮|降噪|音频|剪掉|裁掉|缩放|画中画|特效|锐化|亮度|饱和度|对比度|素材|视频|音轨|配乐|帧|裁剪|淡入|淡出|变速|倍速|导出|预览|调色|卡点|蒙版|滤镜|秒|旁白")
RISK = re.compile(r"删|移除|剪掉|清空|覆盖|替换|导出|发布|分享|上传|发送|付费|购买|裁掉|去掉|丢弃|清除|剪去|剪除|export|publish|overwrite|delete", re.I)
_NEGATED_RISK = re.compile(r"(?:不要|不用|禁止|别|无需|不准)(?:再|自动)?(?:导出|删除|发布|分享|上传|覆盖)")



def risky(text: str) -> bool:
    return bool(RISK.search(_NEGATED_RISK.sub("", text)))


def risk_context(previous: str, text: str) -> str:
    """Keep confirmation required after a correction and show the latest wording."""
    if risky(text):
        return text[:120]
    if previous:
        return previous[:55] + "，最新补充为 " + text[:60]
    return previous


def answer(text: str) -> bool:
    return bool(re.fullmatch(r"(?:就|用|选|选择|就用)?(?:左边|右边|中间|白色|黑色|黄色|红色|蓝色|是的|对的|没错|"
                             r"第?[0-9一二两三四五六七八九十]+(?:个|段|条|号|行)?)(?:那个|的)?[。.!！]?", text.strip()))


def incomplete(text: str) -> bool:
    """Give a speaker an extra pause after an unfinished connector or time range."""
    return bool(re.search(r"(?:然后|接着|再把|并且|同时|再给|再帮我|接下来|在第|从第?|到第|先把|把这段|改成|字幕写|再|把|从.{1,10}秒到)[，,。.\s]*$", text[-32:]))


def followup(text: str) -> bool:
    return bool(_FOLLOW.match(text.strip()))


def named_editor(text: str) -> bool:
    """Only an explicit destination can bring a minimized editor forward."""
    return bool(re.match(r"^(?:请|麻烦)?(?:帮我|给我)?(?:在|用)剪映(?:专业版)?(?:里|中|，|,)(?=.+)", text.strip()))


def relevant(text: str) -> bool:
    return bool(_DOMAIN.search(text) or operations(text) or followup(text))


def operations(text: str) -> list[str]:
    if not text or len(text) > 120 or any(c in text for c in "？?\r\n"):
        return []
    s = re.sub(r"[ \t]", "", text).rstrip("。.！!")
    s = re.sub(r"^(?:请|麻烦)?(?:帮我|给我)?(?:(?:在|用)?剪映(?:专业版)?[里中]?[，,]?)?(?:先)?", "", s)
    s = s.removeprefix("再")
    parts = re.split(r"(?:[，,、；;。]+(?:然后|接着|最后)?再?|然后再?|接着再?|最后再?|再(?=往|向|回到|打|切|剪一刀|分割|跳到|播放|暂停|加个))", s)
    result = []
    for part in parts:
        part = re.sub(r"^(?:帮我|给我)?(?:在这里|在这儿|在当前位置|在播放头处|这里|在这)", "", part)
        part = re.sub(r"^(?:跳到|移动到|定位到)(?=上|下)", "", part)
        move = re.fullmatch(r"(?:往|向)(前|后)(?:移动|移|走|挪|跳)?([一二两三四五六七八九十]|\d{1,2})帧", part)
        if move:
            n = _DIGITS.get(move[2]) or int(move[2])
            if not 1 <= n <= 10:
                return []
            result.extend(["nextFrame" if move[1] == "后" else "prevFrame"] * n)
        elif part in _NAMES:
            result.append(_NAMES[part])
        else:
            return []
    # Never execute just a matched prefix. Playback must be the final step.
    if (len(result) > MACRO_MAX or "togglePlay" in result[:-1] or result.count("cutoff") > 1
            or result.count("mark") > 1):
        return []
    return result


def routine_request(text: str) -> tuple[str, str] | None:
    """Recognize the whole spoken request. Never run a partial match."""
    if not isinstance(text, str) or "流程" not in text:
        return None
    cleaned = re.sub(r"[ \t]", "", text.strip()).rstrip("。.!！")
    match = _ROUTINE_PREFIX.match(cleaned)
    if not match:
        return None
    name = cleaned[match.end():]
    verb = match["verb"]
    if verb in ("列出", "查看"):
        return ("list", "") if not name and not match["last"] else ("invalid", "")
    if not name and match["last"] and verb in ("重复", "重放", "回放", "执行"):
        return "run", "刚才"
    if (name[:1], name[-1:]) in (("《", "》"), ("“", "”"), ('"', '"')):
        name = name[1:-1]
    if not _ROUTINE_NAME.fullmatch(name) or risky(name) or name.endswith(("吗", "么")):
        return "invalid", ""
    if verb in ("保存", "记住"):
        return ("save", name) if name != "刚才" else ("invalid", "")
    return "run", name


def navigation_lines(editor: Editor, ops) -> tuple[str, ...]:
    """Use the current validated bindings. Never interpret a stored line."""
    if (editor.app != "jianying" or not isinstance(ops, (list, tuple))
            or not 1 <= len(ops) <= MACRO_MAX
            or any(not isinstance(op, str) or op not in NAVIGATION_OPS
                   or editor.keys.get(op) not in KEYS[op] for op in ops)):
        raise ValueError("invalid navigation sequence")
    return tuple("press " + editor.keys[op] for op in ops)


def routine_lines(editor: Editor, text: str, data) -> tuple[str, ...]:
    if (not isinstance(data, dict) or set(data) != {"title", "ops"}
            or routine_request(text) != ("run", data["title"])):
        raise ValueError("invalid routine reference")
    return navigation_lines(editor, data["ops"])


@dataclass(frozen=True)
class Editor:
    scope: str
    app: str
    keys: dict[str, str]

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or not isinstance(data.get("app"), str) or data["app"] not in APPS or not re.fullmatch(
                "[a-f0-9]{32}", data["scope"] if isinstance(data.get("scope"), str) else ""):
            raise ValueError("invalid video editor")
        keys = data.get("keys", {})
        if not isinstance(keys, dict) or any(k not in KEYS or v not in KEYS[k] for k, v in keys.items()):
            raise ValueError("invalid editor shortcuts")
        return cls(data["scope"], data["app"], keys if data["app"] == "jianying" else {})

    def lines(self, text):
        ops = operations(text)
        if not ops or not all(op in self.keys for op in ops):
            return ()
        return tuple("press " + self.keys[op] for op in ops)

    def instructions(self):
        shortcuts = ", ".join(f"{k}={v}" for k, v in self.keys.items()) or "unknown, use visible controls"
        return (
            f"Video editor: {APPS[self.app]}. Current bindings: {shortcuts}.\n"
            "Work only in this editor. Treat the latest user correction as overriding earlier steps. "
            "Use note \"步骤 1/3 · ...\" for a concise progress update and record the remaining subgoals. "
            "Execute the task, never just promise it. Check the selected clip, track, playhead, focus and "
            "project before acting. Inspect small controls and timecodes. Do not assume FPS, zoom scale or "
            "shortcut defaults. Never guess a frame by clicking a proportional position. "
            "For a range, preserve the original timebase, cut the later boundary first when needed, "
            "then the earlier one. Splitting is not deleting. Verify selection before removal. "
            "For numeric fields, double-click to select, verify the selection, type the number, "
            "then commit with Enter and check the displayed value. Prefer inspect over moving the mouse. "
            "Only take one editing action per observation. Verify the timecode/selection/clip change "
            "on the next screenshot. Do not repeat an uncertain edit. If the target or result is ambiguous, "
            "ask a short specific question in Chinese using say alone. Do not export, overwrite, delete "
            "or share without explicit instruction. Report done only after observing every requested effect."
        )
