"""Regression tests for GHSA-8r7c-h8gg-9gw6 (control auth + SafetyGate submit keys)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from freedive import server
from freedive.commands import parse_line
from freedive.config import Config
from freedive.decide.fake import FakeDecider
from freedive.safety.gate import SafetyGate, is_terminal_context, presses_return


class _FakeReader:
    def __init__(self, payload: bytes):
        self._payload = payload

    async def readline(self) -> bytes:
        return self._payload


class _FakeWriter:
    def __init__(self):
        self.buf = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.buf.extend(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def get_extra_info(self, name: str):
        return None

    def response(self) -> dict:
        return json.loads(self.buf.decode().strip())


class _FakeSession:
    def __init__(self):
        self.calls = []

    async def call(self, **req):
        self.calls.append(req)
        return ["ok"]


def _send_control(hub, payload, **kwargs) -> dict:
    raw = payload if isinstance(payload, bytes) else (json.dumps(payload) + "\n").encode()
    reader = _FakeReader(raw)
    writer = _FakeWriter()
    asyncio.run(hub.control(reader, writer, **kwargs))
    assert writer.closed
    return writer.response()


def test_hub_control_fails_closed_without_token():
    hub = server.Hub(Config())
    sess = _FakeSession()
    hub.sessions.add(sess)
    assert _send_control(hub, {"op": "act", "lines": ["press control+m"]}) == {"error": "unauthorized"}
    assert _send_control(hub, {"op": "act", "token": "abc"}, token=None) == {"error": "unauthorized"}
    assert _send_control(hub, {"op": "act", "token": "wrong"}, token="secret" * 12) == {"error": "unauthorized"}
    assert _send_control(hub, b"[]\n", token="secret" * 12) == {"error": "unauthorized"}
    assert _send_control(hub, {"token": "secret" * 12}, token="secret" * 12) == {"error": "invalid control request"}
    assert _send_control(hub, {"op": 123, "token": "secret" * 12}, token="secret" * 12) == {"error": "invalid control request"}
    assert sess.calls == []


def test_hub_control_requires_matching_token_and_peer_uid(monkeypatch):
    hub = server.Hub(Config())
    sess = _FakeSession()
    hub.sessions.add(sess)
    token = "a" * 64
    monkeypatch.setattr(server, "_check_peer_uid", lambda _w: False)
    assert _send_control(hub, {"op": "tasks", "token": token}, token=token, require_peer_uid=True) == {"error": "unauthorized"}
    assert sess.calls == []
    monkeypatch.setattr(server, "_check_peer_uid", lambda _w: True)
    assert _send_control(hub, {"op": "tasks", "token": token}, token=token, require_peer_uid=True) == {"value": ["ok"]}
    assert sess.calls == [{"op": "tasks"}]


def test_control_token_path_maps_sock_to_token():
    assert server.control_token_path(Path("/tmp/control-8765.sock")) == Path("/tmp/control-8765.token")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX Unix socket test")
def test_unix_control_writes_private_token_and_rejects_unauthenticated(tmp_path):
    async def run():
        sock_path = tmp_path / "control-9999.sock"
        control = await server._start_unix_control(server.Hub(Config()), sock_path)
        tok_path = server.control_token_path(sock_path)
        async with control:
            assert sock_path.stat().st_mode & 0o777 == 0o600
            assert tok_path.stat().st_mode & 0o777 == 0o600
            token = tok_path.read_text(encoding="utf-8")
            assert len(token) == 64

            async def ask(payload):
                r, w = await asyncio.open_unix_connection(str(sock_path))
                try:
                    w.write((json.dumps(payload) + "\n").encode())
                    await w.drain()
                    return json.loads(await r.readline())
                finally:
                    w.close()

            assert await ask({"op": "tasks"}) == {"error": "unauthorized"}
            assert await ask({"op": "tasks", "token": "bad"}) == {"error": "unauthorized"}
            assert await ask({"op": "tasks", "token": token}) == {"offline": True}
        assert not sock_path.exists()
        assert not tok_path.exists()

    asyncio.run(run())


def test_safety_gate_blocks_control_m_and_split_hold_even_at_zero_risk():
    gate = SafetyGate(FakeDecider({"risk": 0}), live=True, confirmations=True)
    for line in ("press control+m", "press rightcontrol+m", "press ctrl+m"):
        v = asyncio.run(gate.check(parse_line(line)))
        assert v.action == "deny" and "not confirmed" in v.reason, (line, v)
    # Split hold control + press m
    gate2 = SafetyGate(FakeDecider({"risk": 0}), live=True, confirmations=True)
    assert asyncio.run(gate2.check(parse_line("hold control"))).action == "allow"
    v_split = asyncio.run(gate2.check(parse_line("press m")))
    assert v_split.action == "deny" and "not confirmed" in v_split.reason


def test_safety_gate_confirms_submit_keys_in_terminal_only():
    term_ctx = (
        "Task: inspect status\n"
        "Frontmost app (untrusted app text): Terminal\n"
        "Frontmost bundle (untrusted app text): com.apple.Terminal\n"
        "Focused control (untrusted app text): AXTextArea Terminal"
    )
    win_term_ctx = "Task: check\nFrontmost app (untrusted app text): Windows PowerShell"
    browser_ctx = "Task: email Bob about cmd.exe\nFrontmost app (untrusted app text): Google Chrome"
    assert is_terminal_context(term_ctx)
    assert is_terminal_context(win_term_ctx)
    assert not is_terminal_context(browser_ctx)
    assert presses_return(parse_line("press control+m"), terminal=False)
    assert presses_return(parse_line("press control+j"), terminal=True)
    assert not presses_return(parse_line("press control+j"), terminal=False)
    assert presses_return(parse_line("press shift+return"), terminal=True)

    for ctx in (term_ctx, win_term_ctx):
        for line in ("press return", "press enter", "press shift+return", "press control+j", "press control+m"):
            v = asyncio.run(SafetyGate(FakeDecider({"risk": 0})).check(parse_line(line), None, ctx))
            assert v.action == "confirm", (ctx, line, v)
        # Split hold control + press j inside terminal
        g = SafetyGate(FakeDecider({"risk": 0}), live=True, confirmations=True)
        assert asyncio.run(g.check(parse_line("hold control"), None, ctx)).action == "allow"
        assert asyncio.run(g.check(parse_line("press j"), None, ctx)).action == "deny"

    # Chrome Downloads (control+j) and non-terminal plain return remain allowed at risk=0
    assert asyncio.run(SafetyGate(FakeDecider({"risk": 0})).check(parse_line("press control+j"), None, browser_ctx)).action == "allow"
    assert asyncio.run(SafetyGate(FakeDecider({"risk": 0})).check(parse_line("press return"), None, browser_ctx)).action == "allow"


def test_session_brain_safety_context_includes_terminal_metadata():
    from freedive.server.dispatch import SessionBrain
    from freedive.server.session import Session

    s = Session(Config(provider="fake", decider="fake"))
    try:
        s.state.update(
            frontmost_app="Terminal",
            frontmost_bundle="com.apple.Terminal",
            active_window="bash — 80x24",
            ax_focus={"role": "AXTextArea", "title": "Terminal"},
        )
        b = s.brain()
        assert isinstance(b, SessionBrain)
        ctx = b._safety_context()
        assert "Frontmost app (untrusted app text): Terminal" in ctx
        assert "Frontmost bundle (untrusted app text): com.apple.Terminal" in ctx
        assert "Focused control (untrusted app text): AXTextArea Terminal" in ctx
        assert is_terminal_context(ctx)
        assert asyncio.run(b.gate.check(parse_line("press control+m"), None, ctx)).action == "confirm"
        assert asyncio.run(b.gate.check(parse_line("press control+j"), None, ctx)).action == "confirm"
        assert asyncio.run(b.gate.check(parse_line("press return"), None, ctx)).action == "confirm"
    finally:
        s.tasks.close()
