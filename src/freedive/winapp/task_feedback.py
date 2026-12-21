"""Plain-language status for the Windows command that actually ran."""
from __future__ import annotations

from .. import video
from ..commands import Command, parse_line

_KEYS = {"control+c": "复制", "control+v": "粘贴", "control+a": "全选", "control+z": "撤销",
         "control+s": "保存", "enter": "回车", "return": "回车", "escape": "退出当前操作",
         "control+shift+z": "重做", "control+y": "重做", "control+x": "剪切"}


def describe(item, binding=None):
    """Return an action label without repeating dictated text, URLs or file paths."""
    line = str(item.get("line", "")).strip()
    verb = line.partition(" ")[0].lower()
    utility = item.get("utility")
    if utility == "calculator":
        return {"press escape": "清空计算器", "press alt+2": "切换到科学计算",
                "press return": "计算并核对结果"}.get(line, "输入算式" if verb == "type" else "打开计算器")
    if utility in ("close_search", "close_previous"):
        return "关闭 Everything 搜索窗口"
    if utility in ("replace_search", "file_search") and verb == "type":
        return "更新并核对 Everything 搜索词"
    if utility == "processes":
        return "查看任务管理器的进程页"
    if "element" in item:
        return {"type": "向输入框写入文字", "focus": "定位输入框"}.get(verb, "点击界面控件")
    if verb == "press":
        chord = line.partition(" ")[2].strip().lower()
        if item.get("video_fast") and binding and item.get("video_scope") == binding.editor.scope:
            names = [video.PHRASES[key].split("|")[0] for key, value in binding.editor.keys.items()
                     if value == chord and key in video.PHRASES]
            if len(names) == 1:
                return names[0]
        return _KEYS.get(chord, "按快捷键")
    if verb in ("open", "scroll"):
        cmd = parse_line(line)
        if isinstance(cmd, Command):
            if verb == "scroll":
                dy = cmd.args.get("dy", 0)
                return "向下滚动" if dy > 0 else "向上滚动" if dy < 0 else "水平滚动"
            target = cmd.args.get("text", "")
            if target.lower().startswith(("https://", "http://")):
                return "打开网页"
            if target and len(target) <= 28 and all(c.isalnum() or c in " -_" for c in target):
                return "打开" + target
        return "打开目标" if verb == "open" else "滚动页面"
    return {"type": "输入文字", "paint": "绘画", "click": "点击", "double": "双击",
            "stroke": "绘制笔画", "drag": "拖动", "hold": "按住按键", "focus": "定位输入框"}.get(verb, "操作桌面")


def summarize(actions):
    """Collapse adjacent repeats while preserving order. A receipt alone cannot verify the screen."""
    groups = []
    for action in actions:
        if groups and groups[-1][0] == action:
            groups[-1][1] += 1
        else:
            groups.append([action, 1])
    labels = [label if n == 1 else f"{label} × {n}" for label, n in groups]
    if len(labels) > 4:
        labels = [*labels[:2], "…", *labels[-2:]]
    return "已执行 · " + " → ".join(labels) if labels else ""
