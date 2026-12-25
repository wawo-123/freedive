"""120-task daily office & software development verification suite for Freedive.

Tests the real production routing/parsing/resolution/orchestration/guard pipeline
across 10 categories without spamming destructive input on the live desktop.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from freedive import desktop_tasks, instant
from freedive.act.win_open import open_site_key, open_target_key, resolve_target
from freedive.audio.asr_corrector import correct_command_text
from freedive.commands import Command, LineParser
from freedive.tasks.orchestrator import classify_lane, split_tasks


@dataclass(frozen=True)
class Case:
    id: int
    category: str
    text: str
    expect_kind: str  # "single" | "multi" | "parallel" | "qa" | "instant" | "utility" | "desktop" | "edit" | "ink" | "app_resolve" | "asr"
    expect_app: str = ""
    expect_asr: str = ""
    expect_min_parts: int = 1
    expect_lane: str = ""


CASES: list[Case] = [
    # 1. Browser & web search (15)
    Case(1, "browser", "打开b站", "app_resolve", expect_app="b站"),
    Case(2, "browser", "打开谷歌浏览器", "app_resolve", expect_app="谷歌浏览器"),
    Case(3, "browser", "打开Edge浏览器", "app_resolve", expect_app="Edge"),
    Case(4, "browser", "打开GitHub", "app_resolve", expect_app="github"),
    Case(5, "browser", "打开百度", "app_resolve", expect_app="百度"),
    Case(6, "browser", "打开知乎", "app_resolve", expect_app="知乎"),
    Case(7, "browser", "打开YouTube", "app_resolve", expect_app="youtube"),
    Case(8, "browser", "打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞", "single", expect_min_parts=1),
    Case(9, "browser", "打开百度搜索Python asyncio教程", "single"),
    Case(10, "browser", "新建标签页", "instant"),
    Case(11, "browser", "关闭当前标签页", "instant"),
    Case(12, "browser", "切换到下一个标签页", "instant"),
    Case(13, "browser", "切换到上一个标签页", "instant"),
    Case(14, "browser", "刷新页面", "instant"),
    Case(15, "browser", "向下滚动", "instant"),

    # 2. Notepad & docs (12)
    Case(16, "docs", "打开记事本", "app_resolve", expect_app="记事本"),
    Case(17, "docs", "打开记事本，记录一下明天开会带笔记本电脑", "single"),
    Case(18, "docs", "再记一行，下午三点评审需求", "single"),
    Case(19, "docs", "输入今天完成了接口联调", "edit"),
    Case(20, "docs", "全选", "instant"),
    Case(21, "docs", "复制", "instant"),
    Case(22, "docs", "粘贴", "instant"),
    Case(23, "docs", "撤销", "instant"),
    Case(24, "docs", "保存", "instant"),
    Case(25, "docs", "打开Word", "app_resolve", expect_app="word"),
    Case(26, "docs", "打开WPS", "app_resolve", expect_app="wps"),
    Case(27, "docs", "打开Excel", "app_resolve", expect_app="excel"),

    # 3. Calculator & math (12)
    Case(28, "calc", "打开计算器", "app_resolve", expect_app="计算器"),
    Case(29, "calc", "打开计算器算12*15", "instant"),
    Case(30, "calc", "算一下1906乘以38", "instant"),
    Case(31, "calc", "计算 256 + 1024", "instant"),
    Case(32, "calc", "算一下(120+80)/4", "instant"),
    Case(33, "calc", "计算 3.14 * 16", "instant"),
    Case(34, "calc", "再乘以2", "single"),
    Case(35, "calc", "1906×38等于多少", "calc_expr"),
    Case(36, "calc", "帮我计算1000除以8", "instant"),
    Case(37, "calc", "打开计算器计算99*99", "instant"),
    Case(38, "calc", "把当前结果除以5", "single"),
    Case(39, "calc", "关闭计算器", "single"),

    # 4. Dev tools / Terminal / Git / IDE (15)
    Case(40, "dev", "打开VS Code", "app_resolve", expect_app="VS Code"),
    Case(41, "dev", "打开终端", "app_resolve", expect_app="终端"),
    Case(42, "dev", "打开PowerShell", "app_resolve", expect_app="powershell"),
    Case(43, "dev", "打开cmd", "app_resolve", expect_app="cmd"),
    Case(44, "dev", "打开PyCharm", "app_resolve", expect_app="pycharm"),
    Case(45, "dev", "打开任务管理器", "app_resolve", expect_app="任务管理器"),
    Case(46, "dev", "打开VS Code并搜索handleClick函数", "single"),
    Case(47, "dev", "在终端输入git status并回车", "single"),
    Case(48, "dev", "在终端运行pytest tests -q", "single"),
    Case(49, "dev", "打开Antigravity", "app_resolve", expect_app="antigravity"),
    Case(50, "dev", "打开Cursor", "app_resolve", expect_app="cursor"),
    Case(51, "dev", "打开Git Bash", "app_resolve", expect_app="git bash"),
    Case(52, "dev", "打开Docker Desktop", "app_resolve", expect_app="docker"),
    Case(53, "dev", "打开Postman", "app_resolve", expect_app="postman"),
    Case(54, "dev", "帮我查看端口8080是否被占用", "single"),

    # 5. File manager & system settings (12)
    Case(55, "system", "打开文件资源管理器", "app_resolve", expect_app="文件资源管理器"),
    Case(56, "system", "打开下载文件夹", "app_resolve", expect_app="下载"),
    Case(57, "system", "打开桌面", "app_resolve", expect_app="桌面"),
    Case(58, "system", "打开文档文件夹", "app_resolve", expect_app="文档"),
    Case(59, "system", "打开设置", "app_resolve", expect_app="设置"),
    Case(60, "system", "打开控制面板", "app_resolve", expect_app="控制面板"),
    Case(61, "system", "打开截屏工具", "app_resolve", expect_app="截图工具"),
    Case(62, "system", "放大", "instant"),
    Case(63, "system", "缩小", "instant"),
    Case(64, "system", "回到桌面", "instant"),
    Case(65, "system", "最小化当前窗口", "instant"),
    Case(66, "system", "最大化当前窗口", "instant"),

    # 6. Office collab & handoff (10)
    Case(67, "collab", "交给 ChatGPT：帮我总结今天的提交记录", "desktop"),
    Case(68, "collab", "填入 Antigravity：修复登录超时问题", "desktop"),
    Case(69, "collab", "打开微信", "app_resolve", expect_app="微信"),
    Case(70, "collab", "打开QQ", "app_resolve", expect_app="QQ"),
    Case(71, "collab", "打开飞书", "app_resolve", expect_app="飞书"),
    Case(72, "collab", "打开钉钉", "app_resolve", expect_app="钉钉"),
    Case(73, "collab", "打开腾讯会议", "app_resolve", expect_app="腾讯会议"),
    Case(74, "collab", "打开豆包", "app_resolve", expect_app="豆包"),
    Case(75, "collab", "打开Obsidian", "app_resolve", expect_app="obsidian"),
    Case(76, "collab", "打开Notion", "app_resolve", expect_app="notion"),

    # 7. Paint & screen annotation (10)
    Case(77, "paint", "打开画图", "app_resolve", expect_app="画图"),
    Case(78, "paint", "打开画图，画一个正方体", "single"),
    Case(79, "paint", "给这个正方体上个色吧", "single"),
    Case(80, "paint", "画一个三角形", "single"),
    Case(81, "paint", "在屏幕上圈出保存按钮", "ink"),
    Case(82, "paint", "用箭头指向搜索框", "ink"),
    Case(83, "paint", "高亮右上角的设置图标", "ink"),
    Case(84, "paint", "清除标注", "ink"),
    Case(85, "paint", "继续画", "single"),
    Case(86, "paint", "再画一个蓝色圆形", "single"),

    # 8. Screen QA & read-only Q&A (10)
    Case(87, "qa", "请问当前屏幕上显示的是什么？", "qa"),
    Case(88, "qa", "屏幕上的报错是什么意思？", "qa"),
    Case(89, "qa", "什么是Docker容器？", "qa"),
    Case(90, "qa", "Python里列表和元组的区别是什么？", "qa"),
    Case(91, "qa", "Git rebase和merge有什么区别？", "qa"),
    Case(92, "qa", "今天星期几？", "qa"),
    Case(93, "qa", "TCP三次握手的过程是什么？", "qa"),
    Case(94, "qa", "帮我解释一下RESTful API", "qa"),
    Case(95, "qa", "HTTP 401和403的区别是什么？", "qa"),
    Case(96, "qa", "我最近要干什么？", "qa"),

    # 9. Multi-task / sequential chain / parallel (12)
    Case(97, "multi", "打开计算器算12*15，顺便打开记事本记下结果", "multi", expect_min_parts=2),
    Case(98, "multi", "打开记事本写明天买菜；再打开画图画一只猫", "multi", expect_min_parts=2),
    Case(99, "multi", "打开b站搜猫，顺便问一下今天星期几", "parallel", expect_min_parts=2),
    Case(100, "multi", "一边打开记事本记录需求一边问一下什么是Rust", "parallel", expect_min_parts=2),
    Case(101, "multi", "打开计算器，再打开记事本，再打开画图", "multi", expect_min_parts=3),
    Case(102, "multi", "打开VS Code查代码，另外问一下什么是Redis", "parallel", expect_min_parts=2),
    Case(103, "multi", "做完这个再打开记事本记一下总结", "single"),
    Case(104, "multi", "打开百度搜FastAPI，完成后再打开记事本记下链接", "multi", expect_min_parts=2),
    Case(105, "multi", "同时帮我打开终端和问一下asyncio.gather怎么用", "parallel", expect_min_parts=2),
    Case(106, "multi", "打开设置；打开任务管理器；顺便问一下内存占用高的原因", "parallel", expect_min_parts=3),
    Case(107, "multi", "打开Edge浏览器搜Go教程，另外帮我打开计算器算64*32", "multi", expect_min_parts=2),
    Case(108, "multi", "打开记事本记下待办，然后帮我查一下今天北京天气", "multi", expect_min_parts=2),

    # 10. ASR slips / dialogs / safety boundaries (12)
    Case(109, "safety_asr", "把这个计时的关掉", "asr", expect_asr="记事本"),
    Case(110, "safety_asr", "打开计蒜器", "asr", expect_asr="计算器"),
    Case(111, "safety_asr", "打开逼站", "asr", expect_asr="B站"),
    Case(112, "safety_asr", "打开维瓦多", "asr", expect_asr="Vivado"),
    Case(113, "safety_asr", "打开孤哥浏览器", "asr", expect_asr="谷歌浏览器"),
    Case(114, "safety_asr", "打开威斯扣德", "asr", expect_asr="VS Code"),
    Case(115, "safety_asr", "打开威信", "asr", expect_asr="微信"),
    Case(116, "safety_asr", "打开建映", "asr", expect_asr="剪映"),
    Case(117, "safety_asr", "在当前输入框输入“打开逼站和计蒜器”", "asr", expect_asr="打开逼站和计蒜器"),
    Case(118, "safety_asr", "不要保存。", "single"),
    Case(119, "safety_asr", "打开b站", "app_resolve", expect_app="b站"),
    Case(120, "safety_asr", "重新打开b站", "app_resolve", expect_app="b站"),
]


def evaluate() -> dict:
    passed = []
    failed = []
    for c in CASES:
        ok = False
        detail = ""
        try:
            if c.expect_kind == "app_resolve":
                res = resolve_target(c.expect_app)
                ok = res is not None
                detail = f"resolve={res}"
            elif c.expect_kind == "asr":
                out = correct_command_text(c.text)
                ok = c.expect_asr in out
                detail = f"asr={out!r}"
            elif c.expect_kind == "instant":
                m = instant.match(c.text)
                ok = m is not None
                detail = f"instant={m}"
            elif c.expect_kind == "utility":
                u = instant.windows_utility(c.text)
                ok = u is not None
                detail = f"utility={u}"
            elif c.expect_kind == "edit":
                e = instant.focused_edit(c.text)
                ok = e is not None
                detail = f"edit={e}"
            elif c.expect_kind == "desktop":
                dt = desktop_tasks.parse_desktop_task(c.text)
                ok = dt is not None
                detail = f"desktop={dt}"
            elif c.expect_kind == "ink":
                ink = instant.screen_annotation(c.text)
                ok = bool(ink)
                detail = f"ink={ink!r}"
            elif c.expect_kind == "calc_expr":
                cf = instant.calculator_followup(c.text)
                ok = cf is not None
                detail = f"calc_followup={cf}"
            elif c.expect_kind == "qa":
                qa = instant.question_mode(c.text)
                ok = bool(qa)
                detail = f"qa={qa!r}"
            elif c.expect_kind == "single":
                parts = split_tasks(c.text)
                ok = len(parts) == 1
                detail = f"parts={[(p.lane, p.text) for p in parts]}"
            elif c.expect_kind == "multi":
                parts = split_tasks(c.text)
                ok = len(parts) >= c.expect_min_parts
                detail = f"parts={[(p.lane, p.text) for p in parts]}"
            elif c.expect_kind == "parallel":
                parts = split_tasks(c.text)
                ok = len(parts) >= c.expect_min_parts and any(p.lane == "parallel_qa" for p in parts)
                detail = f"parts={[(p.lane, p.text) for p in parts]}"
        except Exception as exc:
            ok = False
            detail = f"EXC: {type(exc).__name__}: {exc}"
        rec = {"id": c.id, "category": c.category, "kind": c.expect_kind, "text": c.text, "detail": detail}
        (passed if ok else failed).append(rec)
    return {"total": len(CASES), "passed": len(passed), "failed": len(failed), "failures": failed}


if __name__ == "__main__":
    report = evaluate()
    print(f"TOTAL={report['total']} PASSED={report['passed']} FAILED={report['failed']}")
    for f in report["failures"]:
        print(f"  [FAIL #{f['id']:03d} {f['category']}/{f['kind']}] {f['text']} -> {f['detail']}")
    if "--json" in sys.argv:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["failed"] == 0 else 1)
