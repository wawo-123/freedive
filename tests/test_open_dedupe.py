"""Repeated `open` calls must not launch duplicate browser tabs/windows."""
from __future__ import annotations

import asyncio

from freedive.act.win_open import open_site_key, open_target_key
from test_brain import make


def test_open_target_key_equates_site_aliases_and_urls():
    assert open_target_key("b站") == open_target_key("https://www.bilibili.com/")
    assert open_target_key("哔哩哔哩") == open_target_key("http://bilibili.com")
    assert open_target_key("https://www.bilibili.com/video/BV1") == "url:bilibili.com/video/BV1"
    assert open_target_key("Downloads") == open_target_key("下载")
    assert open_target_key("记事本") == "app:记事本"
    assert open_site_key("b站") == open_site_key("https://search.bilibili.com/all?keyword=x")
    assert open_site_key("https://github.com/a") == "site:github.com"
    assert open_site_key("记事本") == ""


def test_brain_skips_duplicate_open_in_same_task():
    brain, provider, _backend, _ = make([
        'open "https://www.bilibili.com"\n',
        'open "b站"\n',
        'done "ok"\n',
    ])
    result = asyncio.run(brain.run("打开b站，然后搜索视频"))
    assert result.status == "done"
    opens = [t for t in result.timings if t.command.startswith("open ")]
    assert len(opens) == 2
    assert opens[0].extra.get("verdict") != "skip_duplicate_open"
    assert opens[1].extra.get("verdict") == "skip_duplicate_open"
    assert "skipped: duplicate open" in brain.confirmed[-2:][0] or any(
        "skipped: duplicate open" in c for c in brain.confirmed
    )
    # Feedback reaches the planner on the next request if the task continued.
    texts = [call["messages"][1].content for call in provider.calls]
    assert any("Skipped duplicate open" in t for t in texts)


def test_brain_skips_second_open_on_same_site():
    brain, provider, _backend, _ = make([
        'open "https://www.bilibili.com"\n',
        'open "https://search.bilibili.com/all?keyword=test"\n',
        'done "ok"\n',
    ])
    result = asyncio.run(brain.run("打开b站，然后搜索视频"))
    opens = [t for t in result.timings if t.command.startswith("open ")]
    assert len(opens) == 2
    assert opens[1].extra.get("verdict") == "skip_duplicate_open"
    assert "this app/site was already opened" in provider.calls[2]["messages"][1].content


def test_explicit_reopen_intent_is_not_blocked():
    brain, _provider, _backend, _ = make([
        'open "https://www.bilibili.com"\n',
        'open "b站"\n',
        'done "ok"\n',
    ])
    result = asyncio.run(brain.run("重新打开b站"))
    opens = [t for t in result.timings if t.command.startswith("open ")]
    assert len(opens) == 2
    assert all(t.extra.get("verdict") != "skip_duplicate_open" for t in opens)


def test_prompt_forbids_second_open_for_existing_target():
    from freedive.brain.prompt import _WINDOWS_COMPACT
    assert "Never call `open` again" in _WINDOWS_COMPACT
    assert "another tab/window" in _WINDOWS_COMPACT
    assert "Track multi-step progress" in _WINDOWS_COMPACT


def test_type_allowed_again_after_press_return():
    brain, _provider, backend, _ = make([
        'click 450 68\ntype "阿程的小房车之旅"\npress return\n',
        'click 450 68\ntype "阿程的小房车之旅"\npress return\ndone "ok"\n',
    ], max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("打开b站，然后搜索阿程的小房车之旅"))
    assert result.status == "done"
    typed = [e.text for e in backend.posted if e.kind == "unicode"]
    assert typed == ["阿程的小房车之旅", "阿程的小房车之旅"]
    assert not any("skipped: duplicate type" in c for c in brain.confirmed)


def test_type_allowed_again_after_clicking_far_field():
    brain, _provider, backend, _ = make([
        'click 100 100\ntype "query"\n',
        'click 400 200\ntype "query"\ndone "ok"\n',
    ], max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("fill both boxes"))
    assert result.status == "done"
    typed = [e.text for e in backend.posted if e.kind == "unicode"]
    assert typed == ["query", "query"]


def test_active_window_title_fallback_in_context():
    brain, provider, _backend, _ = make(['done "ok"\n'])
    brain.active_window_title = lambda: "终于找到心心念念的正宗藏香猪了_哔哩哔哩_bilibili"
    result = asyncio.run(brain.run("给视频点赞"))
    assert result.status == "done"
    assert "Active window (untrusted title): 终于找到心心念念的正宗藏香猪了_哔哩哔哩_bilibili" in provider.calls[0]["messages"][1].content


def test_notepad_return_does_not_allow_duplicate_line():
    brain, provider, backend, _ = make([
        'click 300 200\npress end\npress return\ntype "明天我还想吃鸡腿。"\nwait 300\n',
        'press return\ntype "明天我还想吃鸡腿。"\ndone "ok"\n',
    ], max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    brain.active_window_title = lambda: "*明天我要接着做其他画 - Notepad"
    result = asyncio.run(brain.run("你再记一行，明天我还想吃鸡腿。"))
    assert result.status == "done"
    typed = [e.text for e in backend.posted if e.kind == "unicode"]
    assert typed == ["明天我还想吃鸡腿。"]
    assert any("skipped: duplicate type" in c for c in brain.confirmed)
    assert "NEVER press `return` and re-type" in provider.calls[0]["messages"][0].content
