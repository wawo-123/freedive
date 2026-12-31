"""Cheap, local checks on what a hands-free transcript can safely submit.

These rules only delay or discard a suspected fragment. They never invent a
command or rewrite a missing word. The final transcript still goes through the
existing guards and the normal intent routing.
"""
from __future__ import annotations

import re


_EDGE = re.compile(r"[\s,，。.!！?？、;；:：\u200b-\u200d\u2060\u2063]+")
_POLITE = re.compile(r"^(?:那|呃|嗯|哦)?(?:请|麻烦|帮我|给我|可以|能不能|那你|你)?")
_FILLER = frozenset({"啊", "嗯", "哦", "呃", "哎", "喂", "哈", "嘿", "嘶", "嗯哼", "好的", "呃嗯", "咳", "咳咳"})

# A trailing verb without its target is not a command. Full phrases such as
# “点击” and “双击” take precedence at the instant-command router.
_PENDING = frozenset({
    "打开", "启动", "运行", "开启", "关闭", "关掉", "进入", "退出", "查找", "搜索",
    "点击", "单击", "双击", "右击", "右键", "右键点击", "点", "点一下", "点开", "按", "按一下",
    "按下", "切换到", "切到", "切换", "选择", "选中", "输入", "键入", "打字", "发送给",
    "交给", "转给", "保存到", "移动到", "拖到", "删除", "查找一下", "搜索一下",
    "点击一下", "双击一下", "点开一下", "输入一下", "打开一下", "启动一下",
    "把任务交给", "把任务发给", "把任务转给", "任务交给", "任务发给",
    "请", "帮我", "给我", "然后", "接着", "再把", "再", "去", "在", "把", "将", "对",
})
_BARE = frozenset({"一下", "一个", "这个", "那个", "它", "这里", "那里", "刚才", "这些", "那些", "我的"})
_PAINT_WITHOUT_SUBJECT = re.compile(
    r"^(?:(?:请|帮我|给我)?(?:直接|自由|多轮|自主)运[笔比]|(?:画|绘)(?:图|画)?)(?:一下|吧|啊)?$")
_PAINT_VERB_NO_OBJECT = re.compile(
    r"^(?:请|帮我|给我)?(?:用)?(?:自由运[笔比]|直接|多轮|自主)?(?:画图|绘画|运[笔比])(?:一下|吧|啊)?$")
# “画一朵”“画一个” names a quantity but still no subject.  A complete brief
# such as “画一朵粉色的玫瑰花” does not match.
_PAINT_QUANTITY = re.compile(
    r"^(?:(?:请|帮我|给我)?(?:用自由运笔|自由运笔|直接|多轮|自主)?(?:画|绘))"
    r"(?:一|两|三|几|这|那)?(?:朵|个|只|条|张|幅|棵|座|辆|台|件|片|块|颗|枚|杯|盘|本|双|套)"
    r"(?:一下|吧|啊)?$")


def _compact(text: str) -> str:
    return _EDGE.sub("", text or "")


def filler_only(text: str) -> bool:
    """A hum/cough caught by continuous listening; never filter actual dictation."""
    norm = _compact(text)
    if not norm:
        return True
    if norm in _FILLER or bool(re.fullmatch(r"[嗯啊呃哦咳]{2,8}", norm)):
        return True
    return bool(re.fullmatch(
        r"(?:嗯|啊|呃|哦|哎|喂|哈|嘿|嘶|对|好|咳|那个|这个|就是){1,4}",
        norm,
    )) and not re.fullmatch(r"(?:好|对|行|这个|那个)", norm)


def pending_utterance(text: str) -> bool:
    """True when the final transcript still ends in a command missing its target.

    Uses a small set of common verbs rather than trying to predict an arbitrary
    sentence. The caller may keep listening and replace the transcript with the
    completed one; no task is launched from this provisional result.
    """
    raw = _compact(text)
    if not raw:
        return False
    if (_PAINT_WITHOUT_SUBJECT.fullmatch(raw) or _PAINT_QUANTITY.fullmatch(raw)
            or _PAINT_VERB_NO_OBJECT.fullmatch(raw)):
        return True
    s = raw
    # Strip common politeness at the start but keep it at the end as a possible
    # prefix (“打开”“帮我”).  Only a few passes: never rewrite a long brief.
    for _ in range(2):
        m = _POLITE.match(s)
        if not m or m.end() == 0:
            break
        rest = s[m.end():]
        if rest:
            s = rest
    if s in _PENDING or s in _BARE:
        return True
    # A bare standalone number ("一百", "100") with no verb/operator is an ASR cut-off fragment.
    if re.fullmatch(r"[0-9零〇一二两三四五六七八九十百千万亿点.]+", s):
        return True
    # Trailing math operator or single bare number after calc/type verb ("计算58+", "算一下38×", "输入58×", "计算一下58").
    if re.search(
        r"(?:计算(?:一下)?|算(?:一下|一算|下)?|输入|键入)\s*[0-9零〇一二两三四五六七八九十百千万亿.]+\s*[+\-*/×÷加减乘除]$",
        s,
    ):
        return True
    if re.fullmatch(
        r"(?:请|帮我|给我)?(?:计算(?:一下)?|算(?:一下|一算|下)?)\s*[0-9零〇一二两三四五六七八九十百千万亿.]+",
        s,
    ):
        return True
    if re.search(r"(?:输入(?!框)|键入|打字|记下|写下|查找|搜索|翻译|听写).+", s):
        return False
    if s.endswith(("交给", "发给", "转给", "保存到", "然后", "并且", "接着")):
        return True
    # Truncated app prefix or incomplete follow-up verb ("关闭计", "打开记事", "打开计算器计算", "打开画图画一只", "打开微信给").
    if re.fullmatch(
        r"(?:请|帮我|给我)?(?:打开|启动|关闭|关掉|退出|切换到|切到)(?:一下|我的|那个|这个)?"
        r"(?:计|记|记事|计算|画|浏|浏览|微|设|终|任|资源|控制|邮|电|音|视|文)",
        s,
    ):
        return True
    if re.fullmatch(
        r"(?:请|帮我|给我)?(?:打开|启动|用|在)(?:一下|我的)?(?:计算器|记事本|画图|画板|浏览器|微信)"
        r"(?:里|中)?(?:然后|并|再)?(?:计算|算|画|绘|写|记|记录|搜|搜索|找|发|输入|画一[个只朵张条棵座]|写一[个句段行]|给)(?:一下)?",
        s,
    ):
        return True
    if re.fullmatch(
        r"(?:请|帮我|给我)?(?:在)?(?:桌面|这里|那里|屏幕|文件夹)?(?:上|里|中)?(?:把|将)(?:桌面|这里|那里|屏幕|文件夹)?(?:上|里|中)?的?"
        r"(?:(?:那个|这个)?(?:文件|东西|图片|照片|窗口|内容|文字|任务))?",
        s,
    ):
        return True
    if re.fullmatch(r"(?:请|帮我|给我)?把任务(?:发给|交给|转给)[\u4e00-\u9fff]{1,3}", s):
        return True
    # Clipped travel/chat fragment with no desktop/UI verb ("要去成都", "明天要去北京").
    if re.fullmatch(r"(?:我|我们)?(?:明天|今天|后天|下周|马上|准备|打算)?要去[\u4e00-\u9fff]{2,6}", s):
        return True
    if re.fullmatch(r"(?:打开|启动|进入|查找|搜索)(?:我|你|他|她|它)?的?", s):
        return True
    # Last clause in a chain, after a comma or conjunction. Do not flag a
    # whole detailed drawing brief or a quoted literal just because it contains a verb.
    if len(s) <= 28 and re.search("打开|画|绘|点击|切换|然后|接着|并且|选中|拖|之后|以后", s):
        last = re.split(r"(?:然后|接着|并且|再|并|之后|以后)", s)[-1]
        last = last.lstrip("，,、；; ")
        if last in _PENDING:
            return True
        if last.endswith(("的", "和", "跟", "与")):
            return True
    return False


def app_pause(text: str) -> bool:
    """Give a short launch prefix room for the following verb after a comma."""
    return bool(re.fullmatch(
        r"(?:请|帮我|给我|麻烦)?(?:打开|启动|用|在)(?:一下|我的)?"
        r"(?:计[算断]|计算器|记事本|浏览器|画图|任务管理器|everything|反重力|antigravity|chatgpt|deepseek(?:harness)?)"
        r"(?:里|中|然后|再|计算|算一下|搜索|输入)?", _compact(text), re.I))
