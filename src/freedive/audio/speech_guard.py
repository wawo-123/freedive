"""Reject ambiguous *spoken commands* before local shortcuts, handoff or planning."""
import re


_LITERAL = re.compile(
    r"输入(?!框)|键入|打字|听写|记下|记录|写下|写上|搜索|查找|翻译|替换|改成|字幕写|标题写|[「“《\"]"
)
_REPEATED_APP = re.compile(
    r"(计算器|计时器|画图|自由运笔|记事本|浏览器|剪映|chatgpt|antigravity|deepseek(?:harness)?)\1{2,}", re.I)
_DRAW_MATH = re.compile(
    r"(?:自由|直接|多轮)运[笔比](?:来|帮我|去|用)?(?:计算(?!器)|算一下|算算)|"
    r"(?:计算|算一下)(?:[0-9一二两三四五六七八九十百千零加减乘除以点去上×÷+*/.=-]+)"
    r"(?:用|使用)?(?:自由|直接|多轮)运[笔比](?:画图)?$"
)
_NUMBER = r"[0-9一二两三四五六七八九十百千万零]"
_BAD_OPERATOR = re.compile(rf"{_NUMBER}(?:减剧|减句|减具|成以){_NUMBER}")
_PROMPT_ECHO = (
    "记事本输入框浏览器画图", "记事本输入框画图浏览器", "简体中文标点符号记事本",
    "浏览器画图运笔时间线", "chatgptantigravitydeepseekharness",
    "时间线播放头帧三帧五帧", "剪映时间线播放头分割片段", "打开记事本画图计算器浏览器搜索",
)


def is_broadcast_hallucination(text: str) -> bool:
    """Match standalone video-outro phrasing, never text inside a request."""
    edge = "。．.！!？?，,、;；:：…~～—\\-()（）【】[]「」『』“”\\\"'"
    s = re.sub(r"[\s\u200b-\u200f\u2060\ufeff]+", "", text).casefold().strip(edge)
    # Whisper occasionally emits Traditional Chinese for a short Mandarin
    # clip. Only these phrases are compared, so no general-purpose conversion
    # is needed. Keep the user's original transcript unchanged on screen.
    for traditional, simplified in (
        ("歡迎", "欢迎"), ("訂閱", "订阅"), ("頻道", "频道"), ("觀看", "观看"),
        ("感謝", "感谢"), ("請", "请"), ("讚", "赞"), ("點", "点"), ("轉發", "转发"),
        ("記得", "记得"), ("關註", "关注"), ("關註", "关注"), ("再見", "再见"),
        ("打賞", "打赏"), ("收藏", "收藏"), ("分享", "分享"),
    ):
        s = s.replace(traditional, simplified)
    s = re.sub(r"^thanks?(?:you)?(?:for)?watching(?:thisvideo)?$", "谢谢观看", s)
    s = s.replace("amara.org", "字幕由amara制作")
    if re.search(r"(?:字幕(?:由|制作|提供|翻译|组)|中文字幕).*(?:amara|社区|提供|制作|志愿|翻译|校对)|^字幕由", s):
        return True
    if not s or len(s) > 160:
        return False
    parts = [p.strip(edge) for p in re.split(r"[。！!？?\n]+", s) if p.strip(edge)]
    if not parts or len(parts) > 4:
        return False

    def full(part: str, pattern: str) -> bool:
        return re.fullmatch(pattern, part) is not None

    channel = r"(?:我的|我们的|这个|本)?(?:频道|栏目|账号|直播间|视频号|作品)?"
    invite = (
        r"(?:欢迎(?:大家)?(?:订阅|关注|点赞|收看|收听)(?:[和与并、]?(?:订阅|关注|点赞|收看|收听)){0,3}|记得(?:订阅|关注|点赞|三连)(?:[和与并、]?(?:订阅|关注|点赞|三连)){0,3}|"
        r"请(?:不吝)?(?:大家)?(?:订阅|关注|点赞|转发|打赏)|求(?:订阅|关注|点赞|三连)|"
        r"喜欢(?:的话|的)?请?(?:点赞|关注|订阅|转发)|一键三连|素质三连|"
        r"点个?(?:赞|关注)|加个?关注|不要忘了?(?:订阅|关注|点赞))"
    )
    closing = (
        r"(?:谢谢(?:大家|您|你的)?(?:观看|收看|收听|支持)|"
        r"感谢(?:大家|您|你的)?(?:观看|收看|收听|支持|关注)|"
        r"下期(?:节目)?(?:再见|见)|我们下期再见|下次再见|再见|拜拜|谢谢)"
    )
    tail = r"(?:(?:谢谢|感谢)(?:大家|您|你的)?(?:观看|收看|收听|支持)|(?:我们)?下期(?:节目)?再见|下次再见)"
    verbs = r"(?:一键|素质)?(?:点赞|关注|订阅|转发|收藏|打赏|分享|三连)"
    joined = verbs + r"(?:(?:和|与|并|、|加上|加)?" + verbs + r"){1,4}"
    # A part may contain a conventional ending as well as the call-to-action.
    phrase = (
        rf"(?:(?:{tail}[，,]?)?(?:{invite}{channel}|{joined})(?:[，,]?{tail})?"
        rf"|(?:{tail})(?:[，,]?(?:{tail}))?"
        rf"|(?:{tail})(?:[，,]?(?:请|欢迎|记得))?{joined}"
        rf"|(?:欢迎|记得|喜欢.{{0,4}}|请(?:不吝)?)?{joined})"
    )
    # Only an utterance made wholly from closing vocabulary is discarded.
    # "请订阅" or "谢谢" alone remain legitimate speech.
    # "谢谢收看，我们下期再见" contains two independent conventional endings.
    # A lone "谢谢"/"再见" is ordinary speech, not a hallucinated sign-off.
    return all(full(part, phrase) for part in parts) and any(
        re.search(r"观看|收看|收听|欢迎|记得|不要忘了|再见|三连|订阅我的|订阅这个|关注我的|点赞", part)
        for part in parts
    ) and any(re.search(r"欢迎|观看|收看|收听|下期|三连|不要忘了|我的频道|喜欢|不吝|谢谢", part) for part in parts)


def broadcast_issue(text: str) -> str:
    if _LITERAL.search(text):
        return ""
    if is_broadcast_hallucination(text):
        return "识别结果像视频片尾套话，疑似背景音幻觉，已忽略，未执行。"
    clauses = [p for p in re.split(r"[。！!？?\n]+", text) if p.strip()]
    if len(clauses) > 1 and any(is_broadcast_hallucination(p) for p in clauses):
        return "识别结果中夹有视频片尾套话，疑似背景音幻觉，整句已忽略，未执行。"
    return ""


def is_repetition_loop(text: str) -> bool:
    """Detect Whisper autoregressive repetition loops (e.g. '词、词、词、...').

    Pure numeric strings (like '100000') and literal dictation are excluded.
    """
    compact = re.sub(r"[\s,，。！!、;；:：?？…—~～·.]+", "", str(text or ""))
    if len(compact) < 5 or compact.isdigit():
        return False
    # 1) Same 1-6 non-digit unit repeated >= 5 times back-to-back (e.g. 词词词词词)
    if re.search(r"([^0-9]{1,6})\1{4,}", compact):
        return True
    # 2) One non-digit character dominates >= 75% of an utterance of length >= 8
    if len(compact) >= 8:
        from collections import Counter
        ch, cnt = Counter(compact).most_common(1)[0]
        if not ch.isdigit() and cnt / len(compact) >= 0.75:
            return True
    return False


def speech_issue(text: str) -> str:
    """Give the user the whole suspect transcript. Never salvage just one action."""
    compact = re.sub(r"[\s,，。！!、;；:：?？]", "", text).casefold()
    if not compact:
        return ""
    terms = compact.removeprefix("简体中文").removeprefix("标点符号").removeprefix("在剪映里编辑视频")
    if any(terms.startswith(prefix) for prefix in _PROMPT_ECHO):
        return "识别结果像语音提示词，未执行。请重说要做的事。"
    if _LITERAL.search(text):
        return ""
    if outro := broadcast_issue(text):
        return outro
    if re.fullmatch(r"(?:请|帮我|给我)?(?:打开|启动)计时粉", compact.strip("。.")):
        return "没听清应用名，请确认是记事本还是计时器。未执行。"
    if compact.rstrip(".") in ("简体中文", "简体中文标点符号", "标点符号"):
        return "没听清完整指令，未执行。请再说一遍。"
    if is_repetition_loop(text):
        return "识别结果出现重复幻觉，已忽略，未执行。请重试。"
    if _REPEATED_APP.search(compact):
        return "听到重复的应用名，未执行。请重说一次目标和操作。"
    if _DRAW_MATH.search(compact):
        return "同时听到计算和运笔，未执行。请重说要算的式子或要画的内容。"
    if re.fullmatch(r"(?:请|帮我|给我)?用?(?:自由|直接|多轮)运[笔比]画图", compact):
        return "没听清要画什么，未执行。请补充绘画对象。"
    if _BAD_OPERATOR.search(compact) or re.search(r"(?:计算|算一下|算下).*\d简直\d", compact):
        return "没听清算式中的运算符，未执行。请重说完整算式。"
    return ""
