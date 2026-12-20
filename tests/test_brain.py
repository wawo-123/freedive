import asyncio
import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig, timing_table
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.providers.base import ProviderError
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame
from freefall.act.executor import ExecResult

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


def make(script, decider=None, delay=0.0, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    backend = DryRunBackend()
    ks = KillSwitch()
    provider = FakeProvider(script=script, chunk=5, delay_s=delay)
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, **cfg}),
        printer=lambda msg: None,
    )
    return brain, provider, backend, decider


def test_commands_dispatch_while_model_is_still_streaming():
    script = "click 10 10\n" + "x" * 200 + "\ndone \"ok\"\n"
    brain, provider, backend, _ = make(script, delay=0.005)
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    first = result.timings[0]
    # The click was dispatched long before the provider finished streaming.
    assert first.dispatched_t is not None
    assert provider.timing.done_at is not None
    assert brain.clock.from_mono(provider.timing.done_at) - first.dispatched_t > 0.1
    assert [e.kind for e in backend.posted][:3] == ["mouse_move", "mouse_down", "mouse_up"]


def test_lines_after_done_never_run():
    brain, provider, backend, _ = make('click 10 10\ndone "ok"\nclick 20 20\ntype "late"\n')
    result = asyncio.run(brain.run("test"))
    assert result.status == "done" and result.commands == 2
    assert [t.command for t in result.timings] == ["click 10 10", 'done "ok"']
    assert [e.kind for e in backend.posted].count("mouse_down") == 1
    assert not any(e.kind == "unicode" for e in backend.posted)


def test_cancelled_run_releases_held_input():
    brain, provider, backend, _ = make("hold shift\n" + "x" * 2000 + "\n", delay=0.01)

    async def go():
        task = asyncio.create_task(brain.run("t"))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if brain.executor.held.keys:
                break
        assert brain.executor.held.keys == ["shift"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    assert brain.executor.held.keys == []
    assert [(e.kind, e.key) for e in backend.posted][-1] == ("key_up", "shift")


def test_context_carries_held_modifiers_and_confirmed_commands():
    scripts = ["hold shift\nclick 5 5\n", 'release shift\ndone "ok"\n']
    brain, provider, backend, _ = make(scripts)
    result = asyncio.run(brain.run("select things"))
    assert result.status == "done" and result.turns == 2
    second_ctx = provider.calls[1]["messages"][1].content
    assert "Held modifiers: shift" in second_ctx
    # Held keys no longer need a confirmation: only sends, deletes, payments, credentials do.
    assert "click 5 5 (ok, simulated" in second_ctx and "would ask user" not in second_ctx
    assert "Mode: dry-run" in second_ctx
    assert brain.executor.held.describe() == "none"


def test_rejected_lines_feed_back_and_risky_commands_are_flagged():
    scripts = ["click 99999 1\n", 'type "pay now"\ndone "x"\n']
    decider = FakeDecider({"risk": 4})
    brain, provider, backend, _ = make(scripts, decider=decider)
    result = asyncio.run(brain.run("t"))
    ctx2 = provider.calls[1]["messages"][1].content
    assert "rejected 'click 99999 1'" in ctx2
    typed = [t for t in result.timings if t.command.startswith("type")][0]
    assert typed.extra["verdict"] == "confirm" and typed.extra["risk"] == 1.0
    assert "risk" in decider.calls[0]["questions"]


def test_live_mode_denies_unconfirmed_risky_action():
    brain, provider, backend, _ = make(['type "delete everything"\ndone "x"\n'], decider=FakeDecider({"risk": 4}))
    brain.cfg.dry_run = False
    brain.gate.live = True  # no confirm callback -> deny
    result = asyncio.run(brain.run("t"))
    assert backend.posted == []
    assert result.timings[0].extra["verdict"] == "deny"


def test_kill_switch_stops_run():
    brain, provider, backend, _ = make(["click 1 1\n" * 50], delay=0.01)

    async def go():
        async def kill():
            await asyncio.sleep(0.05)
            brain.killswitch.trigger("test")

        asyncio.create_task(kill())
        return await brain.run("t")

    result = asyncio.run(go())
    assert result.status == "stopped"
    assert len(result.timings) < 50


def test_step_done_verification_and_timing_table():
    brain, provider, backend, decider = make(['done "finished"\n'])
    result = asyncio.run(brain.run("t"))
    assert result.summary == "finished"
    assert any("step_done" in c["questions"] for c in decider.calls)
    table = timing_table(result.timings)
    assert "obs" in table and "done" in table


def test_no_commands_produces_feedback():
    brain, provider, backend, _ = make(["I think I should click.\n", 'done "ok"\n'])
    asyncio.run(brain.run("t"))
    assert "no valid command lines" in provider.calls[1]["messages"][1].content


def test_note_and_task_commands_update_store():
    brain, provider, backend, _ = make(['note "the button is blue"\ntask add "second job"\ndone "ok"\n'])
    asyncio.run(brain.run("first job"))
    titles = [t.title for t in brain.tasks.list()]
    assert titles == ["first job", "second job"]
    assert brain.tasks.notes() == ["the button is blue"]


def test_done_with_low_step_done_is_unverified_in_dry_run():
    brain, provider, backend, _ = make(['done "searched"\n'], decider=FakeDecider({"risk": 0, "step_done": 0.0}))
    result = asyncio.run(brain.run("t"))
    assert result.status == "unverified" and result.verified_p == 0.0
    assert "step_done p=0.00" in result.error and "dry-run" in result.error
    assert len(provider.calls) == 1


@pytest.mark.parametrize("after_action,expected,calls", [(False, "done", 2), (True, "error", 1)])
def test_only_actionless_transient_blip_is_retried(monkeypatch, after_action, expected, calls):
    monkeypatch.setattr("freefall.brain.loop.blip_delay", lambda exc: 0)
    # In dry-run the click text is accepted but nothing is posted.
    brain, provider, backend, _ = make("click 10 10\ndone \"ok\"\n", dry_run=not after_action,
                                       early_done_threshold=None)
    actual = provider.stream
    original_calls = len(provider.calls)
    attempts = 0

    def stream(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1 and after_action:
            async def first():
                yield "click 10 10\n"
                await asyncio.sleep(0.1)  # action reaches desktop, then model drops
                raise ProviderError("HTTP 503 from model", status=503)
            return first()
        if attempts == 1:
            async def first():
                raise ProviderError("HTTP 503 from model", status=503)
                yield  # pragma: no cover
            return first()
        # The fake uses its call list to choose the next scripted reply.
        return actual(*args, **kwargs)

    provider.stream = stream
    result = asyncio.run(brain.run("t"))
    assert result.status == expected and attempts == calls
    assert len(provider.calls) == original_calls + (0 if after_action else 1)
    if after_action:
        assert len(brain.timings) == 1
        assert not brain._turn_retried_once
    else:
        # The eventual action came from the retried real reply, never the failed request.
        assert [t.command for t in brain.timings][:1] == ["click 10 10"]
        assert brain._turn_retried_once


def clicks(backend):
    return [e for e in backend.posted if e.kind == "mouse_down"]


def test_early_step_done_ends_task_before_the_next_turn_acts():
    # The model would click again; step_done already sees the task complete.
    scripts = ["click 10 10\n", 'click 20 20\ndone "x"\n']
    decider = FakeDecider({"risk": 0, "step_done": 0.9}, delay_s=0.05)
    brain, provider, backend, _ = make(scripts, decider=decider, app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.verified_p == 0.9 and result.turns == 1
    assert "step_done" in result.summary
    # The second turn streamed (overlapped) but its click was held, then dropped.
    assert len(provider.calls) == 2
    assert len(clicks(backend)) == 1
    assert [t.command for t in result.timings] == ["click 10 10"]


def test_early_step_done_below_threshold_lets_the_turn_act():
    scripts = ["click 10 10\n", 'click 20 20\ndone "x"\n']
    decider = FakeDecider({"risk": 0, "step_done": 0.6}, delay_s=0.05)
    brain, provider, backend, _ = make(scripts, decider=decider, app_response_timeout_s=0.05)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "done" and result.turns == 2 and result.summary == "x"
    assert len(clicks(backend)) == 2


def test_early_step_done_is_off_in_dry_run_and_when_disabled():
    scripts = ["click 10 10\n", 'done "x"\n']
    for dry, thr in ((True, 0.8), (False, None)):
        brain, provider, backend, decider = make(scripts, app_response_timeout_s=0.05, early_done_threshold=thr)
        brain.cfg.dry_run = dry
        result = asyncio.run(brain.run("t"))
        assert result.turns == 2 and result.summary == "x"


def test_small_changes_never_trigger_needs_replan():
    brain, *_ = make(["done \"x\"\n"])
    f = Frame(b"", 1000, 500, 0.0)
    f.meta["changed_rect"] = []
    assert brain._small_change(f)
    f.meta["changed_rect"] = [0, 0, 50, 50]
    assert brain._small_change(f)
    f.meta["changed_rect"] = [0, 0, 400, 300]
    assert not brain._small_change(f)
    del f.meta["changed_rect"]
    assert not brain._small_change(f)


def test_a_new_window_is_never_a_small_change():
    brain, *_ = make(["done \"x\"\n"])
    base = Frame(b"", 1000, 500, 0.0)
    base.meta["windows"] = 1
    f = Frame(b"", 1000, 500, 1.0)
    f.meta.update(changed_rect=[10, 10, 40, 20], windows=1)
    assert brain._small_change(f, base)
    f.meta["windows"] = 2  # a small dialog opened
    assert not brain._small_change(f, base)
    g = Frame(b"", 1000, 560, 1.0)  # the captured area grew
    g.meta.update(changed_rect=[10, 10, 40, 20], windows=1)
    assert not brain._small_change(g, base)


def test_done_with_low_step_done_keeps_going_in_live_mode():
    scripts = ['done "too early"\n', 'done "really done"\n']
    brain, provider, backend, _ = make(scripts, decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=2)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert len(provider.calls) == 2
    assert "not done yet" in provider.calls[1]["messages"][1].content
    assert result.status == "unverified" and "no turns left" in result.error


def test_step_done_timeout_does_not_report_success_or_repeat_an_action():
    class TimeoutDecider(FakeDecider):
        async def decide(self, questions, **kwargs):
            if questions[0].name == "step_done":
                raise TimeoutError("offline test")
            return await super().decide(questions, **kwargs)

    brain, provider, backend, _ = make(
        'click 10 10\ndone "selected"\n', decider=TimeoutDecider({"risk": 0}),
        dry_run=False, app_response_timeout_s=0.01,
    )
    result = asyncio.run(brain.run("select the row"))
    assert result.status == "unverified" and result.verified_p is None
    assert result.summary == "selected" and "step_done" in result.error
    assert len(provider.calls) == 1 and len(clicks(backend)) == 1


def test_missing_step_done_probability_is_unverified():
    from freefall.decide.base import Answer

    class NoProbability(FakeDecider):
        async def decide(self, questions, **kwargs):
            return [Answer("step_done", "predicate")]

    brain, *_ = make('done "ready"\n', decider=NoProbability(), dry_run=False)
    result = asyncio.run(brain.run("check the label"))
    assert result.status == "unverified" and result.verified_p is None


def test_missing_verifier_preserves_dry_run_and_explicit_opt_out():
    for options in ({"dry_run": True}, {"dry_run": False, "verify_done": False}):
        brain, *_ = make('done "ready"\n', **options)
        brain.decider = None
        result = asyncio.run(brain.run("check the label"))
        assert result.status == "done" and result.verified_p is None


def test_a_question_to_the_user_ends_the_run_instead_of_asking_again():
    """#94: the prompt says "If you need the user, use say". A turn that only
    asks must hand over to the user, not start another turn on the same
    screen and ask the same question again until max_turns."""
    question = 'say "Should I search YouTube or Google?"\n'
    brain, provider, backend, _ = make(question, max_turns=6, dry_run=False, app_response_timeout_s=0.01)
    result = asyncio.run(brain.run("search for news"))
    assert result.status == "asked" and result.turns == 1
    assert result.summary == "Should I search YouTube or Google?"
    assert len(provider.calls) == 1


def test_saying_while_acting_or_waiting_is_not_a_question():
    # Narration with an action, or with a wait for the page, keeps the run going.
    for turn in ('say "Opening Chrome"\npress cmd+space\n', 'say "Waiting for the page"\nwait 100\n'):
        brain, provider, _, _ = make([turn, 'done "ok"\n'], dry_run=False, app_response_timeout_s=0.01,
                                     early_done_threshold=None)
        result = asyncio.run(brain.run("open chrome"))
        assert result.status == "done" and result.turns == 2, turn


def test_a_question_after_some_work_still_hands_over():
    scripts = ["click 10 10\n", 'note "two results"\nsay "Which of the two results do you want?"\n']
    brain, provider, _, _ = make(scripts, decider=FakeDecider({"risk": 0, "step_done": 0.1}), max_turns=6,
                                 dry_run=False, app_response_timeout_s=0.01)
    result = asyncio.run(brain.run("open the result"))
    assert result.status == "asked" and result.turns == 2 and len(provider.calls) == 2


@pytest.mark.parametrize("status,attempts", [(400, 1), (401, 1), (503, 2)])
def test_retry_bounded_even_if_service_stays_down(status, attempts):
    brain, provider, backend, _ = make("")
    calls = []

    async def stream(*args, **kwargs):
        calls.append(1)
        raise ProviderError("unavailable", status=status, retry_after=0)
        yield

    provider.stream = stream
    result = asyncio.run(brain.run("test"))
    assert result.status == "error" and len(calls) == attempts
    assert not backend.posted


def test_each_turn_can_recover_without_repeating_previous_action():
    brain, provider, backend, _ = make("", max_turns=2)
    calls = []
    brain.feedback.append("keep this observation")
    brain.extra_images.append(brain.ring.newest())

    async def stream(messages, images, **kwargs):
        calls.append((messages[-1].content, len(images)))
        if len(calls) in (1, 3):
            raise ProviderError("busy", status=429, retry_after=0)
        yield "click 10 10\n" if len(calls) == 2 else 'done "ok"\n'

    provider.stream = stream
    result = asyncio.run(brain.run("test"))
    assert result.status == "done" and len(calls) == 4 and result.turns == 2
    assert len(clicks(backend)) == 1
    assert "keep this observation" in calls[1][0] and calls[1][1] == 2
    assert "click 10 10" in calls[3][0]


def test_stop_during_retry_wait_is_prompt():
    brain, provider, _, _ = make("")
    calls = []

    async def stream(*args, **kwargs):
        calls.append(1)
        asyncio.get_running_loop().call_later(.02, brain.killswitch.trigger, "stop")
        raise ProviderError("busy", status=503, retry_after=5)
        yield

    provider.stream = stream

    async def run():
        return await asyncio.wait_for(brain.run("test"), 1)

    assert asyncio.run(run()).status == "stopped" and len(calls) == 1


def test_undo_repeated_while_drawing_stops_before_erasing_another_stroke():
    scripts = [
        "stroke 10 10 30 30 50 10\nstroke 60 20 90 30 70 60\n",
        "press ctrl+z\npress ctrl+z\npress ctrl+z\npress ctrl+z\npress ctrl+z\n",
        'done "finished"\n',
    ]
    brain, provider, backend, _ = make(scripts, max_turns=5, early_done_threshold=None,
                                       verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("draw a rose"))
    assert result.status == "stopped" and "press ctrl+z" in result.summary
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 2
    assert result.turns == 2 and len(provider.calls) == 2
    assert not any(e.kind == "unicode" for e in backend.posted)


@pytest.mark.parametrize("keys", ["press ctrl+y", "press ctrl+shift+z"])
def test_redo_repeated_while_drawing_uses_same_guard(keys):
    brain, provider, backend, _ = make(
        ["stroke 10 10 30 30 50 10\n", (keys + "\n") * 4, 'done "x"\n'],
        max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("draw"))
    assert result.status == "stopped" and "press " + keys[6:] in result.summary
    assert sum(e.kind == "key_down" and e.key == ("z" if keys.endswith("z") else "y") for e in backend.posted) == 2
    assert len(provider.calls) == 2


def test_two_undos_can_fix_two_fresh_strokes_and_one_undo_can_be_explicitly_repeated():
    brain, provider, backend, _ = make(
        ["stroke 10 10 30 30 50 10\nstroke 60 20 90 30 70 60\n",
         "press ctrl+z\nstroke 30 10 60 40 80 20\npress ctrl+z\n",
         "press ctrl+z\n", 'done "ok"\n'],
        max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("draw"))
    assert result.status == "done"
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 3


@pytest.mark.parametrize("delay", ["wait 60\nmove 20 20\n", "inspect 10 10 200 200\nmove 20 20\n"])
def test_paint_guard_survives_pauses_and_pointer_moves(delay):
    brain, _, backend, _ = make(
        ["stroke 10 10 30 30 50 10\nstroke 60 20 90 30 70 60\n", (delay + "press ctrl+z\n") * 4, 'done "x"\n'],
        max_turns=3, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.001)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("draw"))
    assert result.status == "stopped" and "press ctrl+z" in result.summary
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 2


@pytest.mark.parametrize("delay", ["wait 60\nmove 20 20\n", "inspect 10 10 200 200\nmove 20 20\n"])
def test_paint_guard_catches_five_repeated_undos_across_planning_steps(delay):
    brain, _, backend, _ = make(
        ["stroke 10 10 30 30 50 10\nstroke 60 20 90 30 70 60\n",
         (delay + "press ctrl+z\n") * 2, (delay + "press ctrl+z\n") * 3, 'done "x"\n'],
        max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.001)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("draw"))
    assert result.status == "stopped" and "press ctrl+z" in result.summary
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 2


def test_a_fresh_stroke_can_help_repair_a_large_removal_batch():
    brain, _, backend, _ = make([
        "stroke 10 10 30 30 50 10\npress ctrl+z\npress ctrl+z\n",
        "stroke 30 10 60 40 80 20\npress ctrl+z\npress ctrl+z\npress ctrl+z\n", 'done "ok"\n'],
        max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.001)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("draw"))
    assert result.status == "stopped"
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 4


def test_paint_guard_does_not_carry_to_the_next_task():
    brain, _, backend, _ = make([
        "stroke 10 10 30 30 50 10\npress ctrl+z\npress ctrl+z\npress ctrl+z\n",
        "press ctrl+z\npress ctrl+z\npress ctrl+z\n", 'done "ok"\n'],
        max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    assert asyncio.run(brain.run("first drawing")).status == "stopped"
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 2
    brain.killswitch = brain.executor.killswitch = KillSwitch()
    assert asyncio.run(brain.run("a different task")).status == "done"
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 5


def test_failed_stroke_does_not_arm_the_paint_guard():
    brain, _, backend, _ = make(['stroke 10 10 30 30 50 10\n', 'press ctrl+z\n' * 6, 'done "ok"\n'],
                                max_turns=4, early_done_threshold=None, verify_done=False, app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    real = brain.executor.execute
    async def result(cmd, frame):
        if cmd.verb == "stroke":
            return ExecResult(cmd, error="bad stroke")
        return await real(cmd, frame)
    brain.executor.execute = result
    result = asyncio.run(brain.run("draw"))
    assert result.status == "stopped" and "连续 5 次" in result.summary
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 4


def test_normal_repeated_typing_still_uses_existing_limit_without_drawing():
    brain, provider, backend, _ = make(['type "hello"\n'] * 6 + ['done "ok"\n'],
                                       max_turns=7, early_done_threshold=None, verify_done=False,
                                       app_response_timeout_s=0.01)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run("t"))
    assert result.status == "stopped" and sum(e.kind == "unicode" for e in backend.posted) == 4
    assert "hello" not in result.summary and "type" in result.summary


@pytest.mark.parametrize("task, expected, count", [
    ("把窗口拖到左侧", "done", 3),
    ("在画板里画一朵玫瑰", "stopped", 2),
])
def test_only_drawing_drags_enable_paint_protection(task, expected, count):
    brain, _, backend, _ = make(
        ["drag 10 10 100 100\n", "press ctrl+z\n" * 3, 'done "ok"\n'],
        early_done_threshold=None, verify_done=False, app_response_timeout_s=0.001)
    brain.cfg.dry_run = False
    result = asyncio.run(brain.run(task))
    assert result.status == expected
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == count


def test_single_guard_event_for_repeated_commands_in_one_batch(tmp_path):
    from freefall.telemetry import PlanLog, read_run
    brain, _, _, _ = make(["stroke 10 10 50 50 90 20\n", "press ctrl+z\n" * 8],
                          early_done_threshold=None, verify_done=False, app_response_timeout_s=0.001)
    brain.cfg.dry_run = False
    brain.plan_log = PlanLog(tmp_path, "batch", brain.clock)
    try:
        assert asyncio.run(brain.run("draw")).status == "stopped"
    finally:
        brain.plan_log.close()
    events = read_run(tmp_path / "batch.jsonl")
    assert [r["reason"] for r in events if r["type"] == "guard_stop"] == ["repeated_paint_history"]
    assert sum(r.get("drawn", 0) for r in events) == 1


def test_video_timeline_drag_never_arms_paint_guard_even_for_a_drawing_clip():
    brain, _, backend, _ = make(
        ["drag 10 10 100 100\n", *["press ctrl+z\n"] * 3, 'done "ok"\n'],
        max_turns=5, video_edit=True, early_done_threshold=None, verify_done=False,
        app_response_timeout_s=0.001)
    brain.cfg.dry_run = False
    execute = brain.executor.execute

    async def with_editor_frame(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb in ("drag", "press"):
            # The editor must produce a fresh observation after every action.
            brain.ring.push(Frame(frame.jpeg, frame.width, frame.height, brain.clock.now(),
                                  seq=frame.seq + 1, display=DISPLAY))
        return result

    brain.executor.execute = with_editor_frame
    result = asyncio.run(brain.run("把画一朵玫瑰的视频片段拖到开头"))
    assert result.status == "done"
    assert sum(e.kind == "key_down" and e.key == "z" for e in backend.posted) == 3
