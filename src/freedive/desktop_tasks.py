"""Local, explicit desktop destinations shared by dictation and typed commands."""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import quote

APPS = {"chatgpt": "ChatGPT", "antigravity": "Antigravity", "deepseek": "DeepSeek Harness"}
_NAMES = {
    "chatgpt": r"chat[\s-]*g[\s-]*p[\s-]*t|codex|查特\s*GPT",
    "antigravity": r"anti[\s-]*gravity|反重力|安提格拉维蒂",
    "deepseek": r"deep[\s-]*seek(?:[\s-]*harness)?|深度求索|深度搜索助手|dsh",
}
_TARGET = "|".join(f"(?P<{key}>{value})" for key, value in _NAMES.items())
_PREFIX = re.compile(
    rf"^(?:请|麻烦)?\s*(?:帮我)?\s*(?:把任务)?(?P<verb>交给|转给|发给|发送给|让|用|问问|问|请|叫|打开|启动|填入|草拟|@|ask\s+|open\s+)?"
    rf"\s*(?:一下)?\s*(?:{_TARGET})(?![a-z0-9])(?:桌面版|客户端|应用)?(?P<rest>.*)$", re.I | re.S)
_SUFFIX = re.compile(rf"^(?:请)?把(.+?)(?:交给|发给|转给)\s*(?:{_TARGET})(?:处理|执行)?[。！]?$", re.I)
_SEP = " \t:：，,、"


@dataclass(frozen=True)
class DesktopTask:
    app: str
    prompt: str
    submit: bool

    @property
    def name(self) -> str:
        return APPS[self.app]

    @property
    def uri(self) -> str:
        base = {"chatgpt": "codex://threads/new", "antigravity": "antigravity://open",
                "deepseek": "dsh://open"}[self.app]
        if self.prompt and self.app == "chatgpt":
            return base + "?prompt=" + quote(self.prompt, safe="")
        return base

    @property
    def summary(self) -> str:
        if not self.prompt:
            return f"打开 {self.name}"
        destination = self.name + (" 新会话" if self.app == "deepseek" else "")
        return f"{'提交给' if self.submit else '填入'} {destination} · {self.prompt}"


# Only repair homophones inside an explicit destination + message instruction.
# A literal message can itself contain app names, commands or a trailing "交给...".
_ANTI_DRAFT = re.compile(
    rf"^(?:请|麻烦)?\s*(?:帮我|给我|我让你)?\s*"
    rf"(?:打开|启动|切换到|切到|转到|去到|到|倒|去|在|往|进入|open\s+)\s*(?:一下)?\s*(?:我的|我这个|这个)?\s*"
    rf"(?:{_NAMES['antigravity']}|反中立|反众力|反重利)(?![a-z0-9])\s*"
    r"(?:桌面版|客户端|应用)?(?:的)?(?:界面|窗口|页面|聊天框|对话框|输入框)?(?:里面|里|中|上|内)?(?:的?输入框(?:里|内|中)?)?"
    r"[\s,，、。:：]*(?:(?:然后|并且|并|再|帮我|直接)[\s,，、]*){0,3}"
    r"(?P<action>(?:跟|和|对)[它他她]说|告诉[它他她]|输入(?!框)|键入|打字|填入|写下|发送给[它他她]|发送|提交)"
    r"(?:(?:一段文字|一段话|一句话|以下内容|文字|一下)(?=[\s,，、。:：]|$))?(?P<body>.*)$", re.I | re.S)


def antigravity_message(text: str) -> DesktopTask | None:
    m = _ANTI_DRAFT.fullmatch(text.strip())
    if not m:
        return None
    body = m["body"].lstrip(_SEP + "。")
    return DesktopTask("antigravity", body, bool(body) and m["action"].startswith(("发送", "提交")))


def parse_desktop_task(text: str) -> DesktopTask | None:
    value = text.strip()
    if message := antigravity_message(value):
        return message
    match = _SUFFIX.fullmatch(value)
    if match and match[1].strip() == "任务":
        match = None
    if match:
        prompt = match[1].strip(_SEP)
        submit = True
    else:
        match = _PREFIX.fullmatch(value)
        if not match:
            return None
        verb = (match["verb"] or "").strip().lower()
        if not verb and value.startswith("请"):
            verb = "请"
        rest = match["rest"]
        if not verb and rest.strip() not in ("", "。", "！") and not rest.lstrip().startswith(("：", ":", ",", "，")):
            return None
        prompt = rest.lstrip(_SEP)
        if prompt in ("。", "！"):
            prompt = ""
        if verb in ("打开", "启动", "open") and match["antigravity"]:
            # An unrecognized continuation of "open" must never silently become
            # a submission, especially if ASR changed the dictation verb.
            if prompt.strip("。！!.") in ("输入框", "的输入框", "聊天框", "的聊天框", "对话框"):
                return DesktopTask("antigravity", "", False)
            if not re.match(r"^(?:然后|并且|并)?(?:让它|请它|发送|提问)", prompt):
                return DesktopTask("antigravity", prompt, False)
        if verb in ("打开", "启动", "open"):
            prompt = re.sub(r"^(?:然后|并且|并)?(?:让它|请它|告诉它|输入|发送|提问)\s*[:：]?", "", prompt).strip()
        submit = verb not in ("填入", "草拟")
    key = next(key for key in APPS if match[key])
    return DesktopTask(key, prompt, bool(prompt) and submit)
