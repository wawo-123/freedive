"""Image service failures, backup ordering, and real stroke fallback through Studio/client."""
import asyncio
import base64
import io
import json
from unittest.mock import Mock

import httpx
import pytest
from PIL import Image

from freefall.painter import paint_win, refgen, studio
from freefall.painter.spec import parse_paint_request
from freefall.winapp import secrets
from freefall.winapp.client import FreefallWindowsClient
from freefall.winapp.secrets import AppSettings


def _png():
    buf = io.BytesIO()
    Image.new("RGB", (128, 128), "white").save(buf, "PNG")
    return buf.getvalue()


ROWS = [["curve", "#E969A5", 11, 150, 650, 390, 820, 610, 820, 850, 650],
        ["ellipse", "#F8B8D0", 9, 500, 400, 130, 190],
        ["line", "#367A4E", 10, 490, 610, 520, 870]]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(secrets, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(refgen, "app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(studio, "load_secrets", lambda: {})
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    monkeypatch.setattr(paint_win, "WindowsBackend", Mock(side_effect=AssertionError("real input")))
    for key in secrets.KEY_ENV_NAMES:
        monkeypatch.delenv(key, raising=False)
    return tmp_path


@pytest.mark.parametrize("status,kind,text", [
    (402, "quota", "额度不足"), (400, "config", "配置"), (401, "auth", "认证失败"),
    (404, "model", "模型不存在"), (503, "service", "暂时不可用"),
])
def test_one_shot_errors_are_actionable(isolated, monkeypatch, status, kind, text):
    cfg = AppSettings(base_url="https://images.invalid/v1", image_model="test/image")
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    response = httpx.Response(status, json={"error": {"message": "x"}})
    monkeypatch.setattr(refgen.httpx, "post", Mock(return_value=response))
    with pytest.raises(refgen.ImageServiceError) as info:
        refgen.generate_reference_painting("玫瑰", settings=cfg, save_reference=False)
    assert isinstance(info.value, RuntimeError) and info.value.kind == kind and text in str(info.value)
    assert "x" not in str(info.value) and refgen.httpx.post.call_count == 1


def test_wrapped_402_is_recognized_without_blindly_guessing_502(isolated, monkeypatch):
    cfg = AppSettings(base_url="https://images.invalid/v1", image_model="test/image")
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    for msg, expected in [
        ("minimax-code: 502 Bad Gateway: MiniMax Image returned no images", "service"),
        ("upstream status 402: image generation needs at least 100 credits", "quota"),
        ("402 Payment Required: check-in credits cannot be used for image generation", "quota"),
    ]:
        monkeypatch.setattr(refgen.httpx, "post", Mock(return_value=httpx.Response(502, json={"error": {"message": msg}})))
        with pytest.raises(refgen.ImageServiceError) as info:
            refgen.generate_reference_painting("玫瑰", settings=cfg, save_reference=False)
        assert info.value.kind == expected
        if expected == "quota":
            assert "额度不足" in str(info.value) and "check-in" not in str(info.value)


def test_backup_used_once_respects_credentials_and_never_overwrites_on_failure(isolated, monkeypatch):
    old = isolated / "last_reference.png"
    Image.new("RGB", (16, 16), "green").save(old)
    original = old.read_bytes()
    cfg = AppSettings(base_url="https://images.invalid/v1", image_model="primary/model",
                      image_fallback_model="secondary/image", image_fallback_base_url="https://backup.invalid/v1")
    monkeypatch.setattr(refgen, "load_secrets", lambda: {"FREEFALL_IMAGE_API_KEY": "first-private",
                                                        "FREEFALL_IMAGE_FALLBACK_API_KEY": "second-private"})
    post = Mock(side_effect=[httpx.Response(402, json={"error": {"message": "额度不足"}}),
                             httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(_png()).decode()}]})])
    monkeypatch.setattr(refgen.httpx, "post", post)
    img = refgen.generate_reference_painting("水彩玫瑰", settings=cfg, direction="soft rose")
    assert img.size == (128, 128)
    first, second = [call.kwargs for call in post.call_args_list]
    assert first["headers"]["Authorization"] == "Bearer first-private"
    assert second["headers"]["Authorization"] == "Bearer second-private"
    assert post.call_args_list[0].args[0] != post.call_args_list[1].args[0]
    assert second["json"]["model"] == "secondary/image"
    assert "soft rose" in second["json"]["prompt"] and "水彩玫瑰" in second["json"]["prompt"]
    assert old.read_bytes() != original

    monkeypatch.setattr(refgen, "load_secrets", lambda: {"FREEFALL_IMAGE_API_KEY": "first-private"})
    post = Mock(side_effect=[httpx.Response(402), httpx.Response(503)])
    monkeypatch.setattr(refgen.httpx, "post", post)
    before = old.read_bytes()
    with pytest.raises(refgen.ImageServiceError, match="额度不足.*暂时不可用") as info:
        refgen.generate_reference_painting("玫瑰", settings=cfg)
    assert post.call_count == 2 and old.read_bytes() == before
    assert "Authorization" not in post.call_args.kwargs["headers"]
    assert [c.kind for c in info.value.causes] == ["quota", "service"]


def test_backup_off_or_unsafe_or_identical_does_not_duplicate_charged_requests(isolated, monkeypatch):
    cfg = AppSettings(base_url="https://images.invalid/v1", image_model="test/image",
                      image_fallback_model="test/image")
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    assert len(refgen._routes(cfg, {})) == 1
    cfg.image_fallback_model = "other-image"
    cfg.image_fallback_base_url = "ftp://unsafe.invalid/v1"
    post = Mock(return_value=httpx.Response(429, json={"error": {"message": "quota exceeded"}}))
    monkeypatch.setattr(refgen.httpx, "post", post)
    with pytest.raises(refgen.ImageServiceError, match="配置有误") as info:
        refgen.generate_reference_painting("玫瑰", settings=cfg, save_reference=False)
    assert info.value.kind == "config" and post.call_count == 1
    cfg.image_fallback_enabled = False
    assert len(refgen._routes(cfg, {})) == 1


def test_decomposition_failure_does_not_retry_paid_generation(isolated, monkeypatch):
    cfg = AppSettings(base_url="https://images.invalid/v1", image_model="p")
    post = Mock(return_value=httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(_png()).decode()}]}))
    monkeypatch.setattr(refgen.httpx, "post", post)
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    monkeypatch.setattr(studio, "decompose_painting", Mock(side_effect=ValueError("split failed")))
    with pytest.raises(ValueError, match="split failed"):
        asyncio.run(studio.Studio(cfg, print).prepare(parse_paint_request("reference:玫瑰")))
    assert post.call_count == 1


def test_auto_fallback_renders_native_strokes_reviews_and_updates_preview(monkeypatch, isolated):
    logs, previews = [], []
    cfg = AppSettings(provider="openai:fake", base_url="https://images.invalid/v1",
                      image_model="p", paint_rounds=3, paint_provider="openai:designer")
    design = {"route": "reference", "direction": "warm rim light"}
    edit = {"action": "edit", "add": [["curve", "#FFFFFF", 7, 400, 600, 470, 650, 530, 650, 600, 600]]}
    answers = iter([design, dict(route="strokes", strokes=ROWS, brief="粉白玫瑰", next="加白色花瓣"),
                    edit, dict(action="accept", note="花形完成")])
    snapshots = []
    class Model:
        supports_images = True
        async def stream(self, messages, *, images, max_tokens):
            snapshots.append((json.loads(messages[-1].content), images))
            yield json.dumps(next(answers), ensure_ascii=False)
    monkeypatch.setattr(studio, "get_provider", Mock(return_value=Model()))
    monkeypatch.setattr(refgen.httpx, "post", Mock(return_value=httpx.Response(402)))
    stages = []
    engine = studio.Studio(cfg, logs.append, on_preview=lambda p, s: previews.append(p), on_stage=stages.append)
    plan = asyncio.run(engine.prepare(parse_paint_request("画一朵粉白相间的玫瑰")))
    assert len(plan.strokes) == 4 and not engine.preview_issue
    assert previews[0].preview.tobytes() != previews[1].preview.tobytes()
    assert {s.rgb for s in plan.strokes} == {(233, 105, 165), (248, 184, 208), (54, 122, 78), (255, 255, 255)}
    assert engine.render_notice and "额度不足" in engine.render_notice and "自由运笔" in engine.render_notice
    assert snapshots[0][0]["allowed_routes"] == ["strokes", "reference"]
    assert snapshots[1][0]["mode"] == "direct" and snapshots[1][0]["allowed_routes"] == ["strokes"]
    assert snapshots[2][0]["source"][0] == [1, *ROWS[0]]
    assert len(snapshots[1][1]) == 0 and len(snapshots[2][1]) == 1
    assert snapshots[2][1][0].jpeg != snapshots[3][1][0].jpeg
    assert len(previews) == 2 and engine.render_route == "direct"
    assert any("额度不足" in s and "自由运笔" in s for s in stages)
    assert any("额度不足" in m for m in logs)
    assert refgen.httpx.post.call_count == 1


@pytest.mark.parametrize("failure,expected", [("invalid", "校验"), ("network", "请求失败"),
                                              ("rejected", "漏画花蕊"), ("wrong_route", "校验")])
def test_fallback_failures_never_operate_paint(monkeypatch, isolated, failure, expected):
    cfg = AppSettings(mode="drive", allow_drive=True, provider="openai:art", image_model="p", paint_rounds=2)
    class Model:
        supports_images = True
        async def stream(self, messages, *, images, max_tokens):
            prompt = json.loads(messages[-1].content)
            if images:
                yield json.dumps(dict(action="reject", note="漏画花蕊"))
            elif "reference" in prompt["allowed_routes"] or failure == "wrong_route":
                yield json.dumps(dict(route="reference"))
            elif failure == "network":
                raise TimeoutError()
            else:
                yield json.dumps(dict(route="strokes", strokes=[] if failure == "invalid" else ROWS))
    monkeypatch.setattr(studio, "get_provider", Mock(return_value=Model()))
    monkeypatch.setattr(refgen.httpx, "post", Mock(return_value=httpx.Response(402)))
    painter = Mock()
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", painter)
    client = FreefallWindowsClient(cfg, Mock())
    try:
        result = asyncio.run(client._execute_item({"line": 'paint "粉白玫瑰"', "mode": "drive"}))
    finally:
        client._loop.close()
    assert not result["ok"] and "未操作画图" in result["error"]
    assert expected in result["error"] and "额度不足" in result["error"]
    assert refgen.httpx.post.call_count == 1
    painter.assert_not_called()
    if failure == "rejected":
        with Image.open(isolated / "last_painting_plan.png") as actual:
            actual.verify()


def test_reference_mode_reports_cause_but_direct_never_calls_service(monkeypatch, isolated):
    cfg = AppSettings(provider="fake:demo", base_url="https://images.invalid/v1", image_model="p",
                      paint_mode="reference")
    post = Mock(return_value=httpx.Response(401, json={"error": {"message": "invalid api key: secret-value"}}))
    monkeypatch.setattr(refgen.httpx, "post", post)
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    with pytest.raises(refgen.ImageServiceError, match="认证失败") as info:
        asyncio.run(studio.Studio(cfg, print).prepare(parse_paint_request("玫瑰")))
    assert "secret-value" not in str(info.value) and post.call_count == 1
    post.reset_mock()
    cfg.paint_mode = "direct"
    monkeypatch.setattr(studio, "get_provider", Mock(side_effect=AssertionError("not configured")))
    with pytest.raises(ValueError, match="自由运笔需要"):
        asyncio.run(studio.Studio(cfg, print).prepare(parse_paint_request("玫瑰")))
    post.assert_not_called()


def test_fallback_cancellation_does_not_call_designer(monkeypatch, isolated):
    cfg = AppSettings(base_url="https://images.invalid/v1", image_model="p")
    monkeypatch.setattr(refgen, "load_secrets", lambda: {})
    monkeypatch.setattr(refgen.httpx, "post", Mock(return_value=httpx.Response(402)))
    cfg.image_fallback_model = "second"
    def check():
        if refgen.httpx.post.called:
            raise InterruptedError()
    with pytest.raises(InterruptedError):
        refgen.generate_reference_painting("玫瑰", settings=cfg, check=check)
    assert refgen.httpx.post.call_count == 1


def test_fallback_notice_and_backup_route_reach_client_feedback(monkeypatch, isolated):
    cfg = AppSettings(mode="drive", allow_drive=True, provider="openai:fake",
                      base_url="https://images.invalid/v1", image_model="p", paint_provider="openai:artist")
    cfg.image_fallback_model = "backup-image"
    cfg.paint_review = False
    cfg.paint_design = False
    img = Image.new("RGB", (140, 140), "white")
    from PIL import ImageDraw
    ImageDraw.Draw(img).ellipse((10,10,130,130), outline="red", width=5)
    out = io.BytesIO()
    img.save(out,"PNG")
    post = Mock(side_effect=[httpx.Response(402), httpx.Response(200, json={
        "data": [{"b64_json": base64.b64encode(out.getvalue()).decode()}]})])
    monkeypatch.setattr(refgen.httpx, "post", post)
    painter = Mock()
    painter.return_value.execute_plan.return_value = (True, "已绘制")
    monkeypatch.setattr(paint_win, "Win11PaintExecutor", painter)
    client = FreefallWindowsClient(cfg, Mock())
    try:
        result = asyncio.run(client._execute_item({"line": 'paint "玫瑰"', "mode": "drive"}))
    finally:
        client._loop.close()
    assert result["ok"] and "备用生图 backup-image" in client._edit_result
    assert "尚未保存" in client._edit_result
    assert "生图 backup-image · Freefall 拆笔 · 预览未复核" in client._edit_result
    assert "artist" not in client._edit_result
    assert any(c.args[0] == "progress" and "备用" in c.args[1] and "额度" in c.args[1]
               for c in client.cb.on_log.call_args_list)
    assert "备用生图" in client.cb.on_say.call_args.args[0]
    assert post.call_count == 2
    painter.return_value.execute_plan.assert_called_once()
    with Image.open(isolated / "last_reference.png") as actual:
        assert actual.size == img.size


def test_settings_fallback_roundtrip_legacy_defaults_and_mask(monkeypatch, isolated):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from freefall.winapp import ui
    app = ui.QApplication.instance() or ui.QApplication([])
    (isolated / "settings.json").write_text('{"provider":"openai:artist"}', encoding="utf-8")
    old = secrets.load_settings()
    assert old.image_fallback_enabled is True and old.image_fallback_model == ""
    assert old.image_fallback_base_url == ""
    dialog = ui.SettingsDialog(old)
    dialog._image_fallback_model.setText("backup-image")
    dialog._image_fallback_base_url.setText("https://backup.invalid/v1/")
    dialog._key_edits["FREEFALL_IMAGE_FALLBACK_API_KEY"].setText("private-backup")
    saved = dialog.apply_to(old)
    secrets.save_settings(saved)
    saved = secrets.load_settings()
    assert secrets.load_secrets()["FREEFALL_IMAGE_FALLBACK_API_KEY"] == "private-backup"
    assert saved.image_fallback_model == "backup-image" and saved.image_fallback_base_url.endswith("/v1")
    assert dialog._key_edits["FREEFALL_IMAGE_FALLBACK_API_KEY"].echoMode() == ui.QLineEdit.EchoMode.Password
    assert "private-backup" not in (isolated / "settings.json").read_text(encoding="utf-8")
    dialog.close()
    app.processEvents()



@pytest.mark.parametrize("body,status,kind", [
    ({"failed_items": [{"err_code": 402, "error_msg": "failed"}]}, 200, "quota"),
    ({"error": {"code": "insufficient_quota"}}, 429, "quota"),
    ({"error": {"message": "request id 402 in log"}}, 502, "service"),
    ({"error": {"message": "too many requests"}}, 429, "rate"),
])
def test_gateway_errors_are_classified_without_guessing(monkeypatch, body, status, kind):
    monkeypatch.setattr(refgen.httpx, "post", Mock(return_value=httpx.Response(status, json=body)))
    with pytest.raises(refgen.ImageServiceError) as caught:
        refgen.generate_reference_painting("花", settings=AppSettings(), save_reference=False)
    assert caught.value.kind == kind


@pytest.mark.parametrize("reply", [
    httpx.Response(403, json={"error": {"code": "content_policy_violation"}}),
    httpx.Response(200, json={"data": [{"b64_json": "not-a-png"}]}),
])
def test_refusal_or_unreadable_image_never_requests_another_image(monkeypatch, reply):
    post = Mock(return_value=reply)
    monkeypatch.setattr(refgen.httpx, "post", post)
    cfg = AppSettings(image_fallback_model="secondary/image", paint_design=False)
    with pytest.raises(refgen.ImageServiceError):
        asyncio.run(studio.Studio(cfg, print).prepare(parse_paint_request("reference:花")))
    assert post.call_count == 1


def test_text_only_designer_fallback_does_not_claim_review(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr(refgen.httpx, "post", Mock(side_effect=httpx.ReadTimeout("private")))
    monkeypatch.setattr(studio, "get_provider", Mock(return_value=Mock(supports_images=False)))
    ask = AsyncMock(side_effect=[dict(route="reference"), dict(route="strokes", strokes=ROWS)])
    monkeypatch.setattr(studio, "_json", ask)
    engine = studio.Studio(AppSettings(provider="openai:art"), print)
    assert asyncio.run(engine.prepare(parse_paint_request("花"))).style == "direct"
    assert ask.await_count == 2 and "超时" in engine.render_notice
    assert "视觉" not in engine.render_notice and "private" not in engine.render_notice


def test_partial_design_reports_only_complete_rows(monkeypatch):
    class Model:
        supports_images = True
        async def stream(self, *args, **kwargs):
            yield '{"route":"strokes","strokes":[' + json.dumps(ROWS[0]) + ',["curve",'
            yield 'invalid'
    updates = []
    monkeypatch.setattr(studio, "monotonic", Mock(side_effect=[0, 2, 2, 2]))
    with pytest.raises(json.JSONDecodeError):
        asyncio.run(studio._json(Model(), studio._DESIGN, {}, progress=updates.append))
    assert updates == [1]


def test_compact_bar_keeps_input_stop_and_feedback(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from freefall.winapp import ui
    app = ui.QApplication.instance() or ui.QApplication([])
    bar = ui.FloatingDiveBar(AppSettings(compact_bar=True))
    try:
        bar.show()
        app.processEvents()
        height = bar.height()
        assert bar._mic_btn.isVisible() and not bar._meta_left.isVisible()
        assert bar._settings_btn.isHidden()
        bar._input.setText("粉白玫瑰")
        bar.set_hands_free_ui(True)
        bar.set_status("Working", "#38bdf8")
        bar.show_feedback("改用自由运笔", persistent=True)
        app.processEvents()
        assert bar.height() > height and bar._stop_btn.isVisible()
        assert bar._meta_left.isVisible() and bar._hf_btn.isVisible()
        assert bar._meta_left.text() == "改用自由运笔"
        bar._fold.click()
        assert bar._input.text() == "粉白玫瑰" and bar._settings_btn.isVisible()
        assert bar._stop_btn.isVisible() and bar._meta_left.text() == "改用自由运笔"
        bar._fold.click()
        bar.set_hands_free_ui(False)
        bar.set_status("Listening", "#22c55e")
        bar._restore_meta()
        app.processEvents()
        assert bar.height() == height
    finally:
        bar.close()
        app.processEvents()


def test_failed_cache_write_preserves_previous_image(monkeypatch, isolated):
    target = isolated / "last_reference.png"
    target.write_bytes(_png())
    def partial(path, **kwargs):
        path.write_bytes(b"unfinished")
        raise OSError("disk full")
    image = Mock()
    image.save.side_effect = partial
    refgen.save_reference_image(image)
    assert target.read_bytes() == _png()
    assert list(isolated.iterdir()) == [target]


def test_same_gateway_inherits_image_key_and_redacts_it():
    cfg = AppSettings(image_base_url="https://images.invalid/v1/", image_fallback_model="other")
    first, second = refgen._routes(cfg, {"FREEFALL_IMAGE_API_KEY": "image-secret"})
    assert first.url == second.url and second.api_key == "image-secret"
    assert "image-secret" not in repr(second)
    cfg.image_fallback_base_url = "https://different.invalid/v1"
    assert not refgen._routes(cfg, {"FREEFALL_IMAGE_API_KEY": "image-secret"})[1].api_key


def test_bad_revision_returns_precise_correction_before_acceptance(monkeypatch):
    from unittest.mock import AsyncMock
    provider = Mock(supports_images=True)
    monkeypatch.setattr(studio, "get_provider", Mock(return_value=provider))
    ask = AsyncMock(side_effect=[dict(route="strokes", strokes=ROWS),
                   dict(action="edit", remove=[1, 1]), dict(action="accept")])
    monkeypatch.setattr(studio, "_json", ask)
    engine = studio.Studio(AppSettings(provider="openai:art"), print)
    plan = asyncio.run(engine.prepare(parse_paint_request("direct:花")))
    assert "each source ID once" in ask.call_args.args[2]["previous_error"]
    assert not engine.preview_issue and len(plan.strokes) == 3
