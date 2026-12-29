"""Tests for multi-task decomposition, sequential auto-chaining, and safe parallel Q&A lane."""
from __future__ import annotations

import asyncio

from freedive.config import Config
from freedive.server.session import Session
from freedive.tasks.orchestrator import (
    classify_lane,
    format_chain_context,
    is_chained_dependency,
    is_queue_intent,
    split_tasks,
)


def test_single_app_workflow_stays_one_task():
    text = "打开b站，然后搜索阿程的小房车之旅，点开最新的视频，之后给它点赞"
    parts = split_tasks(text)
    assert len(parts) == 1
    assert parts[0].lane == "gui"
    assert parts[0].text == text


def test_noun_list_with_yiji_does_not_split():
    text = "把这个待整理0217和20261114以及20261024文件夹都放到一个新建的文件夹里。"
    parts = split_tasks(text)
    assert len(parts) == 1
    assert parts[0].lane == "gui"
    assert parts[0].text == text


def test_compound_utterance_splits_multiple_gui_tasks():
    parts = split_tasks("打开计算器算12*15，顺便打开记事本记下结果")
    assert len(parts) == 2
    assert parts[0].lane == "gui"
    assert parts[1].lane == "gui"
    assert "计算器" in parts[0].text
    assert "记事本" in parts[1].text
    assert parts[1].depends_on_prev is True


def test_compound_utterance_splits_gui_and_parallel_qa():
    parts = split_tasks("打开b站搜猫，顺便问一下今天星期几")
    assert len(parts) == 2
    assert parts[0].lane == "gui"
    assert parts[1].lane == "parallel_qa"


def test_yibian_pattern_splits_parallel():
    parts = split_tasks("一边打开记事本记录明天买菜一边问一下什么是量子计算")
    assert len(parts) == 2
    assert parts[0].lane == "gui"
    assert parts[1].lane == "parallel_qa"


def test_semicolon_and_multiple_opens_split():
    parts = split_tasks("打开记事本写hello；打开画图画一只猫")
    assert len(parts) == 2
    assert "记事本" in parts[0].text
    assert "画图" in parts[1].text

    parts2 = split_tasks("打开记事本，再打开计算器，再打开画图")
    assert len(parts2) == 3


def test_queue_intent_and_chain_dependency():
    assert is_queue_intent("做完这个再打开记事本")
    assert is_queue_intent("顺便问一下北京天气")
    assert is_queue_intent("接着帮我算一下25*16")
    assert not is_queue_intent("打开b站")
    assert is_chained_dependency("算12*15", "打开记事本记下结果")
    assert not is_chained_dependency("打开画图", "打开音乐")
    assert classify_lane("什么是TCP协议？") == "parallel_qa"


def test_format_chain_context_includes_done_and_upcoming():
    ctx = format_chain_context(
        [("算12*15", "done", "结果是 180")],
        upcoming=["打开记事本记下结果"],
    )
    assert "180" in ctx
    assert "打开记事本记下结果" in ctx
    assert "Completed tasks" in ctx
    assert "Queued next tasks" in ctx


def test_session_sequential_queue_auto_advances_and_passes_context():
    async def run():
        cfg = Config(provider="fake:demo", decider="local", dry_run=True)
        s = Session(cfg, ws=None)
        s.modes = {"dry-run", "drive"}
        s.mode = "dry-run"
        started = []

        async def fake_start(text, mode=None, provider=None, decider=None, key=None, *, editor=None, routine=None, view=None, context=None):
            started.append((text, key, context))
            t = s.tasks.activate(key) if key else s.tasks.add(text, activate=True)
            s.current = t.id
            s.tasks.note(f"summary for {text}", t.id)
            s.tasks.done(t.id)
            s.current = None
            s.chain_results.append((t.title, "done", f"summary for {text}"))
            if s.task_queue:
                await s._advance_queue()
            return s.describe(t)

        # Queue 2 tasks manually and run the chain
        t1 = s.tasks.add("打开计算器算12*15", activate=True)
        t2 = s.tasks.add("打开记事本记下结果", activate=False)
        s.task_queue.append((t2.id, t2.title, None))
        s.current = t1.id
        s.tasks.note("180", t1.id)
        s.tasks.done(t1.id)
        s.current = None
        s.chain_results.append((t1.title, "done", "180"))
        ok = await s._advance_queue()
        assert ok is True
        assert started == [] or len(started) == 0  # replaced below
        s.close() if False else await s.close()

    # Use real monkeypatched start on session instance
    async def run2():
        cfg = Config(provider="fake:demo", decider="local", dry_run=True)
        s = Session(cfg, ws=None)
        s.modes = {"dry-run", "drive"}
        s.mode = "dry-run"
        seen = []

        async def fake_start(text, mode=None, provider=None, decider=None, key=None, **kw):
            seen.append((text, key, kw.get("context")))
            t = s.tasks.activate(key) if key else s.tasks.add(text, activate=True)
            s.tasks.done(t.id)
            return s.describe(t)

        s.start = fake_start  # type: ignore[method-assign]
        t1 = s.tasks.add("打开计算器算12*15", activate=True)
        t2 = s.tasks.add("打开记事本记下结果", activate=False)
        t3 = s.tasks.add("打开画图画太阳", activate=False)
        s.task_queue.append((t2.id, t2.title, None))
        s.task_queue.append((t3.id, t3.title, None))
        s.chain_results.append((t1.title, "done", "180"))
        s.tasks.done(t1.id)
        assert await s._advance_queue() is True
        assert seen[0][0] == "打开记事本记下结果"
        assert "180" in (seen[0][2] or "")
        assert "打开画图画太阳" in (seen[0][2] or "")
        await s.stop(notify=False)
        assert not s.task_queue
        await s.close()

    asyncio.run(run2())


def test_session_parallel_qa_runs_concurrently(monkeypatch):
    async def run():
        cfg = Config(provider="fake:demo", decider="local", dry_run=True)
        s = Session(cfg, ws=None)
        s.modes = {"dry-run", "drive"}
        s.mode = "dry-run"
        emitted = []

        async def fake_emit(kind, **data):
            emitted.append((kind, data))

        class FastProvider:
            async def stream(self, messages, images=(), max_tokens=200):
                await asyncio.sleep(0.02)
                yield f"回答:{messages[-1].content}"

        monkeypatch.setattr("freedive.server.session.get_provider", lambda *_a, **_kw: FastProvider())
        s.emit = fake_emit  # type: ignore[method-assign]
        t1 = s._spawn_parallel("什么是Python？")
        t2 = s._spawn_parallel("什么是Rust？")
        await asyncio.gather(*list(s.parallel_jobs.values()))
        says = [d["text"] for k, d in emitted if k == "say" and d.get("parallel")]
        assert len(says) == 2
        assert any("Python" in x for x in says)
        assert any("Rust" in x for x in says)
        assert s.tasks.get(t1.id).status == "done"
        assert s.tasks.get(t2.id).status == "done"
        await s.close()

    asyncio.run(run())


def test_session_stop_cancels_queue_and_parallel_jobs(monkeypatch):
    async def run():
        cfg = Config(provider="fake:demo", decider="local", dry_run=True)
        s = Session(cfg, ws=None)
        s.modes = {"dry-run", "drive"}
        s.mode = "dry-run"

        class SlowProvider:
            async def stream(self, messages, images=(), max_tokens=200):
                await asyncio.sleep(10)
                yield "late"

        monkeypatch.setattr("freedive.server.session.get_provider", lambda *_a, **_kw: SlowProvider())
        t_p = s._spawn_parallel("慢问题")
        t_q = s.tasks.add("排队任务", activate=False)
        s.task_queue.append((t_q.id, t_q.title, None))
        await asyncio.sleep(0.02)
        await s.stop(notify=False)
        assert not s.task_queue
        assert not s.parallel_jobs
        assert t_p.id in s.stopped
        assert t_q.id in s.stopped
        await s.close()

    asyncio.run(run())


def test_multitask_bare_zai_and_parallel_qa():
    from freedive.tasks.orchestrator import strip_queue_prefix

    assert [s.text for s in split_tasks("打开画图再打开记事本")] == ["打开画图", "打开记事本"]
    assert [s.text for s in split_tasks("打开设置再打开资源管理器")] == ["打开设置", "打开资源管理器"]
    assert len(split_tasks("我想再打开记事本")) == 1

    s1 = split_tasks("一边打开记事本一边问今天星期几")
    assert [(s.text, s.lane) for s in s1] == [("打开记事本", "gui"), ("问今天星期几", "parallel_qa")]

    s2 = split_tasks("打开浏览器搜索人工智能，顺便讲个冷笑话")
    assert [(s.text, s.lane) for s in s2] == [("打开浏览器搜索人工智能", "gui"), ("讲个冷笑话", "parallel_qa")]

    assert strip_queue_prefix("做完这个再打开计算器") == "打开计算器"


def test_session_clear_queue_on_new_command_and_failure():
    async def run():
        cfg = Config(provider="fake:demo", decider="local", dry_run=True)
        s = Session(cfg, ws=None)
        s.modes = {"dry-run", "drive"}
        s.mode = "dry-run"
        qt = s.tasks.add("残留子任务", activate=False)
        s.task_queue.append((qt.id, qt.title, None))
        s.chain_results.append(("旧任务", "done", "180"))
        s._clear_task_queue()
        assert not s.task_queue
        assert not s.chain_results
        assert qt.id in s.stopped
        await s.close()

    asyncio.run(run())


def test_session_chained_subtask_keeps_windows_utility(monkeypatch):
    async def run():
        cfg = Config(provider="fake:demo", decider="local", dry_run=False)
        s = Session(cfg, ws=None)
        s.modes = {"dry-run", "drive"}
        s.mode = "drive"
        s.consent = True
        s.capabilities = {"windows.utilities"}
        s.local = False
        called = []

        def fake_start_instant(text, intent, mode=None, decider=None, *, key=None, **_kw):
            called.append((text, intent.kind, intent.utility, key))
            return {"task_id": key or 1, "title": text}

        s.start_instant = fake_start_instant  # type: ignore[method-assign]
        t_q = s.tasks.add("打开计算器算12×15", activate=False)
        await s.start(
            "打开计算器算12×15",
            key=t_q.id,
            context="Queued next tasks (do NOT start them yet; focus only on the current task):\n- 打开记事本记下结果",
        )
        assert len(called) == 1
        assert called[0][2] == "calculator"
        assert called[0][3] == t_q.id
        await s.close()

    asyncio.run(run())

