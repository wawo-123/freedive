"""No microphone, network or input injection in voice regression tests."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freedive.audio import stt


def test_early_padding_preserves_decay_and_checks_soft_half_frames():
    from freedive.winapp.voice_input import BLOCK, FRAME_BYTES, quiet_padding
    quiet = bytes(FRAME_BYTES)
    # An entire frame at RMS 28 would pass, but its second half has RMS 40.
    tail = bytes(BLOCK) + bytes([40, 0]) * (BLOCK // 2)
    assert quiet_padding([quiet], 1, keep=1)
    assert not quiet_padding([tail], 1, keep=1)
    assert not quiet_padding([quiet, tail, quiet], 3, keep=1)
    assert quiet_padding([tail, quiet, quiet], 3, keep=3)
    assert not quiet_padding([quiet] * 7 + [tail], 8, keep=1)


def test_normalize_only_command_prefixes():
    clean = stt._filter_whisper_text
    assert clean('打开计师本。') == '打开记事本。'
    assert clean('自由运比画一只猫') == '自由运笔画一只猫'
    assert clean('帮我打开浏览器，搜索，天气') == '帮我打开浏览器搜索天气'
    assert clean('记下打开计师本和订阅') == '记下打开计师本和订阅'
    assert clean('谢谢观看。') == ''


def test_low_confidence_segment_cannot_shorten_a_command():
    engine = stt.FasterWhisperTranscription()
    model = Mock()
    good = SimpleNamespace(text='打开记事本', no_speech_prob=0.01, avg_logprob=-0.2)
    bad = SimpleNamespace(text='不要', no_speech_prob=0.75, avg_logprob=-0.25)
    model.transcribe.return_value = ([bad, good], None)
    assert engine._run_model(model, bytes(8000)) == ''
    model.transcribe.return_value = ([good], None)
    assert engine._run_model(model, bytes(8000), partial=True) == '打开记事本'
    assert model.transcribe.call_args.kwargs['beam_size'] == 1


def test_external_recognizer_can_return_complete_text_and_empty_feedback():
    from freedive.config import Config
    from freedive.server.session import Session
    async def run():
        s = Session(Config())
        s.capabilities.add('voice.captions')
        s.start = AsyncMock()
        s.emit = AsyncMock()
        text = '记下一段很长的语音内容' * 10
        s._stt = SimpleNamespace(transcribe=AsyncMock(side_effect=['', text]))
        try:
            await s.listen(b'1234')
            s.start.assert_not_awaited()
            s.emit.assert_any_await('computer.label.updated', label='Unheard')
            await s.listen(b'1234')
            s.emit.assert_any_await('computer.label.updated', label='Heard: ' + text[:60], detail=text)
            s.start.assert_awaited_once_with(text)
        finally:
            await s.close()
    asyncio.run(run())


def test_local_transcript_respects_tripped_frame_guard():
    from freedive.config import Config
    from freedive.server.session import Session

    async def run():
        s = Session(Config())
        s.start = AsyncMock()
        s.frame_guard = SimpleNamespace(tripped=True)
        try:
            await s.receive('{"type":"input.text.append","data":{"text":"打开画图"}}')
            s.start.assert_not_awaited()
        finally:
            await s.close()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows audio client')
class TestVoiceClient:
    @pytest.fixture
    def audio(self, monkeypatch):
        from freedive.winapp import client as win
        c = win.FreefallWindowsClient(win.AppSettings(mode='dry-run'), Mock())
        c._connected = c._server_handoff = True
        # These fixtures use constant DC frames, not speech waveforms.
        c._submit_vad = Mock(return_value=Mock(done=lambda: True, result=lambda: False))
        c._emit = AsyncMock()
        c._send_media = AsyncMock()
        c._whisper = SimpleNamespace(model_name='small', device='cuda', last_ms=150,
            transcribe=AsyncMock(return_value='打开画图'), preview=AsyncMock(return_value='打开'))
        stream = Mock()
        monkeypatch.setattr(win, 'open_stream', stream)
        monkeypatch.setattr(win, 'get_cursor_pos', lambda: (12, 14))
        def push(rms, n, status=False):
            callback = stream.call_args.args[-1]
            for _ in range(n):
                callback(int(rms).to_bytes(2, 'little') * 960, 960, None, status)
        def tick():
            c._loop.run_until_complete(asyncio.sleep(0.005))
        def events():
            return [x.args[0] for x in c.cb.on_caption.call_args_list]
        yield c, push, tick, events
        c.set_hands_free(False)
        c.stop_ptt(send=False)
        tick()
        c._loop.close()

    @staticmethod
    def _prepare_edit(audio, text="在这个页面输入，今天下午开会。", enabled=True):
        c, push, tick, _ = audio
        c.settings.fast_dictation = enabled
        c._server_edit = True
        c._whisper.preview.return_value = "在这个页面输入，今天下午。"
        c._whisper.prepare_final = AsyncMock(return_value=(b"proof", text, 180))
        c._whisper.finish_prepared = AsyncMock(return_value=text)
        assert c.set_hands_free(True)
        push(20, 18)
        push(450, 20)
        tick()
        push(15, 3)
        tick()
        push(15, 4)
        tick()
        c._emit.assert_not_awaited()

    def test_start_on_first_clean_frame_but_wait_for_eight(self, audio):
        c, push, tick, _ = audio
        c._server_edit = True
        text = "在这个页面输入，今天下午开会。"
        c._whisper.preview.return_value = "在这个页面输入，今天。"
        c._whisper.prepare_final = AsyncMock(return_value=(b"proof", text, 180))
        c._whisper.finish_prepared = AsyncMock(return_value=text)
        assert c.set_hands_free(True)
        push(20, 18)
        push(450, 20)
        tick()
        push(15, 1)
        tick()
        assert c._ready_edit.quiet == 1
        c._whisper.prepare_final.assert_awaited_once()
        push(15, 6)
        tick()
        c._emit.assert_not_awaited()
        push(15, 1)
        tick()
        c._emit.assert_awaited_once()
        assert c._pending_edit[1].text == "今天下午开会。"

    def test_changed_dictation_cannot_use_short_endpoint(self, audio):
        c, push, tick, events = audio
        self._prepare_edit(audio)
        c._whisper.finish_prepared.return_value = "在这个页面输入，明天下午开会。"
        push(15, 1)
        tick()
        c._emit.assert_not_awaited()
        assert events()[-1].stage == "error"

    def test_queued_decode_cannot_attach_to_next_pause(self, audio):
        c, push, tick, _ = audio
        c._server_edit = True
        c._whisper.preview.return_value = "在这个页面输入，今天。"
        c._whisper.prepare_final = AsyncMock(return_value=(b"proof", "在这个页面输入，今天下午开会。", 180))
        c._whisper.finish_prepared = AsyncMock()
        assert c.set_hands_free(True)
        push(20, 18)
        push(450, 20)
        tick()
        push(15, 1)
        push(450, 3)
        push(15, 1)
        tick()
        c._whisper.prepare_final.assert_awaited_once()
        assert c._whisper.prepare_final.await_args.args[0].startswith(b"".join(c._gate.chunks))
        c._emit.assert_not_awaited()

    @pytest.mark.parametrize("scenario", ["same", "failed", "switched", "expired"])
    def test_read_only_binding_is_scoped_to_utterance(self, audio, monkeypatch, scenario):
        from freedive.winapp import focused_edit
        c, push, tick, events = audio
        c.settings.mode = "drive"
        c.settings.allow_drive = True
        field = focused_edit.Field(42, (7,), b"original")
        window = [42]
        monkeypatch.setattr(focused_edit, "foreground", lambda: window[0])
        monkeypatch.setattr(focused_edit, "is_notepad", lambda _: False)
        bind = Mock(side_effect=[TimeoutError() if scenario == "failed" else field, field])
        monkeypatch.setattr(focused_edit, "bind", bind)
        self._prepare_edit(audio)
        pending = c._ready_edit
        c._loop.run_until_complete(pending.field)
        assert bind.call_count == 1
        c._emit.assert_not_awaited()
        if scenario == "switched":
            window[0] = 83
        if scenario == "expired":
            pending.field_started -= 1
        push(15, 1)
        tick()
        if scenario == "switched":
            c._emit.assert_not_awaited()
            assert events()[-1].stage == "error"
            return
        assert bind.call_count == (1 if scenario == "same" else 2)
        assert c._pending_edit[2] is field
        c._emit.assert_awaited_once()

    def test_clean_short_edit_ends_at_eight_frames(self, audio):
        c, push, tick, _ = audio
        self._prepare_edit(audio)
        assert c._ready_edit is not None
        push(15, 1)
        tick()
        assert c._emit.await_count == 1 and c._emit.await_args.kwargs["edit_id"]
        assert c._pending_edit[1].text == "今天下午开会。"
        assert c._ready_edit is None and c._early is None
        c._whisper.finish_prepared.assert_awaited_once()

    @pytest.mark.parametrize("text,enabled", [
        ("在这个页面输入，今天下午开会。", False),
        ("在这个页面输入，今天下午开会，然后提交。", True),
        ("在这个页面输入。", True),
        ("回车。", True),
        ("打开计算器。", True),
        ("给我画一朵玫瑰花。", True),
        ("在这个页面输入，今天下午的。", True),
    ])
    def test_no_early_end_on_preview_alone(self, audio, text, enabled):
        c, push, tick, _ = audio
        self._prepare_edit(audio, text, enabled)
        push(15, 3)
        tick()
        assert c._gate.chunks and c._gate.quiet == 10
        c._emit.assert_not_awaited()

    def test_resumed_speech_discards_speculation(self, audio):
        c, push, tick, _ = audio
        self._prepare_edit(audio)
        push(400, 12)
        tick()
        assert not c._ready_edit and not c._early
        c._emit.assert_not_awaited()
        text = "在这个页面输入，今天下午开会改到明天。"
        c._whisper.prepare_final.return_value = (b"new", text, 160)
        c._whisper.finish_prepared.return_value = text
        push(15, 3)
        tick()
        push(15, 5)
        tick()
        assert c._emit.await_count == 1
        assert c._pending_edit[1].text == "今天下午开会改到明天。"

    def test_louder_tail_keeps_original_audio(self, audio):
        c, push, tick, _ = audio
        self._prepare_edit(audio)
        push(40, 3)
        tick()
        c._emit.assert_not_awaited()
        push(40, 1)
        tick()
        assert c._whisper.finish_prepared.await_args.args[0].endswith(bytes([40, 0])*960)

    def test_shortened_edit_cannot_turn_into_a_command(self, audio):
        c, push, tick, events = audio
        self._prepare_edit(audio)
        c._whisper.finish_prepared.return_value = "打开计算器。"
        push(15, 1)
        tick()
        c._emit.assert_not_awaited()
        assert events()[-1].stage == "error"

    @pytest.mark.parametrize('trial', [True, False])
    def test_partial_never_executes_and_trial_never_sends(self, audio, trial):
        c, push, tick, events = audio
        assert c.start_ptt(trial=trial)
        push(650, 16)
        tick()
        assert events()[0].stage == 'start'
        assert any(e.stage == 'meter' and e.level > 0 for e in events())
        assert events()[-1].stage == 'partial' and events()[-1].text == '打开'
        c._emit.assert_not_awaited()
        c._whisper.transcribe.assert_not_awaited()
        c.stop_ptt()
        tick()
        c._whisper.transcribe.assert_awaited_once()
        assert events()[-1].stage == ('test' if trial else 'final')
        assert events()[-1].text == '打开画图'
        assert c._delivery is None
        c._send_media.assert_not_awaited()
        if trial:
            c._emit.assert_not_awaited()
        else:
            c._emit.assert_awaited_once_with('input.text.append', text='打开画图', pointer={'x':12, 'y':14})

    def test_stale_preview_and_cancelled_final_do_not_escape(self, audio):
        c, push, tick, events = audio
        waiting = asyncio.Event()
        async def late(*args):
            await waiting.wait()
            return '旧指令'
        c._whisper.preview.side_effect = late
        c._whisper.transcribe.side_effect = late
        c.start_ptt()
        push(900, 20)
        tick()
        c.stop_ptt()
        tick()
        c.send_nack('escape')
        c._loop.call_soon(waiting.set)
        tick()
        assert events()[-1].stage == 'clear'
        assert not any(e.stage in ('final', 'partial') for e in events())
        assert all(x.args[0] != 'input.text.append' for x in c._emit.call_args_list)

    @pytest.mark.parametrize('n,dropout', [(2, False), (20,True), (1502,False)])
    def test_invalid_audio_never_becomes_a_command(self, audio, n, dropout):
        c, push, tick, events = audio
        c.start_ptt()
        push(1200,n,dropout)
        c.stop_ptt()
        tick()
        c._emit.assert_not_awaited()
        c._whisper.transcribe.assert_not_awaited()
        assert events()[-1].stage == 'error'

    def test_no_signal_hint_clears_on_input_and_never_submits(self, audio):
        c, push, tick, events = audio
        assert c.set_hands_free(True)
        push(0, 48)
        assert not events()[-1].hint
        push(0, 3)
        assert events()[-1].stage == "ambient" and events()[-1].hint == "silent"
        push(25, 3)
        assert not events()[-1].hint
        push(450, 3)
        assert any(e.stage == "start" and e.hint == "speech" for e in events())
        tick()
        c._emit.assert_not_awaited()

    def test_quiet_mic_and_fan_never_start_a_task(self, audio):
        c, push, tick, events = audio
        c._submit_vad.return_value = Mock(done=lambda: True, result=lambda: True)
        assert c.set_hands_free(True)
        push(1, 60)
        assert not any(e.hint == "silent" for e in events())
        push(170, 80)
        push(1, 20)
        tick()
        assert c._submit_vad.called
        assert not any(e.stage in ("start", "recognizing", "error") for e in events())
        c._whisper.preview.assert_not_called()
        c._whisper.transcribe.assert_not_called()
        c._emit.assert_not_awaited()

    def test_pending_voice_keeps_audio_and_reports_dropout(self, audio):
        from concurrent.futures import Future
        c, push, tick, events = audio
        future = Future()
        c._submit_vad.return_value = future
        assert c.set_hands_free(True)
        push(20, 18)
        push(400, 4)
        push(400, 1, True)
        assert not any(e.stage == "start" for e in events())
        future.set_result(False)
        push(400, 3)
        push(20, 12)
        tick()
        assert any(e.stage == "error" and "中断" in e.text for e in events())
        c._emit.assert_not_awaited()

    def test_retry_preview_early_only_until_first_words(self, audio):
        c, push, tick, events = audio
        c._whisper.preview.side_effect = ["", "打开", "打开记事本"]
        assert c.start_ptt()
        push(450, 12)
        tick()
        push(450, 8)
        tick()
        assert events()[-1].text == "打开"
        push(450, 8)
        tick()
        assert c._whisper.preview.await_count == 2
        push(450, 4)
        tick()
        assert events()[-1].text == "打开记事本"
        c._emit.assert_not_awaited()

    def test_hands_free_retains_quiet_onset_and_rejects_clicks(self, audio):
        c, push, tick, events = audio
        assert c.set_hands_free(True)
        push(25, 16)
        assert any(e.stage == 'ambient' and e.level > 0 for e in events())
        push(1000, 1)
        push(25, 16)
        assert all(x.stage != 'start' for x in events())
        push(145, 12)
        push(21, 12)
        tick()
        assert events()[-1].stage == 'final'
        c._emit.assert_awaited_once()
        assert len(c._whisper.transcribe.call_args.args[0]) > 12 * 1920

    @pytest.mark.parametrize('text,stopped', [('',False),('打了个喷嚏',False),('停止。',True)])
    def test_hands_free_interrupt_requires_spoken_stop(self, audio, text, stopped):
        c, push, tick, events = audio
        c._busy = True
        c._whisper.transcribe.return_value = text
        assert c.set_hands_free(True)
        push(20,18)
        push(400,19)
        tick()
        c.cb.on_barge_in.assert_not_called()
        push(20,12)
        tick()
        assert c.cb.on_barge_in.called == stopped
        c._emit.assert_not_awaited()

    def test_pause_after_dictation_prefix(self, audio):
        c, push, tick, events = audio
        c._whisper.preview.return_value = '在这个界面输入。'
        c.set_hands_free(True)
        push(20,18)
        push(400,20)
        tick()
        push(20,14)
        tick()
        c._whisper.transcribe.assert_not_called()
        c._whisper.preview.return_value = '在这个界面输入，今天有雨。'
        push(450,20)
        tick()
        push(20,12)
        tick()
        c._whisper.transcribe.assert_awaited_once()

    @pytest.mark.parametrize("send", [True, False])
    def test_ptt_waits_for_release_and_discards_cancelled_result(self, audio, send):
        c, push, tick, events = audio
        c._whisper.prepare_final = AsyncMock(return_value="复制")
        c._whisper.finish_prepared = AsyncMock(return_value="复制")
        c._whisper.preview.return_value = "打开画图"
        assert c.start_ptt()
        push(600, 20)
        tick()
        assert any(e.hint == "打开应用" for e in events())
        push(20, 10)
        tick()
        c._whisper.prepare_final.assert_awaited_once()
        c._emit.assert_not_awaited()
        c.stop_ptt(send=send)
        tick()
        assert c._early is None
        if send:
            c._emit.assert_awaited_once_with('input.text.append', text='复制', pointer={'x':12, 'y':14})
        else:
            c._emit.assert_not_awaited()

    def test_desktop_prediction_does_not_send_partial(self, audio):
        c, push, tick, events = audio
        c._whisper.preview.return_value = "交给 ChatGPT 写一份周报"
        c._whisper.transcribe.return_value = "打开记事本"
        c.start_ptt()
        push(600, 20)
        tick()
        assert events()[-1].hint == "ChatGPT"
        assert not c._delivery
        c.stop_ptt()
        tick()
        assert not c._delivery
        c._emit.assert_awaited_once_with('input.text.append', text='打开记事本', pointer={'x':12, 'y':14})

    def test_no_partial_on_cpu_or_when_disabled(self, audio):
        c, push, tick, events = audio
        c._whisper.device = 'cpu'
        c._whisper.transcribe.return_value = ''
        c.start_ptt()
        push(500, 33)
        tick()
        c.stop_ptt()
        tick()
        assert events()[-1].stage == 'error'
        c._emit.assert_not_awaited()
        c._whisper.device = 'cuda'
        c.settings.voice_captions = False
        c.start_ptt()
        push(500, 33)
        tick()
        c._whisper.preview.assert_not_awaited()

    def test_trial_disables_hands_free_until_explicit_restart(self, audio):
        c, push, tick, events = audio
        assert c.set_hands_free(True)
        push(24, 15)
        push(800, 15)
        assert c.start_ptt(trial=True)
        assert not c._hf_active and not c.set_hands_free(True)
        assert not c.start_ptt(trial=False)
        push(550, 20)
        c.stop_ptt()
        tick()
        assert events()[-1].stage == 'test' and not c._hf_active
        c._emit.assert_not_awaited()
        assert c.set_hands_free(True)

    def test_trial_refuses_remote_service(self, audio):
        c, push, tick, events = audio
        c.settings.stt = 'openai:test'
        assert not c.start_ptt(trial=True)
        assert events()[-1].stage == 'error'
        c._send_media.assert_not_awaited()
        c._emit.assert_not_awaited()

    def test_settings_and_caption_display(self, monkeypatch):
        from freedive.winapp import ui, voice_input
        from freedive.winapp.main import _Bridge
        monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
        monkeypatch.setattr(ui,'load_secrets',lambda:{})
        monkeypatch.setattr(ui,'save_secrets',Mock())
        monkeypatch.setattr(voice_input,'microphones',lambda sd:{'test microphone':1})
        app = ui.QApplication.instance() or ui.QApplication([])
        settings = ui.AppSettings()
        dialog = ui.SettingsDialog(settings)
        assert dialog._filter_system_audio.isChecked()
        dialog._filter_system_audio.setChecked(False)
        dialog._mic_choice.setCurrentIndex(1)
        dialog._captions.setChecked(False)
        dialog.apply_to(settings)
        assert settings.microphone == 'test microphone' and not settings.voice_captions
        assert not settings.filter_system_audio
        dialog.close()
        bar = ui.FloatingDiveBar(settings)
        subtitle = ui.VoiceCaption(bar)
        bridge = _Bridge()
        bridge.caption.connect(subtitle.display)
        bar.set_hands_free_ui(True)
        bridge.caption.emit(voice_input.Caption('ambient', level=16))
        assert bar._input_level.value() == 16 and not subtitle.isVisible()
        bar.set_hands_free_ui(False)
        assert bar._input_level.isHidden()
        for evt in (voice_input.Caption('start'), voice_input.Caption('meter', level=60, seconds=0.8),
                    voice_input.Caption('partial','正在说话')):
            bridge.caption.emit(evt)
            app.processEvents()
        assert subtitle.isVisible() and subtitle.words.text() == '正在说话' and subtitle.meter.value()==60
        bridge.caption.emit(voice_input.Caption('final','最后一句'))
        bridge.caption.emit(voice_input.Caption('partial','旧的'))
        assert subtitle.words.text() == '最后一句' and not subtitle.meter.isVisible()
        bridge.caption.emit(voice_input.Caption('clear'))
        assert not subtitle.isVisible()
        subtitle.close()
        bar.close()
        app.processEvents()


def test_steady_background_change_recovers_without_waiting_a_minute():
    from freedive.winapp.voice_input import SpeechGate
    gate = SpeechGate()
    assert all(gate.feed(b'ab', rms) == 'idle' for rms in [20]*20)
    # Recovery after a 60-second overrun is explicit; it must not run during speech.
    for rms in [128, 142, 133] * 9:
        assert not gate.steady_background(rms)
    assert not gate.steady_background(133)
    assert not gate.steady_background(133)
    assert gate.steady_background(133)
    assert 130 < gate.noise < 140
    gate.reset()
    assert all(gate.feed(b'ab',r)=='idle' for r in [128,142,133]*20)
    assert 'start' in [gate.feed(b'ab',r) for r in [480,810,550,620]]
    assert 'end' in [gate.feed(b'ab',r) for r in [128,142,133]*4]


def test_sustained_voice_is_not_reclassified_as_background():
    from freedive.winapp.voice_input import SpeechGate
    gate = SpeechGate()
    assert all(gate.feed(b'ab', 20) == 'idle' for _ in range(20))
    states = [gate.feed(b'ab', 600) for _ in range(40)]
    assert 'start' in states and 'end' not in states and states[-1] == 'speech'
    assert gate.noise < 100
    assert 'end' in [gate.feed(b'ab', 20) for _ in range(11)]


@pytest.mark.parametrize("verdict", [True, False, RuntimeError("VAD unavailable")])
def test_gain_jump_requires_non_speech_before_ending(verdict):
    from concurrent.futures import Future
    from freedive.winapp.voice_input import SpeechGate
    gate = SpeechGate()
    for rms in [20]*18 + [800]*12 + [24]*8:
        gate.feed(b'ab', rms)
    def check(data):
        assert len(data) == 40
        f = Future()
        if isinstance(verdict, Exception):
            f.set_exception(verdict)
        else:
            f.set_result(verdict)
        return f
    for rms in [153, 167, 157, 160, 143, 164, 140, 186, 180, 169]*5:
        state = gate.feed(b'ab', rms)
        if state == 'end':
            break
        gate.check_tail(rms, check)
    assert (state == 'end') == (verdict is True)
    assert (gate.noise > 140) == (verdict is True)


def test_tail_detection_cannot_cut_resumed_speech_or_affect_a_new_recording():
    from concurrent.futures import Future
    from freedive.winapp.voice_input import SpeechGate
    gate = SpeechGate()
    future = Future()
    for rms in [20]*18 + [800]*12 + [160]*30:
        if gate.feed(b'ab', rms) == 'speech':
            gate.check_tail(rms, lambda _: future)
    assert gate._tail_check
    future.set_result(True)
    gate.feed(b'ab', 800)
    gate.check_tail(800, lambda _: future)
    assert gate.noise < 40
    gate.reset()
    assert gate._tail_check is None and not gate._tail_levels


def test_onset_preserves_first_syllable_and_ignores_cancelled_checks():
    from concurrent.futures import Future
    from freedive.winapp.voice_input import SpeechGate
    pending = []
    def submit(pcm):
        result = Future()
        pending.append(result)
        return result
    gate = SpeechGate(check_onset=submit)
    for _ in range(12):
        gate.feed(b'.', 10)
    for v in b'ABC':
        assert gate.feed(bytes([v]), 340) == 'idle'
    assert gate.confirming
    gate.reset()
    pending[0].set_result(False)
    assert gate.feed(b'.', 10) == 'idle'
    for v in b'abcd':
        assert gate.feed(bytes([v]), 340) == 'idle'
    pending[-1].set_result(True)
    assert gate.feed(b'e', 340) == 'idle'
    assert gate.feed(b'f', 340) == 'idle'
    pending[-1].set_result(False)
    assert gate.feed(b'g', 340) == 'start'
    assert b''.join(gate.chunks) == b'.abcdefg'


def test_local_vad_distinguishes_fan_and_soft_command(speech_sample):
    import wave
    from concurrent.futures import Future
    np = pytest.importorskip('numpy')
    pytest.importorskip('faster_whisper.vad')
    from freedive.winapp.voice_input import SpeechGate, background_only, energy, BLOCK, RATE
    def submit(pcm):
        result = Future()
        result.set_result(background_only(pcm))
        return result
    gate = SpeechGate(check_onset=submit)
    def stream(audio):
        data = np.asarray(audio, dtype='<i2')
        for i in range(0, len(data)-BLOCK+1, BLOCK):
            pcm = data[i:i+BLOCK].tobytes()
            yield gate.feed(pcm, energy(pcm))
    rng = np.random.default_rng(18)
    fan = rng.normal(0, 140, RATE*2) + 100*np.sin(2*np.pi*120*np.arange(RATE*2)/RATE)
    assert set(stream(np.r_[np.zeros(RATE), fan, np.zeros(RATE)])) == {'idle'}
    with wave.open(str(speech_sample('02_open_notepad.wav'))) as wav:
        assert wav.getframerate() == RATE
        audio = np.frombuffer(wav.readframes(wav.getnframes()), '<i2')
    assert 'start' in stream(audio * .08)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop client")
def test_doubao_hands_free_enables_silero_vad_when_available(monkeypatch):
    from unittest.mock import Mock
    from freedive.winapp import client, secrets

    open_mic = Mock()
    monkeypatch.setattr(client, "open_stream", open_mic)
    monkeypatch.setattr(client, "silero_vad_available", lambda: True)
    monkeypatch.setattr(client, "warm_vad", lambda: None)
    c = client.FreefallWindowsClient(
        secrets.AppSettings(stt="doubao:volc.seedasr.sauc.duration"), Mock()
    )
    c._connected = True
    try:
        assert c.set_hands_free(True)
        assert c._gate.check_onset is not None
    finally:
        c.set_hands_free(False)
        c._loop.close()


def test_tail_adapts_on_fluctuating_ambient_noise():
    from concurrent.futures import Future
    from freedive.winapp.voice_input import SpeechGate

    gate = SpeechGate()
    for rms in [20] * 18 + [800] * 12:
        gate.feed(b"ab", rms)

    def check(_data):
        f = Future()
        f.set_result(True)
        return f

    ended = False
    # Mimics Realtek ambient RMS 187..330 with occasional dips causing quiet=1..2
    pattern = [210, 290, 325, 195, 250, 315, 200, 280, 330, 188] * 6
    for rms in pattern:
        state = gate.feed(b"ab", rms)
        if state == "end":
            ended = True
            break
        gate.check_tail(rms, check)
    assert ended and gate.noise > 220

