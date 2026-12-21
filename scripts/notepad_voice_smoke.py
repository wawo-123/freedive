"""Compare generic and Notepad Mandarin speech on synthesized audio, offline.

Run with the local Whisper small model cached. No microphone, server or UI actions.
"""
import asyncio
import os
import re
import tempfile
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"

from voice_e2e_test import read_pcm, synthesize_wav
from freedive.audio.notepad import interpret
from freedive.audio.stt import FasterWhisperTranscription

CASES = (
    "当前这个记事本删出去就可以，然后撤回上面的记事。",
    "我说的不是计时，我说的是记事。",
    "把当前这条记事保存一下。",
    "打开记事本，记录一下。明天要泡一下澡。",
    "再加一句明天的话早一点下班。",
    "帮我计时五分钟。",
    "在记事本里输入，计时器响了。",
    "打开计时器。",
    "把上面的记事撤回。",
    "当前这个记事。",
    "我说的是记事本。",
    "记事。",
    "开始计时。",
    "不要删除当前记事。",
)


ADDITIONAL_CASES = (
    "请帮我保存这条记事。",
    "复制选中的记事。",
    "上面的记事不要删。",
    "这条记事的内容是什么？",
    "麻烦打开记事本。",
    "帮我打开计时器。",
    "倒计时十分钟。",
    "停止计时。",
    "输入一下，开会的时候需要计时。",
    "在记事本里写下，晚上八点提醒我。",
    "把刚才的记事复制一下。",
    "不要关闭这个记事本。",
)


def normalized(text):
    return re.sub(r"[，,、。！？!?\s]", "", text)


async def compare(folder, cases):
    default = FasterWhisperTranscription()
    contextual = FasterWhisperTranscription(notepad=True)
    scores = [0, 0, 0]
    for i, expected in enumerate(cases):
        path = folder / f"{i}.wav"
        synthesize_wav(expected, path)
        pcm = read_pcm(path)
        baseline = await default.transcribe(*pcm)
        raw = await contextual.transcribe(*pcm)
        final, reply = interpret(raw)
        results = baseline, raw, final
        for j, value in enumerate(results):
            scores[j] += normalized(value) == normalized(expected)
        print(expected, *results, reply, sep=" | ", flush=True)
    print(f"忽略标点后整句匹配（共 {len(cases)} 句） 通用 / 记事本 / 记事本加纠正  {scores}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        for cases in (CASES, ADDITIONAL_CASES):
            asyncio.run(compare(Path(temp), cases))
