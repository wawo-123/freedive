"""Offline harness benchmark: measure Freedive's own overhead separately from model latency.

This intentionally uses scripted/local components only (no API keys, no network,
no real input). Numbers from this module answer "how much does the harness add?"
and must not be mixed with provider inference time or end-to-end task accuracy.
"""
from __future__ import annotations

import asyncio
import json
import platform
import statistics
import sys
import time
from io import BytesIO
from typing import Any

from PIL import Image

from . import instant
from .act.executor import Executor
from .act.quartz import DryRunBackend
from .brain import Brain, BrainConfig
from .brain.guard import compact_confirmed, compare_thumbnails, frame_thumbnail
from .brain.prompt import build_context, system_prompt
from .capture.ring import FrameRing
from .clock import SessionClock
from .commands import LineParser, MUTATING, parse_line
from .decide.fake import FakeDecider
from .providers.fake import FakeProvider
from .safety.gate import SafetyGate
from .safety.killswitch import KillSwitch
from .types import Frame

SCOPE = (
    "Harness-only offline benchmark: scripted zero-latency model, dry-run input, "
    "no network/GPU/STT/capture I/O. Excludes provider inference and task accuracy."
)

_INSTANT_PHRASES = (
    "scroll down",
    "next tab",
    "zoom in",
    "press return",
    "click",
    "type hello world",
    "open Safari",
)

_PARSER_SCRIPT = (
    "move 10 20\n"
    "click 30 40\n"
    "double 50 60\n"
    'type "hello"\n'
    "press return\n"
    "scroll 200 200 0 120\n"
    "wait 50\n"
    "move 70 80\n"
    "click 90 100 right\n"
    "press control+t\n"
    'type "world"\n'
    'say "ok"\n'
)


def _jpeg(width: int, height: int, color: str) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "JPEG", quality=72)
    return buf.getvalue()


def _median_ms(samples: list[float]) -> float:
    return round(statistics.median(samples) * 1000.0, 3)


def _timed(fn, repeats: int) -> tuple[Any, list[float]]:
    samples: list[float] = []
    result = None
    for _ in range(max(1, repeats)):
        t0 = time.perf_counter()
        result = fn()
        samples.append(time.perf_counter() - t0)
    return result, samples


def _bench_prompt(iterations: int) -> dict[str, Any]:
    frame = Frame(b"x", 1280, 720, 1.25)
    elements = [
        f'#{i} button "Control {i}" @{40 + (i % 10) * 80},{30 + (i // 10) * 30}'
        for i in range(1, 81)
    ]
    confirmed = [f"click {100 + i} {120 + i} (ok)" for i in range(20)]
    feedback = ["Screen looks unchanged after the last action"] * 4 + ["recovered"]
    notes = [f"memo {i}: keep the field focused" for i in range(8)]
    transcript = ["打开记事本", "输入今天的会议纪要"]
    kwargs = dict(
        task="打开记事本并输入今天的会议纪要",
        frame=frame,
        turn=4,
        max_turns=0,
        held="none",
        confirmed=compact_confirmed(confirmed),
        feedback=feedback,
        notes=notes,
        transcript=transcript,
        elements=elements,
        window_title="无标题 - 记事本",
        last_action="click 320 240 (ok)",
        last_action_age_ms=180,
    )
    system = system_prompt("pixels", pointer=True, elements=True)
    context, samples = _timed(lambda: build_context(**kwargs), iterations)
    combined_chars = len(system) + len(context)
    return {
        "system_prompt_chars": len(system),
        "typical_context_chars": len(context),
        "combined_chars": combined_chars,
        "rough_tokens_chars_div_4": round(combined_chars / 4),
        "context_build_ms": _median_ms(samples),
        "confirmed_entries_before_compaction": len(confirmed),
        "confirmed_entries_in_context": len(kwargs["confirmed"]),
        "feedback_repeated_collapsed": "(x4)" in context,
        "pipeline_note": "Streamed command lines run before the model finishes writing (see streaming_overlap).",
    }


def _bench_instant(iterations: int) -> dict[str, Any]:
    def run() -> int:
        hits = 0
        for phrase in _INSTANT_PHRASES:
            if instant.match(phrase) is not None:
                hits += 1
        return hits

    hits, samples = _timed(run, iterations)
    per_call_us = round(statistics.median(samples) * 1_000_000 / max(1, len(_INSTANT_PHRASES)), 2)
    return {
        "phrases": len(_INSTANT_PHRASES),
        "matched": hits,
        "us_per_phrase": per_call_us,
        "us_per_phrase_batch": round(statistics.median(samples) * 1_000_000, 2),
    }


def _bench_parser(iterations: int) -> dict[str, Any]:
    def run() -> int:
        parser = LineParser(width=1280, height=720)
        out = 0
        for i in range(0, len(_PARSER_SCRIPT), 5):
            out += len(parser.feed(_PARSER_SCRIPT[i : i + 5]))
        out += len(parser.flush())
        return out

    count, samples = _timed(run, iterations)
    lines = len(_PARSER_SCRIPT.splitlines())
    return {
        "commands_parsed": count,
        "chunk_size_chars": 5,
        "ms_per_full_script": _median_ms(samples),
        "ms_per_command": round(statistics.median(samples) * 1000.0 / max(1, lines), 4),
    }


def _bench_visual(iterations: int) -> dict[str, Any]:
    prev = _jpeg(1280, 720, "black")
    curr = _jpeg(1280, 720, "white")
    thumb_prev, prev_samples = _timed(lambda: frame_thumbnail(prev), iterations)
    thumb_curr, curr_samples = _timed(lambda: frame_thumbnail(curr), iterations)

    def diff() -> tuple[bool, float]:
        return compare_thumbnails(thumb_prev, thumb_curr)

    result, diff_samples = _timed(diff, iterations)
    return {
        "thumbnail_decode_ms": round(
            (_median_ms(prev_samples) + _median_ms(curr_samples)) / 2.0, 3
        ),
        "thumbnail_compare_us": round(statistics.median(diff_samples) * 1_000_000, 2),
        "changed": bool(result[0]),
        "changed_ratio": round(result[1], 4),
    }


async def _run_brain_once(jpeg: bytes, script: str, *, dry_run: bool = True) -> tuple[Any, Brain]:
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(jpeg, 960, 540, clock.now()))
    ks = KillSwitch()
    provider = FakeProvider(script=script, chunk=5, delay_s=0.0)
    decider = FakeDecider({"risk": 0, "step_done": 1.0})
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(max_turns=3, dry_run=dry_run, early_done_threshold=None),
        printer=lambda msg: None,
    )
    result = await brain.run("harness benchmark")
    return result, brain


def _bench_brain(iterations: int) -> dict[str, Any]:
    jpeg = _jpeg(960, 540, "black")
    script = 'click 100 100\nscroll 200 200 0 120\npress return\ndone "ok"\n'

    async def go() -> tuple[list[float], Any, int]:
        times: list[float] = []
        last_result = None
        commands = 0
        for _ in range(max(1, iterations)):
            t0 = time.perf_counter()
            last_result, _brain = await _run_brain_once(jpeg, script, dry_run=True)
            times.append(time.perf_counter() - t0)
            commands = last_result.commands
        return times, last_result, commands

    samples, result, commands = asyncio.run(go())
    return {
        "turns": result.turns,
        "commands_dispatched": commands,
        "status": result.status,
        "ms_per_run": _median_ms(samples),
        "note": "3 actions + done; includes context build, parsing, safety gate, dry-run executor and done check with zero model latency.",
    }


def _bench_streaming_overlap() -> dict[str, Any]:
    """Prove the first command runs while the model is still streaming."""
    jpeg = _jpeg(960, 540, "black")
    block_s = 0.1

    class _BlockedProvider:
        name = "scripted:blocked"
        supports_images = True
        supports_audio_in = False
        timing = None

        def __init__(self) -> None:
            self.done_at = 0.0
            self.calls: list[dict] = []

        async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
            self.calls.append({"messages": messages, "images": len(images)})
            yield "click 100 100\n"
            await asyncio.sleep(block_s)
            yield 'done "ok"\n'

    async def go() -> tuple[Any, float, float, float]:
        clock = SessionClock()
        ring = FrameRing()
        ring.push(Frame(jpeg, 960, 540, clock.now()))
        ks = KillSwitch()
        provider = _BlockedProvider()
        decider = FakeDecider({"risk": 0, "step_done": 1.0})
        brain = Brain(
            provider=provider,
            decider=decider,
            ring=ring,
            executor=Executor(DryRunBackend(), clock, ks),
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=2, dry_run=True, early_done_threshold=None),
            printer=lambda msg: None,
        )
        t0 = time.perf_counter()
        result = await brain.run("streaming probe")
        provider.done_at = float(result.timings[-1].line_done_t or 0.0)
        first = result.timings[0]
        parsed_gap_ms = max(0.0, (float(provider.done_at) - float(first.line_done_t or 0.0)) * 1000.0)
        posted_gap_ms = max(0.0, (float(provider.done_at) - float(first.dispatched_t or 0.0)) * 1000.0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return result, parsed_gap_ms, posted_gap_ms, elapsed_ms

    result, parsed_gap_ms, posted_gap_ms, elapsed_ms = asyncio.run(go())
    return {
        "status": result.status,
        "first_command_parsed_before_done_line_ms": round(parsed_gap_ms, 1),
        "first_command_posted_before_done_line_ms": round(posted_gap_ms, 1),
        "stream_block_s": block_s,
        "wall_ms": round(elapsed_ms, 1),
        "note": "Positive values mean the first command was parsed/posted before the blocked model finished writing done; dry-run click posting includes the simulated mouse hold.",
    }


def run_benchmark(*, iterations: int = 50, brain_iterations: int = 10) -> dict[str, Any]:
    """Run the offline harness suite and return a JSON-serializable report."""
    report: dict[str, Any] = {
        "benchmark": "freedive-harness-offline",
        "scope": SCOPE,
        "approximate_tokens": "chars / 4 heuristic; provider tokenizers differ",
        "platform": {
            "system": platform.system(),
            "python": platform.python_version(),
            "coordinate_space": "pixels",
        },
        "metrics": {
            "prompt_and_context": _bench_prompt(iterations),
            "instant_route": _bench_instant(iterations),
            "streaming_line_parser": _bench_parser(iterations),
            "visual_diff": _bench_visual(iterations),
            "streaming_overlap": _bench_streaming_overlap(),
            "brain_loop": _bench_brain(brain_iterations),
        },
        "limitations": [
            "Excludes cloud model TTFT, token generation, network and speech recognition latency.",
            "Dry-run benchmark does not measure Windows input injection or real application response time.",
            "GPU-only optimizations (NVFP4, megakernels, speculative decoding, QUIC) are outside this cloud-VLM harness.",
            "Prompt size is an estimate (chars / 4), not a vendor tokenizer count.",
        ],
    }
    return report


def format_markdown(report: dict[str, Any]) -> str:
    m = report["metrics"]
    p = m["prompt_and_context"]
    i = m["instant_route"]
    l = m["streaming_line_parser"]
    v = m["visual_diff"]
    s = m["streaming_overlap"]
    b = m["brain_loop"]
    lines = [
        "# Freedive Harness Benchmark (offline)",
        "",
        f"Scope: {report['scope']}",
        "",
        "| Area | Metric | Value |",
        "|---|---|---:|",
        f"| Prompt | System prompt chars | {p['system_prompt_chars']} |",
        f"| Prompt | Typical context chars (80 UIA elements) | {p['typical_context_chars']} |",
        f"| Prompt | Combined rough tokens (chars/4) | {p['rough_tokens_chars_div_4']} |",
        f"| Prompt | Context build median | {p['context_build_ms']} ms |",
        f"| Instant route | Matched phrases | {i['matched']}/{i['phrases']} |",
        f"| Instant route | Per phrase | {i['us_per_phrase']} us |",
        f"| Parser | Commands @ 5-char chunks | {l['commands_parsed']} |",
        f"| Parser | Per command | {l['ms_per_command']} ms |",
        f"| Visual diff | 64x36 thumbnail decode | {v['thumbnail_decode_ms']} ms |",
        f"| Visual diff | Thumbnail compare | {v['thumbnail_compare_us']} us |",
        f"| Streaming | First command parsed before stream end | {s['first_command_parsed_before_done_line_ms']} ms |",
        f"| Streaming | First command posted before stream end | {s['first_command_posted_before_done_line_ms']} ms |",
        f"| Brain loop | 3-action + done dry-run run (zero model latency) | {b['ms_per_run']} ms |",
        "",
        "## Measured assumptions",
        "",
        f"- Streaming probe blocks the model for {int(s['stream_block_s'] * 1000)} ms after the first line.",
        f"- Brain loop status: `{b['status']}`, turns: {b['turns']}, commands: {b['commands_dispatched']}.",
        f"- Context compaction: confirmed {p['confirmed_entries_in_context']} of {p['confirmed_entries_before_compaction']} entries; adjacent feedback collapsed: {p['feedback_repeated_collapsed']}.",
        "",
        "## Limitations",
        "",
        *[f"- {item}" for item in report["limitations"]],
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    iterations = 50
    for i, arg in enumerate(args):
        if arg == "--iterations" and i + 1 < len(args):
            iterations = max(1, int(args[i + 1]))
    report = run_benchmark(iterations=iterations)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
