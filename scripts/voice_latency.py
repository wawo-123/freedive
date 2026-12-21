"""Replay WAVs at real speed. Use a synthetic screen and stop at first dry-run command."""
import asyncio
import json
import os
import statistics
import tempfile
import sys
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from freedive.config import Config
from freedive.server.session import HEADER, Session
from freedive.winapp import client as win
from freedive.winapp.voice_input import FRAME_BYTES, RATE, BLOCK
from voice_e2e_test import read_pcm, synthesize_wav, CASES, VOICE_DIR


async def replay(client, path, expected, *, dictation=False, noise=0):
    pcm, rate = read_pcm(path)
    assert rate == RATE
    pcm = bytes(12 * FRAME_BYTES) + pcm + bytes(18 * FRAME_BYTES)
    if noise:
        import numpy as np
        samples = np.frombuffer(pcm, dtype='<i2')
        rng = np.random.default_rng(111)
        pcm = np.clip(samples + rng.normal(0, noise, len(samples)), -32768, 32767).astype('<i2').tobytes()
    queue = asyncio.Queue()
    sent = []
    async def enqueue(payload):
        if json.loads(payload)['type'] == 'computer.commands':
            sent.append(time.perf_counter())
        await queue.put(payload)
    session = Session(Config(provider='fake:demo', decider='local'), ws=SimpleNamespace(send=enqueue))
    client._ws = SimpleNamespace(send=session.receive)
    buf = BytesIO()
    Image.new('RGB', (160, 100), 'white').save(buf, 'JPEG')
    try:
        await session.create(dict(modes=['dry-run'], mode='dry-run', capabilities=['desktop.handoff', 'focused.edit']))
        for _ in range(2):
            await client._handle_event(json.loads(await queue.get()))
        session.media(HEADER.pack(1, 0, 1) + buf.getvalue())
        with patch.object(win, 'open_stream', return_value=Mock()) as stream:
            assert client.set_hands_free(True)
            cb = stream.call_args.args[-1]
            start = time.perf_counter()
            last_voice = None
            boundary = None
            for i in range(0, len(pcm), FRAME_BYTES):
                await asyncio.sleep(max(0, start + i / (2 * RATE) - time.perf_counter()))
                cb(pcm[i:i+FRAME_BYTES], BLOCK, None, False)
                if client._gate.chunks and not client._gate.quiet:
                    last_voice = time.perf_counter()
                    boundary = None
                if last_voice and not client._gate.chunks:
                    if boundary is None:
                        boundary = time.perf_counter()
                    if not dictation or client._pending_edit:
                        break
            assert last_voice and boundary, "No speech boundary"
            async with asyncio.timeout(8):
                while True:
                    event = json.loads(await queue.get())
                    if event['type'] == 'computer.commands':
                        now = time.perf_counter()
                        cmd = event['data']['cmds'][0]
                        assert cmd['mode'] == 'dry-run'
                        if dictation:
                            assert cmd.get('edit_id') and client._pending_edit, cmd
                            assert client._pending_edit[1].text.rstrip("。.!！") == expected, cmd
                            now = sent[0]
                        else:
                            assert cmd['line'].startswith(expected), cmd['line']
                        return dict(file=path.name, line=cmd['line'], endpoint_ms=round((boundary-last_voice)*1000),
                                    first_ms=round((now-last_voice)*1000), dispatch_ms=round((now-boundary)*1000))
                    if event['type'] == 'error':
                        raise RuntimeError(event['data'])
    finally:
        client._pending_edit = None
        client.set_hands_free(False)
        await session.close()


async def compare_dictation(c, folder):
    """Alternate modes using the same SAPI recording and seeded background."""
    path = folder / "page.wav"
    synthesize_wav("在这个页面输入，今天下午开会。", path)
    await c._warm_voice()
    print("device", c._whisper.device, flush=True)
    rows = []
    for noise in (0, 18, 0, 18):
        for enabled in (False, True):
            c.settings.fast_dictation = enabled
            row = await replay(c, path, "今天下午开会", dictation=True, noise=noise)
            row.update(fast=enabled, noise=noise)
            print(row, flush=True)
            rows.append(row)
    for enabled in (False, True):
        values = [r["first_ms"] for r in rows if r["fast"] == enabled]
        print("fast", enabled, "median", statistics.median(values), "ms")
    prefix, body = folder / "prefix.wav", folder / "body.wav"
    synthesize_wav("在这个页面输入。", prefix)
    synthesize_wav("今天下午开会。", body)
    import wave
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, RATE, 0, "NONE", ""))
        wav.writeframes(read_pcm(prefix)[0] + bytes(2 * RATE) + read_pcm(body)[0])
    row = await replay(c, path, "今天下午开会", dictation=True)
    print("separated prefix + body", row, flush=True)


async def bench(c, rounds):
    await c._warm_voice()
    print('device:', c._whisper.device, file=sys.stderr)
    rows = []
    for name, phrase in CASES:
        if not (VOICE_DIR / name).exists():
            synthesize_wav(phrase, VOICE_DIR / name)
    for _ in range(rounds):
        for (file, _), command in zip(CASES, ['open "画图"', 'open "记事本"', 'open "https://', 'open "https://', 'scroll ']):
            row = await replay(c, VOICE_DIR / file, command)
            rows.append(row)
            print(row, file=sys.stderr, flush=True)
    print(json.dumps(dict(rows=rows, median_ms=statistics.median(r['first_ms'] for r in rows)),
                     indent=2, ensure_ascii=False))


if __name__ == '__main__':
    os.environ['HF_HUB_OFFLINE'] = '1'
    client = win.FreefallWindowsClient(win.AppSettings(mode='dry-run'), Mock())
    try:
        with patch.object(win, 'get_cursor_pos', return_value=(0, 0)), \
                patch('freedive.server.session.get_provider', side_effect=AssertionError('unexpected planner')):
            if "--dictation" in sys.argv:
                with tempfile.TemporaryDirectory() as folder, patch.object(win.focused_edit, "foreground", return_value=0):
                    client._loop.run_until_complete(compare_dictation(client, Path(folder)))
            else:
                client._loop.run_until_complete(bench(client, int(sys.argv[1]) if len(sys.argv) > 1 else 1))
    finally:
        client._loop.close()
