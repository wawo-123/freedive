"""Multi-task decomposition, sequential chaining, and safe parallel lane routing."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .. import instant

MAX_SUBTASKS = 6

# Explicit desktop-action verbs: any clause containing one MUST stay on the GUI lane.
_DESKTOP_ACTION_RE = re.compile(
    r"打开|启动|开启|关闭|关掉|点击|单击|双击|输入|打字|搜索|画(?:一|个|只|条|幅|张)|"
    r"保存|运行|新建|删除|复制|粘贴|切换|滚动|拖动|最小化|最大化|"
    r"\b(?:open|launch|start|close|click|type|search|draw|paint|save|run|delete)\b",
    re.I,
)

# Explicit connectors that introduce a separate task (not just a step inside one app or noun list).
_EXPLICIT_SPLIT_RE = re.compile(
    r"(?:"
    r"[;；]|"
    r"[，,、。]?\s*(?:顺便|另外(?!一个)|同时|以及(?=(?:帮我|给我|请|打开|启动|去|查|搜|问|写|记|算))|"
    r"还有就是|还有(?=(?:帮我|给我|请|打开|启动|去|查|搜|问|写|记|算))|"
    r"再帮我|再给我|接着帮我|然后帮我|然后给我|最后帮我|做完.{0,8}(?:再|后|接着)|"
    r"完成后.{0,6}(?:再|接着)|干完.{0,6}(?:再|后|接着)|"
    r"弄完.{0,6}(?:再|后|接着))|"
    r"[，,。]\s*(?:然后|接着|之后|再)\s*(?=(?:在)?(?:记事本|计算器|画图|浏览器|微信|资源管理器|终端|命令行|notepad|calculator|paint|edge|chrome|powershell|cmd|vscode|word|excel|ppt)(?:里面?|上面?|里边|上边|中)?(?:去|来|上|里)?(?:记|写|输|计?算|画|搜|查|点|开|关|保|打))|"
    r"\s*(?:和|并)\s*(?=(?:请|帮我|给我)?(?:问一下|查一下|搜一下|打开|启动|关闭|关掉|关上|退出|切到|切换到|算一下|计算(?![器机])|记一下|写一下))|"
    r"(?:^|[，,。.\s])一边\s*|"
    r"[,;]?\s*\b(?:and\s+also|meanwhile|in\s+parallel|after\s+that|separately|also\s+(?:please\s+)?(?:open|check|search|ask|write|note|calculate))\b"
    r")",
    re.I,
)

# When splitting after an app-opening clause, a clause starting with a brand-new
# app/site launch or pure question is an independent task; a clause like
# "然后搜索..." or "点开最新的视频" belongs to the SAME task.
_INDEPENDENT_HEAD_RE = re.compile(
    r"^(?:请|帮我|给我|再去?|再)?(?:打开|启动|开启|新建|打开网页|打开网站|打开应用|"
    r"关闭|关掉|关上|退出|切到|切换到|"
    r"问一下|查一下|搜一下|搜索一下|算一下|计算一下|看一下|检查一下|总结一下|"
    r"写一下|记一下|记录一下|发一下|提醒我|"
    r"(?:在)?(?:记事本|计算器|画图|浏览器|微信|资源管理器|notepad|calculator|paint|edge|chrome|word|excel|ppt)(?:里面?|上面?|里边|上边|中)|"
    r"open\b|launch\b|start\b|close\b|check\b|search\b|ask\b|calculate\b|write\b|note\b)",
    re.I,
)

# Verbs that explicitly request launching/working inside a different target app.
_BOTH_SIDE_RE = re.compile(r"一边(.{2,60}?)一边(.{2,60})")

# Phrases indicating the user wants to append/queue a task or run it alongside the current task.
_QUEUE_INTENT_RE = re.compile(
    r"^(?:(?:嗯|哦|那个|哎|好|行)[，,、\s]*)?"
    r"(?:做完(?:这个|它)?(?:再|后|接着)?|等(?:会|一下|这个做完)(?:再|接着)?|"
    r"接着(?:帮我|给我|请)?|顺便(?:帮我|给我|请)?|另外(?:帮我|给我|请)?|"
    r"同时(?:帮我|给我|请)?|排队(?:执行|做)?|下一个任务[：:\s]*|"
    r"after\s+this\b|then\s+(?:please\s+)?|also\s+|meanwhile\s+|queue\s+)",
    re.I,
)

# Detects whether a later task references output from the previous task in a chain.
_CHAIN_REF_RE = re.compile(
    r"结果|刚才|上面|上一个|那个(?:数|答案|内容|结果|标题|链接|路径)|"
    r"把它|将其|记下来|写下来|保存下来|贴进去|粘进去|粘贴|"
    r"\b(?:the\s+result|previous|above|paste\s+it|write\s+it|save\s+it|log\s+it)\b",
    re.I,
)

# Single-app workflow phrases that should NOT be split when no new app launch follows.
_CONTINUATION_RE = re.compile(
    r"^(?:然后|接着|再|之后|并(?:且)?|把|给|点(?:开|击)?|输(?:入)?|选(?:择)?|搜索?|搜|点赞|收藏|关注|评论|滚动|往下|往上|回车|确定|保存|关闭|退出)",
    re.I,
)


@dataclass(frozen=True)
class SubTask:
    text: str
    lane: str  # "gui" | "parallel_qa"
    order: int
    depends_on_prev: bool = False


def _clean_clause(raw: str) -> str:
    s = raw.strip(" \t\r\n，,、;；。")
    s = re.sub(r"^(?:和|以及|并且|还有|而且|一边)\s*", "", s).strip()
    return s


def classify_lane(clause: str) -> str:
    """Return 'parallel_qa' for read-only general Q&A, else 'gui'."""
    if _DESKTOP_ACTION_RE.search(clause or ""):
        return "gui"
    qa = instant.question_mode(clause)
    if qa == "general_qa":
        return "parallel_qa"
    return "gui"


def is_queue_intent(text: str) -> bool:
    """True if the utterance explicitly asks to queue or run alongside an active task."""
    t = (text or "").strip()
    if not t:
        return False
    return bool(_QUEUE_INTENT_RE.search(t))


def strip_queue_prefix(text: str) -> str:
    """Strip a leading continuation/queue marker like '做完这个再打开计算器' -> '打开计算器'."""
    t = (text or "").strip()
    if not t:
        return ""
    stripped = _QUEUE_INTENT_RE.sub("", t).strip(" \t\r\n，,、;；")
    return stripped or t


def is_chained_dependency(prev_text: str, next_text: str) -> bool:
    """True if `next_text` likely consumes an output produced by `prev_text`."""
    if not prev_text or not next_text:
        return False
    return bool(_CHAIN_REF_RE.search(next_text))


def _looks_independent(clause: str) -> bool:
    c = clause.strip()
    if len(c) < 2:
        return False
    if _INDEPENDENT_HEAD_RE.search(c):
        return True
    if classify_lane(c) == "parallel_qa":
        return True
    return False


def split_tasks(text: str) -> list[SubTask]:
    """Split a compound utterance into ordered SubTasks while preserving single-app flows.

    Examples that STAY single task:
      - "打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞"
      - "打开画图，画一个正方体"
    Examples that SPLIT:
      - "打开计算器算12*15，顺便打开记事本记下结果" -> [gui, gui(depends_on_prev=True)]
      - "打开b站搜猫，顺便问一下今天星期几" -> [gui, parallel_qa]
      - "打开记事本记下买菜；打开画图画一只猫" -> [gui, gui]
      - "一边打开音乐一边查一下明天北京天气" -> [gui, parallel_qa]
    """
    raw = (text or "").strip()
    if not raw:
        return []

    # 1. Special "一边 A 一边 B" pattern
    m_both = _BOTH_SIDE_RE.search(raw)
    if m_both:
        a = _clean_clause(m_both.group(1))
        b = _clean_clause(m_both.group(2))
        if len(a) >= 2 and len(b) >= 2:
            return [
                SubTask(a, classify_lane(a), 0, False),
                SubTask(b, classify_lane(b), 1, False),
            ]

    # 2. Split on explicit multi-task connectors
    parts = _EXPLICIT_SPLIT_RE.split(raw)
    cleaned = [_clean_clause(p) for p in parts if _clean_clause(p)]

    # 3. Also check plain "打开X ...，然后再/再/然后打开/关闭/切到Y ..." when no explicit connector matched
    if len(cleaned) == 1:
        open_split = re.split(
            r"(?:[，,。]\s*(?:(?:然后|接着|之后|并(?:且)?)(?:再)?|再)?|(?:然后|接着|之后)(?:再)?)\s*(?=(?:请|帮我|给我)?(?:打开|启动|关闭|关掉|关上|退出|切到|切换到|open\b|close\b))",
            raw,
            flags=re.I,
        )
        open_cleaned = [_clean_clause(p) for p in open_split if _clean_clause(p)]
        if len(open_cleaned) > 1:
            cleaned = open_cleaned
        else:
            # Handle comma-less "...再打开Y" / "...再关闭Y" ONLY when the prefix already has a desktop action verb
            # (so "我想再打开记事本" or "请再打开计算器" stays intact).
            bare_zai = re.split(
                r"(?<=.{2})再\s*(?=(?:请|帮我|给我)?(?:打开|启动|关闭|关掉|关上|退出|切到|切换到|open\b|close\b))",
                raw,
                flags=re.I,
            )
            bare_cleaned = [_clean_clause(p) for p in bare_zai if _clean_clause(p)]
            if len(bare_cleaned) > 1 and _DESKTOP_ACTION_RE.search(bare_cleaned[0]):
                cleaned = bare_cleaned

    if len(cleaned) <= 1:
        return [SubTask(raw, classify_lane(raw), 0, False)]

    # 4. Merge back clauses that are merely continuations or broken noun lists of the previous task
    merged: list[str] = []
    for i, clause in enumerate(cleaned):
        if i == 0:
            merged.append(clause)
            continue
        prev = merged[-1]
        # Never split a `把 A 和 B ... 放到/移到/删除` noun list into headless fragments.
        prev_is_incomplete_ba = bool(
            re.search(r"把[^，,；;。]*$", prev) and not _DESKTOP_ACTION_RE.search(prev)
        )
        if prev_is_incomplete_ba or not (_looks_independent(clause) or _DESKTOP_ACTION_RE.search(clause)):
            merged[-1] = f"{prev}，{clause}"
        elif _looks_independent(clause):
            merged.append(clause)
        elif _CONTINUATION_RE.search(clause):
            merged[-1] = f"{prev}，{clause}"
        elif len(clause) <= 3:
            merged[-1] = f"{prev}，{clause}"
        else:
            merged.append(clause)

    merged = merged[:MAX_SUBTASKS]
    if len(merged) == 1:
        return [SubTask(raw, classify_lane(raw), 0, False)]

    out: list[SubTask] = []
    for idx, item in enumerate(merged):
        dep = idx > 0 and is_chained_dependency(merged[idx - 1], item)
        out.append(SubTask(item, classify_lane(item), idx, dep))
    return out


def format_chain_context(completed: list[tuple[str, str, str]], *, upcoming: list[str] | None = None) -> str:
    """Format completed upstream task results and remaining queue for the active planner."""
    lines: list[str] = []
    if completed:
        lines.append("Completed tasks in this chain:")
        for title, status, summary in completed[-4:]:
            s = (summary or status or "done").strip().replace("\n", " ")[:240]
            lines.append(f"- [{status}] {title[:120]} -> {s}")
    if upcoming:
        lines.append("Queued next tasks (do NOT start them yet; focus only on the current task):")
        for title in upcoming[:4]:
            lines.append(f"- {title[:120]}")
    return "\n".join(lines)
