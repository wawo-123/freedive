"""150-case stress verification suite across the 5 core Freedive apps:
  1. Browser (30 cases)
  2. Paint / 画图 (30 cases)
  3. Calculator / 计算器 (30 cases)
  4. Notepad / 记事本 (30 cases)
  5. Agent apps / 智能体软件 (30 cases)
Total: 150 deterministic checks.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from freedive import desktop_tasks, instant
from freedive.act.win_open import _PROCESS_ALIASES, open_site_key, open_target_key, resolve_target
from freedive.audio.asr_corrector import correct_command_text
from freedive.brain.guard import PaintEditGuard
from freedive.commands import parse_line
from freedive.tasks.orchestrator import classify_lane, is_queue_intent, split_tasks


def _brain(replies: list[str], **cfg_kw):
    from test_brain import make
    return make(replies, **cfg_kw)


def run_suite() -> tuple[int, int, dict[str, tuple[int, int]], list[str]]:
    stats: dict[str, list[int]] = {
        "browser": [0, 0],
        "paint": [0, 0],
        "calc": [0, 0],
        "notepad": [0, 0],
        "agent": [0, 0],
    }
    failures: list[str] = []

    def check(app: str, idx: int, name: str, ok: bool, detail: str = "") -> None:
        stats[app][1] += 1
        if ok:
            stats[app][0] += 1
        else:
            failures.append(f"[FAIL {app} #{idx:02d}] {name} {detail}")

    # ============================================================== 1. BROWSER (30)
    b_aliases = [
        ("b站", "https://www.bilibili.com"),
        ("B站", "https://www.bilibili.com"),
        ("哔哩哔哩", "https://www.bilibili.com"),
        ("百度", "https://www.baidu.com"),
        ("知乎", "https://www.zhihu.com"),
        ("github", "https://github.com"),
        ("youtube", "https://www.youtube.com"),
    ]
    for i, (alias, url) in enumerate(b_aliases, 1):
        check("browser", i, f"alias:{alias}", open_target_key(alias) == open_target_key(url))

    b_subdomains = [
        ("b站", "https://search.bilibili.com/all?keyword=test"),
        ("b站", "https://www.bilibili.com/video/BV123"),
        ("github", "https://github.com/wawo-123/freedive"),
        ("youtube", "https://www.youtube.com/watch?v=abc"),
    ]
    for i, (a, u) in enumerate(b_subdomains, 8):
        check("browser", i, f"site_key:{a}", open_site_key(a) == open_site_key(u))

    b_shortcuts = [
        ("新建标签页", ("control", "t")),
        ("打开新标签页", ("control", "t")),
        ("关闭当前标签页", ("control", "w")),
        ("关掉标签页", ("control", "w")),
        ("恢复标签页", ("control", "shift", "t")),
        ("切换到下一个标签页", ("control", "tab")),
        ("切换到上一个标签页", ("control", "shift", "tab")),
        ("刷新页面", ("control", "r")),
        ("聚焦地址栏", ("control", "l")),
        ("页内查找", ("control", "f")),
    ]
    for i, (phrase, want_keys) in enumerate(b_shortcuts, 12):
        it = instant.match(phrase)
        check("browser", i, f"shortcut:{phrase}", it is not None and it.keys == want_keys, f"got={it}")

    # Single-browser workflow must NOT split
    b_singles = [
        "打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞",
        "打开百度搜索Python asyncio教程并点开第一条",
        "打开知乎搜索DeepSeek并收藏第一篇文章",
        "打开GitHub搜索freedive并点Star",
    ]
    for i, t in enumerate(b_singles, 22):
        ps = split_tasks(t)
        check("browser", i, f"single_flow:{t[:16]}", len(ps) == 1, f"got={ps}")

    # Browser ASR slips
    for i, (src, want) in enumerate([
        ("打开逼站", "B站"),
        ("打开必站", "B站"),
        ("打开孤哥浏览器", "谷歌浏览器"),
    ], 26):
        out = correct_command_text(src)
        check("browser", i, f"asr:{src}", want in out, f"got={out!r}")

    # Duplicate open blocked + reopen allowed
    br, _p, _be, _ = _brain(['open "https://www.bilibili.com"\n', 'open "https://search.bilibili.com/all?keyword=x"\n', 'done "ok"\n'])
    r = asyncio.run(br.run("打开b站搜猫"))
    check("browser", 29, "dup_open_blocked", any(t.extra.get("verdict") == "skip_duplicate_open" for t in r.timings))

    br, _p, _be, _ = _brain(['open "https://www.bilibili.com"\n', 'open "b站"\n', 'done "ok"\n'])
    r = asyncio.run(br.run("重新打开b站"))
    check("browser", 30, "reopen_allowed", all(t.extra.get("verdict") != "skip_duplicate_open" for t in r.timings))

    # ============================================================== 2. PAINT (30)
    p_resolve = resolve_target("画图")
    check("paint", 1, "resolve:画图", p_resolve is not None)
    check("paint", 2, "resolve:Paint", resolve_target("Paint") is not None)
    check("paint", 3, "alias:mspaint", "mspaint.exe" in _PROCESS_ALIASES["mspaint.exe"])

    # Paint coloring prompt injection for 10 distinct shapes/tasks
    p_color_tasks = [
        "给这个正方体上个色吧。",
        "给这个三角形填色",
        "涂成红色",
        "把这个圆填充成蓝色",
        "给屋顶上色",
        "把眼睛涂成黑色",
        "把头发染成棕色",
        "给太阳上色",
        "填充背景为黄色",
        "color the cube blue",
    ]
    for i, task in enumerate(p_color_tasks, 4):
        br, prov, _be, _ = _brain(['done "ok"\n'])
        br.active_window_title = lambda: "无标题 - 画图"
        asyncio.run(br.run(task))
        sp = prov.calls[0]["messages"][0].content
        check("paint", i, f"color_prompt:{task[:14]}", "填充" in sp and "press #N" in sp)

    # Save/dialog safety in Paint (6 phrases)
    for i, phrase in enumerate(["不要保存", "不要保存。", "不保存", "别保存", "取消", "保存"], 14):
        br, _p, be, _ = _brain(['press alt+f4\ndone "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        br.cfg.dry_run = False
        br.active_window_title = lambda: "无标题 - 画图"
        asyncio.run(br.run(phrase))
        check("paint", i, f"dialog_no_f4:{phrase}", not any(e.kind == "key_down" and e.key == "f4" for e in be.posted))

    # Paint resume intent (3 phrases)
    for i, phrase in enumerate(["继续画", "接着画", "继续绘制"], 20):
        check("paint", i, f"resume:{phrase}", instant.resume_paint(phrase))

    # Paint annotations (4 phrases)
    for i, phrase in enumerate(["在屏幕上圈出保存按钮", "用箭头指向搜索框", "高亮右上角设置", "清除标注"], 23):
        check("paint", i, f"ink:{phrase}", bool(instant.screen_annotation(phrase)))

    # Paint loop/flood guards (3 checks)
    br, _p, be, _ = _brain(["click 480 95\n" * 14, 'done "ok"\n'], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    br.cfg.dry_run = False
    r = asyncio.run(br.run("给正方体上色"))
    check("paint", 27, "storm_cap_10", r.status == "done" and sum(e.kind == "mouse_down" for e in be.posted) == 10)

    br, _p, be, _ = _brain(["click 478 92\nclick 246 92\n" * 12, 'done "ok"\n'], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    br.cfg.dry_run = False
    r = asyncio.run(br.run("给正方体上色"))
    check("paint", 28, "ab_click_cap_3", r.status == "done" and sum(e.kind == "mouse_down" for e in be.posted) == 3)

    # Undo guard after real brushwork
    pg = PaintEditGuard(warn_threshold=2, stop_threshold=3)
    pg.record_brushwork()
    s1 = pg.check_command(parse_line("press ctrl+z"))
    s2 = pg.check_command(parse_line("press ctrl+z"))
    s3 = pg.check_command(parse_line("press ctrl+z"))
    check("paint", 29, "undo_guard_warn_stop", s1 is None and s2 is not None and s2.severity == "warn" and s3 is not None and s3.severity == "stop")

    # Single-task check on complex paint prompt
    check("paint", 30, "paint_single_task", len(split_tasks("打开画图，画一个五颜六色的正方体")) == 1)

    # ============================================================== 3. CALCULATOR (30)
    calc_exprs = [
        ("打开计算器算12*15", "12*15"),
        ("算一下1906乘以38", "1906*38"),
        ("计算 256 + 1024", "256+1024"),
        ("算一下(120+80)/4", "(120+80)/4"),
        ("计算 3.14 * 16", "3.14*16"),
        ("帮我计算1000除以8", "1000/8"),
        ("打开计算器计算99*99", "99*99"),
        ("算一下500-123", "500-123"),
        ("计算 7 * 8 * 9", "7*8*9"),
        ("打开计算器算 1234 + 5678", "1234+5678"),
        ("算一下 2048 除以 16", "2048/16"),
        ("计算 45 乘以 45", "45*45"),
        ("算一下 100 + 200 + 300", "100+200+300"),
        ("帮我算 88 * 11", "88*11"),
        ("打开计算器算 64 * 32", "64*32"),
    ]
    for i, (phrase, expr) in enumerate(calc_exprs, 1):
        it = instant.match(phrase)
        check("calc", i, f"expr:{phrase}", it is not None and it.utility == "calculator" and it.text == expr, f"got={it}")

    calc_followups = [
        ("再乘以2", ("op", "*2")),
        ("再除以4", ("op", "/4")),
        ("再加100", ("op", "+100")),
        ("再减50", ("op", "-50")),
        ("再把它乘以个100", ("op", "*100")),
        ("不是，是1906×38。", ("expr", "1906*38")),
        ("1906×38等于多少", ("expr", "1906*38")),
        ("改成38乘以一个50加个6", ("expr", "38*50+6")),
    ]
    for i, (phrase, want) in enumerate(calc_followups, 16):
        got = instant.calculator_followup(phrase)
        check("calc", i, f"followup:{phrase}", got == want, f"got={got} want={want}")

    # ASR slips for Calculator
    for i, (src, want) in enumerate([
        ("打开计蒜器", "计算器"),
        ("打开计算气", "计算器"),
        ("打开基算器", "计算器"),
    ], 24):
        out = correct_command_text(src)
        check("calc", i, f"asr:{src}", want in out, f"got={out!r}")

    # Chain calc -> notepad splits cleanly with dependency
    for i, phrase in enumerate([
        "打开计算器算12*15，顺便打开记事本记下结果",
        "打开计算器计算25*16，然后再打开记事本记录一下这个计算结果",
        "打开计算器算99*99；打开记事本写下结果",
    ], 27):
        ps = split_tasks(phrase)
        check("calc", i, f"chain:{phrase[:18]}", len(ps) == 2 and ps[0].lane == "gui" and ps[1].lane == "gui" and ps[1].depends_on_prev, f"got={ps}")

    check("calc", 30, "resolve:calc", resolve_target("计算器") is not None and "calculatorapp.exe" in _PROCESS_ALIASES["calc.exe"])

    # ============================================================== 4. NOTEPAD (30)
    check("notepad", 1, "resolve:记事本", resolve_target("记事本") is not None)
    check("notepad", 2, "resolve:Notepad", resolve_target("Notepad") is not None)
    check("notepad", 3, "alias:notepad", "notepad.exe" in _PROCESS_ALIASES["notepad.exe"])

    # ASR slips for Notepad (including 计时的!)
    for i, (src, want) in enumerate([
        ("把这个计时的关掉", "记事本"),
        ("打开计时的", "记事本"),
        ("打开计事本", "记事本"),
        ("打开纪事本", "记事本"),
        ("打开计时本", "记事本"),
        ("打开既事本", "记事本"),
    ], 4):
        out = correct_command_text(src)
        check("notepad", i, f"asr:{src}", want in out, f"got={out!r}")

    # Dictation & edit shortcuts
    n_shortcuts = [
        ("全选", ("control", "a")),
        ("复制", ("control", "c")),
        ("粘贴", ("control", "v")),
        ("保存", ("control", "s")),
        ("保存文件", ("control", "s")),
        ("保存一下", ("control", "s")),
    ]
    for i, (phrase, want_keys) in enumerate(n_shortcuts, 10):
        it = instant.match(phrase)
        check("notepad", i, f"shortcut:{phrase}", it is not None and it.keys == want_keys, f"got={it}")

    # Direct dictation parsing & literal preservation
    for i, phrase in enumerate([
        "输入今天完成了接口联调",
        "输入明天下午三点开会",
        "输入hello world",
    ], 16):
        ed = instant.focused_edit(phrase)
        check("notepad", i, f"dictate:{phrase}", ed is not None and ed.kind == "type", f"got={ed}")

    check("notepad", 19, "literal_preserve_quotes", "计蒜器" in correct_command_text('在记事本输入“打开计蒜器”'))
    check("notepad", 20, "literal_preserve_jishide", "计时的" in correct_command_text('在当前输入框输入“计时的”'))

    # Duplicate-type guard across Enter in Notepad (5 titles/phrases)
    for i, (title, line) in enumerate([
        ("*todo - Notepad", "明天我还想吃鸡腿。"),
        ("无标题 - 记事本", "下午三点评审需求"),
        ("*memo - Notepad", "完成120条测试"),
        ("notes.txt - Notepad", "记得备份数据库"),
        ("工作日志 - 记事本", "明天继续画画"),
    ], 21):
        br, prov, be, _ = _brain([
            f'press return\ntype "{line}"\n',
            f'press return\ntype "{line}"\ndone "ok"\n',
        ], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        br.cfg.dry_run = False
        br.active_window_title = lambda t=title: t
        asyncio.run(br.run(f"再记一行，{line}"))
        typed = [e.text for e in be.posted if e.kind == "unicode"]
        sp = prov.calls[0]["messages"][0].content
        check("notepad", i, f"dedupe_enter:{title}", typed == [line] and "NEVER press `return` and re-type" in sp, f"typed={typed}")

    # Click far away inside Notepad still keeps dedupe guard
    br, _p, be, _ = _brain([
        'click 200 200\ntype "测试不重复"\n',
        'click 400 350\ntype "测试不重复"\ndone "ok"\n',
    ], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    br.cfg.dry_run = False
    br.active_window_title = lambda: "*a - Notepad"
    asyncio.run(br.run("记下测试不重复"))
    check("notepad", 26, "dedupe_click_far", len([e for e in be.posted if e.kind == "unicode"]) == 1)

    # Clear with Ctrl+A + Backspace DOES allow re-typing
    br, _p, be, _ = _brain([
        'type "重写内容"\n',
        'press ctrl+a\npress backspace\ntype "重写内容"\ndone "ok"\n',
    ], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    br.cfg.dry_run = False
    br.active_window_title = lambda: "*a - Notepad"
    asyncio.run(br.run("重写内容"))
    check("notepad", 27, "retype_after_clear", len([e for e in be.posted if e.kind == "unicode"]) == 2)

    # Dialog & single-close safety
    for i, task in enumerate(["不要保存", "不保存", "取消"], 28):
        br, _p, be, _ = _brain(['press alt+f4\ndone "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        br.cfg.dry_run = False
        br.active_window_title = lambda: "*a - Notepad"
        asyncio.run(br.run(task))
        check("notepad", i, f"dialog_no_f4:{task}", not any(e.kind == "key_down" and e.key == "f4" for e in be.posted))

    # ============================================================== 5. AGENT APPS (30)
    handoff_submit = [
        ("交给 ChatGPT：帮我总结今天的提交记录", "chatgpt", True),
        ("交给 Antigravity：修复登录超时问题", "antigravity", True),
        ("交给 DeepSeek Harness：优化并发调度", "deepseek", True),
        ("让 ChatGPT 帮我写一段周报", "chatgpt", True),
        ("让 Antigravity 检查一下单元测试", "antigravity", True),
    ]
    for i, (phrase, expect_key, want_submit) in enumerate(handoff_submit, 1):
        dt = desktop_tasks.parse_desktop_task(phrase)
        check("agent", i, f"handoff:{phrase[:16]}", dt is not None and expect_key in str(dt.app).lower() and dt.submit == want_submit, f"got={dt}")

    handoff_fill = [
        ("填入 ChatGPT：这是草稿内容", False),
        ("填入 Antigravity：先别发送，检查配置", False),
        ("填入 DeepSeek Harness：解释这段日志", False),
    ]
    for i, (phrase, want_submit) in enumerate(handoff_fill, 6):
        dt = desktop_tasks.parse_desktop_task(phrase)
        check("agent", i, f"fill_only:{phrase[:16]}", dt is not None and dt.submit == want_submit, f"got={dt}")

    # Resolve agent/dev apps
    for i, name in enumerate(["Antigravity", "VS Code", "Cursor", "PowerShell", "终端", "cmd", "Visual Studio Code", "豆包"], 9):
        check("agent", i, f"resolve:{name}", resolve_target(name) is not None, f"got={resolve_target(name)}")

    # Protected alt+f4 on Antigravity / Freedive (6 titles)
    for i, title in enumerate([
        "Freefall-win - Antigravity",
        "project - Antigravity",
        "Freedive Dive Bar",
        "Freedive for Windows",
        "settings - freefall",
        "反重力工作区",
    ], 17):
        br, _p, be, _ = _brain(['press alt+f4\ndone "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        br.cfg.dry_run = False
        br.active_window_title = lambda t=title: t
        asyncio.run(br.run("把记事本关掉"))
        check("agent", i, f"protect_f4:{title}", not any(e.kind == "key_down" and e.key == "f4" for e in be.posted))

    # Multi-task / parallel Q&A with agent apps
    for i, phrase in enumerate([
        "打开VS Code查代码，另外问一下什么是Redis",
        "同时帮我打开终端和问一下asyncio.gather怎么用",
        "打开Antigravity，顺便问一下Git rebase和merge的区别",
    ], 23):
        ps = split_tasks(phrase)
        check("agent", i, f"parallel:{phrase[:18]}", len(ps) >= 2 and any(p.lane == "gui" for p in ps) and any(p.lane == "parallel_qa" for p in ps), f"got={ps}")

    # Queue intents while busy
    for i, phrase in enumerate([
        "做完这个再打开Antigravity",
        "接着帮我打开VS Code",
        "顺便问一下什么是MCP协议",
    ], 26):
        check("agent", i, f"queue_intent:{phrase[:14]}", is_queue_intent(phrase))

    # Editor dedupe in VS Code & Cursor too
    br, _p, be, _ = _brain([
        'press return\ntype "def foo(): pass"\n',
        'press return\ntype "def foo(): pass"\ndone "ok"\n',
    ], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    br.cfg.dry_run = False
    br.active_window_title = lambda: "main.py - Visual Studio Code"
    asyncio.run(br.run("输入 def foo(): pass"))
    check("agent", 29, "vscode_enter_dedupe", len([e for e in be.posted if e.kind == "unicode"]) == 1)

    # Mixed action + question stays GUI
    check("agent", 30, "mixed_stays_gui", classify_lane("打开Antigravity问一下怎么修复这个报错") == "gui")

    total_pass = sum(v[0] for v in stats.values())
    total_all = sum(v[1] for v in stats.values())
    return total_pass, total_all, {k: (v[0], v[1]) for k, v in stats.items()}, failures


if __name__ == "__main__":
    p, t, st, fails = run_suite()
    print(f"FIVE_APP_STRESS: {p}/{t} PASSED ({len(fails)} FAILED)")
    for k, (kp, kt) in st.items():
        print(f"  {k:10s}: {kp}/{kt}")
    for f in fails:
        print(" ", f)
    sys.exit(0 if not fails else 1)
