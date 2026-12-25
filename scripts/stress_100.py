"""100-round adversarial verification harness for Freedive's common failure modes.

Covers:
  - 35 compound-sentence vs noun-list splitting cases (orchestrator.py)
  - 20 Windows 11 target resolution / alias / dedupe cases (win_open.py)
  - 25 guard & loop safety cases (alt+f4, editor Enter dedupe, search Enter reset,
    A/B click loop cap, 14-click flood cap, duplicate open suppression)
  - 20 ASR command-only correction vs dictation-preservation cases (asr_corrector.py)
Total: 100 adversarial checks.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from freedive.act.win_open import _PROCESS_ALIASES, open_site_key, open_target_key, resolve_target
from freedive.audio.asr_corrector import correct_command_text
from freedive.tasks.orchestrator import classify_lane, is_chained_dependency, is_queue_intent, split_tasks


def _make_brain(replies: list[str], **cfg_kw):
    from test_brain import make
    return make(replies, **cfg_kw)


def run_all() -> tuple[int, int, list[str]]:
    passed = 0
    failures: list[str] = []

    def check(idx: int, name: str, ok: bool, detail: str = "") -> None:
        nonlocal passed
        if ok:
            passed += 1
        else:
            failures.append(f"[FAIL #{idx:03d}] {name} {detail}")

    # --- Group 1: 35 splitting / noun-list / lane-routing checks ---
    single_cases = [
        "把这个待整理0217和20261114以及20261024文件夹都放到一个新建的文件夹里。",
        "把桌面的111.txt、ss.txt以及opencode.txt移到归档目录",
        "将A、B、C以及D四个文件复制到D盘备份",
        "把下载文件夹里的pdf和docx还有xlsx都整理到一个文件夹",
        "我把那个待整理0217，以及20261114，还有20261024，这三个文件夹整理一下，放到新的文件夹里。",
        "打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞",
        "打开百度搜索FastAPI教程并点开第一个结果",
        "打开记事本，记录一下今天完成了接口联调和测试",
        "打开画图，画一个五颜六色的正方体",
        "给这个正方体上个色吧",
        "不要保存。",
        "把代整理0217移到整理文件夹里",
        "帮我把桌面上的照片和视频以及音频分类整理一下",
        "打开Chrome访问GitHub并查看Star数",
        "把当前这个输入窗口的那几个字去掉",
        "在终端输入git add、git commit以及git push",
        "把今天和昨天以及前天的日志文件打包",
        "在VS Code里打开app.py并查找main函数",
    ]
    for i, text in enumerate(single_cases, 1):
        parts = split_tasks(text)
        check(i, f"single:{text[:28]}", len(parts) == 1, f"got={[(p.lane, p.text) for p in parts]}")

    multi_cases = [
        ("打开计算器算12*15，顺便打开记事本记下结果", 2, "gui"),
        ("打开记事本写明天买菜；再打开画图画一只猫", 2, "gui"),
        ("打开b站搜猫，顺便问一下今天星期几", 2, "parallel_qa"),
        ("一边打开记事本记录需求一边问一下什么是Rust", 2, "parallel_qa"),
        ("打开计算器，再打开记事本，再打开画图", 3, "gui"),
        ("打开VS Code查代码，另外问一下什么是Redis", 2, "parallel_qa"),
        ("同时帮我打开终端和问一下asyncio.gather怎么用", 2, "parallel_qa"),
        ("打开设置；打开任务管理器；顺便问一下内存占用高的原因", 3, "parallel_qa"),
        ("打开Edge浏览器搜Go教程，另外帮我打开计算器算64*32", 2, "gui"),
        ("打开百度搜FastAPI，完成后再打开记事本记下链接", 2, "gui"),
        ("打开记事本记下待办，然后帮我查一下今天北京天气", 2, "gui"),
        ("打开画图画太阳; 打开计算器算9*9; 顺便问一下什么是HTTP3", 3, "parallel_qa"),
    ]
    for j, (text, min_n, need_lane) in enumerate(multi_cases, len(single_cases) + 1):
        parts = split_tasks(text)
        ok = len(parts) >= min_n and any(p.lane == need_lane for p in parts)
        if need_lane == "parallel_qa":
            ok = ok and any(p.lane == "gui" for p in parts)
        check(j, f"multi:{text[:28]}", ok, f"got={[(p.lane, p.text) for p in parts]}")

    lane_checks = [
        ("打开终端问一下git rebase怎么用", "gui"),
        ("关闭设置并解释一下DNS原理", "gui"),
        ("什么是HTTP 401和403的区别？", "parallel_qa"),
        ("Python里列表和元组的区别是什么？", "parallel_qa"),
        ("今天星期几？", "parallel_qa"),
    ]
    base = len(single_cases) + len(multi_cases)
    for k, (text, want) in enumerate(lane_checks, base + 1):
        got = classify_lane(text)
        check(k, f"lane:{text[:28]}", got == want, f"got={got} want={want}")

    # --- Group 2: 20 Windows target resolution / alias / dedupe checks ---
    open_checks = [
        ("explorer.exe shell:Downloads", lambda r: r == ("uri", "shell:Downloads")),
        ("explorer shell:Desktop", lambda r: r == ("uri", "shell:Desktop")),
        ("explorer.exe shell:Documents", lambda r: r == ("uri", "shell:Documents")),
        ("explorer.exe shell:Pictures", lambda r: r == ("uri", "shell:Pictures")),
        ("explorer.exe shell:RecycleBinFolder", lambda r: r == ("uri", "shell:RecycleBinFolder")),
        ("ms-settings:", lambda r: r == ("uri", "ms-settings:")),
        ("ms-settings:network", lambda r: r == ("uri", "ms-settings:network")),
        ("Notepad", lambda r: r is not None),
        ("Calculator", lambda r: r is not None),
        ("PowerShell", lambda r: r is not None),
        ("cmd", lambda r: r is not None),
        ("wt", lambda r: r is not None),
        ("Paint", lambda r: r is not None),
        ("Visual Studio Code", lambda r: r is not None),
    ]
    for m, (name, pred) in enumerate(open_checks, 36):
        res = resolve_target(name)
        check(m, f"resolve:{name}", pred(res), f"got={res}")

    check(50, "alias:powershell->wt", "windowsterminal.exe" in _PROCESS_ALIASES["powershell.exe"])
    check(51, "alias:cmd->wt", "windowsterminal.exe" in _PROCESS_ALIASES["cmd.exe"])
    check(52, "alias:wt->wt", "windowsterminal.exe" in _PROCESS_ALIASES["wt.exe"])
    check(53, "alias:code.cmd->code.exe", "code.exe" in _PROCESS_ALIASES["code.cmd"])
    check(54, "dedupe:b站==url", open_target_key("b站") == open_target_key("https://www.bilibili.com/"))
    check(55, "dedupe:site:bilibili", open_site_key("b站") == open_site_key("https://search.bilibili.com/all?keyword=x"))

    # --- Group 3: 25 guard & loop safety checks ---
    # 56-62: alt+f4 blocked on dialog-only tasks
    for idx, phrase in enumerate(["不要保存", "不要保存。", "不保存", "别保存", "取消", "确定", "保存"], 56):
        b, _p, be, _ = _make_brain(['press alt+f4\ndone "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        b.cfg.dry_run = False
        b.active_window_title = lambda: "无标题 - 画图"
        asyncio.run(b.run(phrase))
        check(idx, f"close_guard_dialog:{phrase}", not any(e.kind == "key_down" and e.key == "f4" for e in be.posted))

    # 63-66: alt+f4 blocked on protected apps
    for idx, title in enumerate([
        "Freefall-win - Antigravity",
        "Freedive Dive Bar",
        "Freedive for Windows",
        "Untitled - freefall",
    ], 63):
        b, _p, be, _ = _make_brain(['press alt+f4\ndone "ok"\n'], max_turns=2, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        b.cfg.dry_run = False
        b.active_window_title = lambda t=title: t
        asyncio.run(b.run("把记事本关掉"))
        check(idx, f"close_guard_protected:{title}", not any(e.kind == "key_down" and e.key == "f4" for e in be.posted))

    # 67: 2nd alt+f4 blocked when single close
    b, _p, be, _ = _make_brain(["press alt+f4\n", 'press alt+f4\ndone "ok"\n'], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    b.cfg.dry_run = False
    b.active_window_title = lambda: "*note - Notepad"
    asyncio.run(b.run("把记事本关掉"))
    check(67, "close_guard_second_alt_f4", sum(e.kind == "key_down" and e.key == "f4" for e in be.posted) == 1)

    # 68: explicit multi-close allows 2 alt+f4
    b, _p, be, _ = _make_brain(["press alt+f4\n", 'press alt+f4\ndone "ok"\n'], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    b.cfg.dry_run = False
    b.active_window_title = lambda: "*note - Notepad"
    asyncio.run(b.run("把这两个记事本都关掉"))
    check(68, "close_guard_multi_allowed", sum(e.kind == "key_down" and e.key == "f4" for e in be.posted) == 2)

    # 69-74: editor Enter keeps duplicate-type guard across editors
    for idx, title in enumerate([
        "*todo - Notepad",
        "文档1 - 记事本",
        "notes.md - Visual Studio Code",
        "app.py - Cursor",
        "daily - Obsidian",
        "报告 - WPS 文字",
    ], 69):
        b, _p, be, _ = _make_brain([
            'press return\ntype "明天下午三点开会。"\n',
            'press return\ntype "明天下午三点开会。"\ndone "ok"\n',
        ], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
        b.cfg.dry_run = False
        b.active_window_title = lambda t=title: t
        asyncio.run(b.run("再记一行，明天下午三点开会。"))
        typed = [e.text for e in be.posted if e.kind == "unicode"]
        check(idx, f"editor_dedupe:{title}", typed == ["明天下午三点开会。"], f"typed={typed}")

    # 75: browser Enter STILL resets duplicate-type guard
    b, _p, be, _ = _make_brain([
        'click 450 68\ntype "阿程的小房车之旅"\npress return\n',
        'click 450 68\ntype "阿程的小房车之旅"\npress return\ndone "ok"\n',
    ], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    b.cfg.dry_run = False
    b.active_window_title = lambda: "哔哩哔哩 - Microsoft Edge"
    asyncio.run(b.run("打开b站搜索阿程的小房车之旅"))
    check(75, "browser_enter_resets_type", len([e for e in be.posted if e.kind == "unicode"]) == 2)

    # 76: alternating A/B click loop cut gracefully
    b, _p, be, _ = _make_brain(["click 100 100\nclick 200 200\n" * 15, 'done "ok"\n'], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    b.cfg.dry_run = False
    r = asyncio.run(b.run("点击按钮"))
    check(76, "ab_loop_graceful_cap", r.status == "done" and sum(e.kind == "mouse_down" for e in be.posted) == 3)

    # 77: 14-click storm capped at 10 without guard_stop
    b, _p, be, _ = _make_brain(["click 480 95\n" * 14, 'done "ok"\n'], max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.005)
    b.cfg.dry_run = False
    r = asyncio.run(b.run("上色"))
    check(77, "storm_graceful_cap", r.status == "done" and sum(e.kind == "mouse_down" for e in be.posted) == 10)

    # 78-80: duplicate open suppression + explicit reopen
    b, _p, _be, _ = _make_brain(['open "https://www.bilibili.com"\n', 'open "b站"\n', 'done "ok"\n'])
    r = asyncio.run(b.run("打开b站"))
    check(78, "dup_open_alias_skipped", any(t.extra.get("verdict") == "skip_duplicate_open" for t in r.timings))

    b, _p, _be, _ = _make_brain(['open "https://www.bilibili.com"\n', 'open "https://search.bilibili.com/all?keyword=x"\n', 'done "ok"\n'])
    r = asyncio.run(b.run("打开b站搜猫"))
    check(79, "dup_open_subdomain_skipped", any(t.extra.get("verdict") == "skip_duplicate_open" for t in r.timings))

    b, _p, _be, _ = _make_brain(['open "https://www.bilibili.com"\n', 'open "b站"\n', 'done "ok"\n'])
    r = asyncio.run(b.run("重新打开b站"))
    check(80, "reopen_allowed", all(t.extra.get("verdict") != "skip_duplicate_open" for t in r.timings))

    # --- Group 4: 20 ASR command-only correction vs dictation-preservation checks ---
    asr_cases = [
        ("把这个计时的关掉", "记事本"),
        ("打开计时的", "记事本"),
        ("打开计事本", "记事本"),
        ("打开计时本", "记事本"),
        ("打开计蒜器", "计算器"),
        ("打开计算气", "计算器"),
        ("打开逼站", "B站"),
        ("打开必站", "B站"),
        ("打开哔哩哔哩", "B站"),
        ("打开孤哥浏览器", "谷歌浏览器"),
        ("打开骨哥浏览器", "谷歌浏览器"),
        ("打开维瓦多", "Vivado"),
        ("打开威斯扣德", "VS Code"),
        ("打开威信", "微信"),
        ("打开建映", "剪映"),
        ("打开麦特拉布", "MATLAB"),
        ("在当前输入框输入“打开逼站和计蒜器”", "打开逼站和计蒜器"),
        ("在记事本输入“维瓦多和孤哥浏览器”", "维瓦多和孤哥浏览器"),
        ("输入今天去买菜", "输入今天去买菜"),
        ("请问什么是Docker", "请问什么是Docker"),
    ]
    for idx, (src, expect) in enumerate(asr_cases, 81):
        out = correct_command_text(src)
        check(idx, f"asr:{src[:22]}", expect in out, f"got={out!r} expect={expect!r}")

    return passed, 100, failures


if __name__ == "__main__":
    passed, total, failures = run_all()
    print(f"STRESS_100: {passed}/{total} PASSED ({len(failures)} FAILED)")
    for f in failures:
        print(" ", f)
    sys.exit(0 if not failures else 1)
