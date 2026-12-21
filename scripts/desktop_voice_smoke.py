"""Offline Windows voice routing through a real local Brain. Never open or submit to an app."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import Mock

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["OMP_NUM_THREADS"] = "4"

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from freedive.config import Config
from freedive.server import Hub
from freedive.winapp.client import FreefallWindowsClient
from freedive.winapp.secrets import AppSettings
from voice_e2e_test import read_pcm, synthesize_wav

CASES = [
    ("让 ChatGPT 写一份周报", "ChatGPT", "周报"),
    ("交给 Antigravity 检查代码", "Antigravity", "检查代码"),
    ("让 DeepSeek Harness 写一份测试计划", "DeepSeek Harness", "测试计划"),
]


async def verify(client: FreefallWindowsClient, directory: Path) -> None:
    hub = Hub(Config(provider="fake:demo", stt="whisper:small"))
    async with serve(hub.websocket, "127.0.0.1", 0, origins=[None]) as server:
        port = server.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/v1/session", proxy=None) as ws:
            client._ws = ws
            client._t0 = time.monotonic()
            await client._emit("session.create", mode="dry-run", modes=["dry-run"],
                               capabilities=["desktop.handoff"])
            for _ in range(2):
                await client._handle_event(json.loads(await asyncio.wait_for(ws.recv(), 10)))
            assert client._server_handoff, "Brain did not advertise desktop handoff"
            for i, (phrase, target, content) in enumerate(CASES):
                path = directory / f"{i}.wav"
                await asyncio.to_thread(synthesize_wav, phrase, path)
                pcm, rate = read_pcm(path)
                assert rate == 24000
                client._delivery = None
                await client._send_recorded_audio(pcm, 0, 0)
                async with asyncio.timeout(60):
                    while client._delivery is None:
                        event = json.loads(await ws.recv())
                        assert event["type"] == "computer.label.updated", event
                        await client._handle_event(event)
                    await client._delivery
                tag, detail = client.cb.on_log.call_args.args
                print(phrase, "->", detail, flush=True)
                assert tag == "preview" and target in detail and content in detail
            client.cb.on_error.assert_not_called()
            client.cb.on_confirm_request.assert_not_called()


if __name__ == "__main__":
    client = FreefallWindowsClient(AppSettings(mode="dry-run", allow_drive=False), Mock())
    try:
        with tempfile.TemporaryDirectory(prefix="freefall-voice-") as folder:
            for managed in (True, False):
                client.settings.auto_start_brain = managed
                print("Local client Whisper" if managed else "Brain audio transcriber")
                client._loop.run_until_complete(verify(client, Path(folder)))
    finally:
        client._loop.close()
