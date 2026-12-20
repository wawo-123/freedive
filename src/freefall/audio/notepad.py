"""Interpret Mandarin commands locally without reading Notepad documents."""
import re

_SOUND = r"(?:计[时事识视师]|记[时识视])"
_APP = re.compile(
    r"^((?:请|麻烦)?(?:帮我|给我)?(?:打开|启动|用|在|切换到)(?:一下|我的)?)"
    rf"(?:{_SOUND}本|既是本|记事板)(?=软件|程序|[里中上内的记录写输新，、。！, ]|$)"
)


def repair_app_prefix(text: str) -> str:
    """An explicit application name is usable even outside Notepad."""
    return _APP.sub(r"\1记事本", text)


_WHICH = r"(?:当前(?:的)?(?:这(?:一)?[个条份段])?|这(?:一)?[个条份段]|上面(?:的)?|上一[条份段]|刚才的|选中的)"
_OBJECT = re.compile(
    r"(?P<prefix>(?:^|[，,。]\s*(?:然后|再)?|然后|接着)"
    r"(?:请|麻烦)?(?:帮我|给我)?(?:把|将|查看|选中|打开|保存|复制|撤回|撤销|删除|删掉)?"
    rf"(?:我(?:的)?)?(?P<which>{_WHICH})(?:的)?)"
    rf"(?P<sound>{_SOUND})(?P<book>本)?"
    r"(?=的?(?:文件|内容|文档|标签页)|[，,。！!、]|$|保存|复制|全选|选中|撤回|撤销|删|关|转删|不要|别)"
)
_CORRECTION = re.compile(
    rf"(?:不对[，,]?)?(?:(?:我说的?)?不是(?P<old>{_SOUND}|记事)本?[，,、。 ]*)?"
    rf"(?:我说的?是|是)(?P<new>{_SOUND}|记事)(?P<book>本)?[。！!]*"
)
_LITERAL = re.compile(r'输入|键入|打字|写|记下|记一下|记录|加一句|补充|搜索|查找|替换|改成|翻译|告诉|[「」“”"《》]')
_TIMER = re.compile(r"[计记]时器|秒表|倒计时|定时|闹钟|计时[长段表]|分钟|小时|秒|(?:开始|停止|暂停|继续|重置|结束)[计记]时")
_DESTRUCTIVE = re.compile(r"删|移除|丢弃|覆盖|清空|关闭|关掉|撤回|撤销|发送")
_NEGATIVE = re.compile(r"不要|别(?:再|去|给我|帮我)?(?:删|撤|关|清空|移除|覆盖)|不用|不许")


def _repair_object(match: re.Match) -> str:
    # "当前计时" on its own may refer to an actual stopwatch.
    if match["which"].startswith("当前") and "这" not in match["which"] and not match["book"]:
        if not re.search(r"保存|撤回|撤销|删除|复制|选中|内容|文档", match.string):
            return match[0]
    return match["prefix"] + "记事" + (match["book"] or "")


def interpret(text: str) -> tuple[str, str]:
    """Return the caption and an optional clarification that stops dispatch."""
    if _TIMER.search(text) or _LITERAL.search(text):
        return text, ""
    correction = _CORRECTION.fullmatch(text)
    if correction:
        # An explicit correction in the opposite direction is equally valid.
        if correction["new"] in ("计时", "记时") and not correction["book"]:
            if correction["old"] != "记事":
                return text, "你说的是「记事」还是「计时」？请补充操作，未重做上条指令。"
            word = "计时"
        else:
            word = "记事本" if correction["book"] else "记事"
        if correction["old"] and correction["old"] != "记事" and word == "记事":
            text = text[:correction.start("old")] + "计时" + text[correction.end("old"):]
        end = correction.end("book") if correction["book"] else correction.end("new")
        text = text[:correction.start("new")] + word + text[end:]
        return text, f"理解为「{word}」。未重做上条指令，请补充要做的操作。"
    if re.fullmatch(rf"(?:{_SOUND}|记事)[，,。！!]*", text):
        if not text.startswith("计时"):
            text = "记事" + text[2:]
        return text, "你指的是记事本里的文字，还是要开始计时？请补充操作。"
    # Only repair a command object at the beginning of a clause.
    corrected = _OBJECT.sub(_repair_object, text)
    if _NEGATIVE.search(text) and _DESTRUCTIVE.search(text) and re.search(rf"{_SOUND}|记事", text):
        return corrected, "听到了否定指令，未修改记事本。"
    changed = corrected != text
    if re.search(r"记事本?(?:转)?删出去", corrected) or (changed and _DESTRUCTIVE.search(text)):
        if re.search(r"删|移除|清空|关", text):
            return corrected, "未操作。要删除文字、关闭标签页，还是删除文件？请说清目标。"
        if re.search(r"撤回|撤销", text):
            return corrected, "未操作。要撤销上一步编辑，还是恢复某段文字？"
        return corrected, "未操作。请说清要处理的记事和具体操作。"
    return corrected, ""
