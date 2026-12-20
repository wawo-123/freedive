"""Exercise the configured Brain on generated frames only. Never post OS input."""
import asyncio
import json
import os
import sys
import time
import uuid
from pathlib import Path
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
import websockets
from freefall.server.session import HEADER
from freefall.commands import parse_line

def frame(seq, selected, marked):
    im=Image.new("RGB",(960,540),"#22262c")
    d=ImageDraw.Draw(im)
    font=ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 22)
    def label(x,y,t): d.text((x,y),t,font=font,fill="white")
    label(20,14,"Video editor    /    Test project     30 fps")
    d.rectangle((230,59,710,286),fill="#151515")
    label(375,171,"Freefall-test.mp4")
    label(300,300,"00:00:06:00    /    00:00:12:00")
    label(24,348,"Timeline")
    label(220,348,"Selected clips: "+str(int(selected)))
    label(590,348,"Markers: "+str(int(marked)))
    label(25,441,"V1")
    d.rectangle((140,410,880,499),fill="#237fbf",outline="white" if selected else "#237fbf",width=5)
    label(170,437,"Freefall-test.mp4")
    d.line((510,392,510,517),fill="white",width=2)
    if marked:
        d.polygon([(497,374),(523,374),(523,391),(510,405),(497,391)],fill="yellow")
    b=BytesIO()
    im.save(b,format="JPEG",quality=92)
    return HEADER.pack(1,0,seq)+b.getvalue()

TASK = "先点击主轨道唯一的蓝色片段选中它，再在当前播放头打一个标记，不要导出。核对选中数量和标记数量后结束。"


async def voice_input(ws):
    """Use the real Windows transcription and routing path, with a synthetic window and no backend."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    from unittest.mock import Mock, patch
    from voice_e2e_test import read_pcm, synthesize_wav
    from freefall.video import Editor
    from freefall.winapp import client as win
    path = Path("runs/video-voice/visual-task.wav")
    synthesize_wav(TASK, path)
    pcm, rate = read_pcm(path)
    assert rate == win.RATE
    c = win.FreefallWindowsClient(win.AppSettings(mode="dry-run", allow_drive=False, stt="whisper:small"), Mock())
    c._connected = c._server_video = c._server_edit = True
    target = win.video_editor.Binding(1, 1, Editor(uuid.uuid4().hex, "jianying", {"mark": "m"}))
    sent = []

    async def capture(kind, **data):
        assert kind == "input.text.append" and data["video"]["scope"] == target.editor.scope
        sent.append(data)

    c._emit = capture
    try:
        with patch.object(win.focused_edit, "foreground", return_value=1), patch.object(
                win.video_editor, "identify", return_value=target):
            await c._send_recorded_audio(pcm, 0, 0)
        assert len(sent) == 1, c.cb.on_log.call_args
        heard = sent[0]["text"]
        print("Whisper", c._local_engine().device, heard, flush=True)
        assert all(word in heard for word in ("蓝色", "选中", "标记", "不要导出"))
        await ws.send(json.dumps(dict(type="input.text.append", data=sent[0])))
    finally:
        c._loop.close()


async def main():
    async with websockets.connect("ws://127.0.0.1:8765/v1/session") as ws:
        async def send(kind,**data):
            await ws.send(json.dumps(dict(type=kind,data=data)))
        await send("session.create",modes=["dry-run"],mode="dry-run",capabilities=["desktop.handoff","focused.edit","video.edit"])
        info=json.loads(await ws.recv())["data"]
        print(info["brain"],info["provider"],info["decider"],flush=True)
        assert "video.edit" in info["brain"]
        seq=1
        selected=marked=done=False
        await ws.send(frame(seq,False,False))
        if "--voice" in sys.argv:
            await voice_input(ws)
        else:
            await send("input.text.append",text=TASK,
                       video=dict(app="jianying",scope=uuid.uuid4().hex,keys={"mark":"m"}))
        start=time.monotonic()
        async with asyncio.timeout(100):
            while True:
                e=json.loads(await ws.recv())
                d=e["data"]
                if e["type"]=="computer.commands":
                    item=d["cmds"][0]
                    assert item["mode"]=="dry-run"
                    cmd=parse_line(item["line"],width=960,height=540)
                    print(round(time.monotonic()-start,2), item["line"],flush=True)
                    if cmd.verb=="click" and 140<=cmd.args["x"]<=880 and 410<=cmd.args["y"]<=499:
                        selected=True
                    if cmd.verb=="press" and list(cmd.args["keys"])==["m"] and selected:
                        marked=True
                    if cmd.verb=="done":
                        done=True
                    await send("computer.command.results",results=[dict(cmd_id=item["cmd_id"],ok=True,at=time.monotonic()-start)])
                    seq+=1
                    await ws.send(frame(seq,selected,marked))
                if e["type"]=="error":
                    print(d["message"][:160])
                    break
                if e["type"]=="task.updated" and d["state"]!="active":
                    break
                if seq>10:
                    break
        print("SIMULATION",selected,marked,done)
        assert selected and marked and done
if __name__=="__main__":
    asyncio.run(main())