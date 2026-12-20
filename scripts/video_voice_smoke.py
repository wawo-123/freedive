"""Offline Mandarin voice replay for editing. No desktop input or real screen."""
import asyncio
import json
import os
from pathlib import Path

from freefall.audio.stt import FasterWhisperTranscription
from freefall.video import operations, routine_request
from voice_e2e_test import read_pcm, synthesize_wav

CASES = ["回到开头", "再往后三帧", "在这里切一刀", "先回到开头，再往后三帧，然后分割",
         "打个标记", "把第三秒到第五秒的片段加上字幕，然后预览，不要导出", "不要分割",
         "回到开头，再往后三帧", "在剪映里保存流程片头定位", "在剪映里执行流程片头定位",
         "在剪映里查看流程", "在剪映里重复刚才的流程", "在剪映里执行流程片头定位然后删除"]


async def main():
    os.environ["HF_HUB_OFFLINE"] = "1"
    folder = Path("runs/video-voice")
    folder.mkdir(parents=True, exist_ok=True)
    engine = FasterWhisperTranscription()
    failed = []
    for i, phrase in enumerate(CASES):
        path = folder / f"{i}.wav"
        if not path.exists():
            synthesize_wav(phrase, path)
        heard = await engine.transcribe(*read_pcm(path))
        ops = operations(heard)
        ok = bool(heard) and ops == operations(phrase) and routine_request(heard) == routine_request(phrase)
        if i == 5:
            ok = ok and "字幕" in heard and "预览" in heard and "不要导出" in heard
        if i == 6:
            ok = ok and "不要" in heard
        if not ok:
            failed.append(phrase)
        print(json.dumps(dict(source=phrase, heard=heard, operations=ops, routine=routine_request(heard), ok=ok, device=engine.device),
                         ensure_ascii=False), flush=True)
    if failed:
        raise SystemExit(f"Review these utterances: {failed}")


if __name__ == "__main__":
    asyncio.run(main())
