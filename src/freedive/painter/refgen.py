"""Multi-style reference painting image generator via local proxy (/v1/images/generations) or local file."""
from __future__ import annotations

import base64
import os
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
from PIL import Image

from ..config import check_base_url
from ..winapp.secrets import AppSettings, app_data_dir, load_secrets, load_settings
from .spec import PaintRequest, parse_paint_request


class ImageServiceError(RuntimeError):
    """An image service failure classified only from evidence in its reply."""

    def __init__(self, message: str, kind: str = "service", status: int | None = None,
                 causes: tuple["ImageServiceError", ...] = ()):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.causes = causes


@dataclass(frozen=True)
class ImageRoute:
    model: str
    url: str
    api_key: str = field(repr=False)
    backup: bool = False


def _build_style_prompt(req: PaintRequest) -> str:
    subj = req.subject
    if req.style == "sketch":
        return (
            f"Clean fine-art graphite pencil sketch and ink line drawing of {subj}, "
            "single iconic hero subject centered on pure crisp solid white paper, "
            "bold expressive clean contour lines, delicate artistic cross-hatching shading, "
            "high contrast black/charcoal lines on pure white background, generous white margin, "
            "no text, no signature, no watermark."
        )
    if req.style == "ink":
        return (
            f"Traditional Chinese sumi-e ink-wash painting (水墨国画) of {subj}, "
            "single poetic centered composition on pure crisp solid white Xuan paper, "
            "expressive calligraphic ink strokes, graceful light-to-dark ink gradations with subtle mineral tint, "
            "generous white margin, no seal stamp, no text, no signature, no watermark."
        )
    if req.style == "oil":
        return (
            f"Museum classical impasto oil painting of {subj}, "
            "one single iconic hero subject centered on pure crisp solid white background, "
            "bold sculptural brushstrokes, vivid rich layered pigments, dramatic light-to-dark shading and luminous highlights, "
            "generous white margin, no frame, no text, no signature, no watermark."
        )
    if req.style == "landscape":
        return (
            f"Breathtaking museum gouache and oil landscape painting of {subj}, "
            "full-frame composition with clear distinct atmospheric depth layers (luminous sky, distant horizon, vivid foreground), "
            "clean bold readable silhouettes, harmonious vibrant color zones, rich painterly lighting, "
            "no border, no text, no signature, no watermark."
        )
    if req.style == "watercolor":
        return (
            f"Luminous watercolor illustration of {subj}, "
            "one single iconic hero subject centered on pure crisp solid white watercolor paper, "
            "translucent layered washes, graceful soft edges, delicate dark accents and crisp white highlights, "
            "generous pure white margin, no background stains, no text, no signature, no watermark."
        )
    # Default: botanical / studio gouache+watercolor
    return (
        f"Elegant editorial gouache illustration of {subj}, "
        "one single iconic hero subject centered on a pure crisp solid white background, "
        "large graceful clearly separated layered forms with rich luminous light-to-dark shading, "
        "vibrant harmonious colors, delicate crisp contours and highlights, "
        "generous pure white margin on all four sides, zero background stains or clutter, "
        "no border, no text, no signature, no watermark."
    )


_QUOTA_TEXT = re.compile(
    r"insufficient[_ -](?:balance|credits?|funds?|quota)|quota[_ -](?:exceeded|exhausted)"
    r"|exceeded (?:your )?(?:current )?quota|not enough (?:credits?|balance|quota)"
    r"|needs at least \d+ credits|余额不足|额度(?:不足|耗尽|用尽|已用完)|积分不足", re.I)


def _service_error(resp: httpx.Response, model: str, body) -> ImageServiceError:
    """Only interpret explicit upstream errors. Do not echo raw provider messages."""
    error = (body.get("error") or body) if isinstance(body, dict) else {}
    if isinstance(error, dict):
        failed = error.get("failed_items")
        if isinstance(failed, list) and failed and isinstance(failed[0], dict):
            error = failed[0]
    if not isinstance(error, dict):
        error = {"message": error}
    msg = " ".join(str(error.get(k) or "")[:800] for k in
                   ("message", "type", "detail", "code", "error_msg")).lower()
    status = resp.status_code
    if status >= 500 or resp.is_success:
        code = str(error.get("err_code") or error.get("status") or error.get("code") or "")
        wrapped = re.search(r"\b(?:http(?:/\d\.\d)?\s+|status[=: ]+)([45]\d\d)\b|\b(402) payment required", msg)
        if re.fullmatch(r"[45]\d\d", code):
            status = int(code)
        elif wrapped:
            status = int(wrapped[1] or wrapped[2])
    if re.search(r"content[_ -]?(?:filter|policy)|safety filter|moderation|内容审核|敏感词", msg):
        kind, hint = "content", "提示词未通过内容审核，请调整描述"
    elif status == 402 or _QUOTA_TEXT.search(msg):
        kind, hint = "quota", "生图额度不足或余额不可用于生图"
    elif status == 429 or re.search(r"rate[_ -]limit|too many requests|限流", msg):
        kind, hint = "rate", "生图请求过于频繁，请稍后再试"
    elif status in (401, 403) or re.search(r"invalid[_ -]api[_ -]key|认证失败", msg):
        kind, hint = "auth", "认证失败或无权限，请检查密钥和模型权限"
    elif status in (404, 405) or re.search(r"model[_ -]not[_ -]found|unknown model|模型不存在", msg):
        kind, hint = "model", "模型不存在或接口不支持生图"
    elif status in (400, 413, 422):
        kind, hint = "config", "配置有误，请检查生图参数和尺寸"
    elif status in (408, 504):
        kind, hint = "timeout", "生图服务响应超时"
    elif "minimax image returned no images" in msg:
        kind, hint = "service", "MiniMax 未返回图片，请检查生图额度和服务状态"
    else:
        kind, hint = "service", "生图服务暂时不可用"
    label = f"HTTP {resp.status_code}" if not resp.is_success else "服务报错"
    if status != resp.status_code:
        label += f"，上游 {status}"
    return ImageServiceError(f"{hint}（{model} · {label}）", kind, status)


def _read_image(body) -> Image.Image:
    try:
        item = body["data"][0]
        encoded = item.get("b64_json") or ""
        url = item.get("url") or ""
        if encoded or url.startswith("data:image/"):
            raw = base64.b64decode((encoded or url).split(",", 1)[-1], validate=True)
        else:
            check_base_url("image", url)
            r2 = httpx.get(url, timeout=45.0, follow_redirects=True)
            r2.raise_for_status()
            raw = r2.content
        with Image.open(BytesIO(raw)) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError("Oversize image")
            return image.convert("RGB")
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, Image.DecompressionBombError):
        raise ImageServiceError("生图服务返回了图片信息，但图片无法读取，请检查模型和接口", "image") from None


def _routes(settings: AppSettings, secrets: dict, *, base_url=None, api_key=None) -> list[ImageRoute]:
    primary_model = settings.image_model.strip()
    if not primary_model:
        raise ValueError("在线生图已关闭，请使用直接运笔或在绘画设置里指定生图模型")
    shared = (settings.base_url or "http://127.0.0.1:3425/v1").rstrip("/")
    primary_url = (base_url or settings.image_base_url or shared).rstrip("/")
    key = api_key
    if key is None and primary_url == (settings.image_base_url or shared).rstrip("/"):
        key = secrets.get("FREEFALL_IMAGE_API_KEY") or os.getenv("FREEFALL_IMAGE_API_KEY")
        if not key and settings.base_url and primary_url == shared:
            key = secrets.get("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")
    routes = [ImageRoute(primary_model, primary_url, key or "")]
    backup_model = settings.image_fallback_model.strip()
    if base_url is not None or api_key is not None or not settings.image_fallback_enabled or not backup_model:
        return routes
    backup_url = (settings.image_fallback_base_url.strip() or primary_url).rstrip("/")
    backup_key = secrets.get("FREEFALL_IMAGE_FALLBACK_API_KEY") or os.getenv("FREEFALL_IMAGE_FALLBACK_API_KEY")
    if not backup_key and backup_url == primary_url:
        backup_key = key
    if not backup_key and settings.base_url and backup_url == shared:
        backup_key = secrets.get("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")
    backup = ImageRoute(backup_model, backup_url, backup_key or "", True)
    if (backup.model, backup.url, backup.api_key) != (primary_model, primary_url, key or ""):
        routes.append(backup)
    return routes


def generate_with_route(req: PaintRequest, route: ImageRoute, *, direction: str = "") -> Image.Image:
    """Make one request. Raises ImageServiceError only at the service/image boundary."""
    try:
        check_base_url("image", route.url)
    except ValueError:
        raise ImageServiceError(f"生图模型 {route.model} 配置有误：服务地址无效或不符合安全传输要求", "config") from None
    headers = {"Content-Type": "application/json"}
    if route.api_key:
        headers["Authorization"] = f"Bearer {route.api_key}"
    art_prompt = _build_style_prompt(req)
    if direction:
        art_prompt += " Art direction (preserve the requested subject and style): " + direction[:900]
    payload = {"model": route.model, "prompt": art_prompt, "size": "1024x1024"}
    try:
        resp = httpx.post(f"{route.url}/images/generations", headers=headers, json=payload, timeout=60.0)
    except httpx.TimeoutException:
        raise ImageServiceError(f"生图服务超时（{route.model}）", "timeout") from None
    except (httpx.InvalidURL, httpx.LocalProtocolError, UnicodeError):
        raise ImageServiceError("生图地址或密钥格式有误", "config") from None
    except httpx.HTTPError:
        raise ImageServiceError(f"生图服务连接失败（{route.model}）", "network") from None
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if not resp.is_success or (isinstance(body, dict) and not body.get("data")
                               and (body.get("error") or body.get("failed_items"))):
        raise _service_error(resp, route.model, body)
    return _read_image(body)


def save_reference_image(image: Image.Image) -> None:
    """Replace the cached reference only after writing a complete PNG."""
    try:
        target = app_data_dir() / "last_reference.png"
        with NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            path = Path(temp.name)
        try:
            image.save(path, format="PNG")
            path.replace(target)
        finally:
            path.unlink(missing_ok=True)
    except OSError:
        pass  # A read-only cache should not prevent drawing.


def generate_reference_painting(
    subject_or_req: str | PaintRequest,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    settings: AppSettings | None = None,
    direction: str = "",
    save_reference: bool = True,
    on_backup=None,
    check=None,
) -> Image.Image:
    """Generate a reference with optional backup. Failure never overwrites the last valid one."""
    req = subject_or_req if isinstance(subject_or_req, PaintRequest) else parse_paint_request(subject_or_req)
    if req.local_image_path:
        with Image.open(Path(req.local_image_path)) as local:
            return local.convert("RGB")
    settings = settings or load_settings()
    routes = _routes(settings, load_secrets(), base_url=base_url, api_key=api_key)
    failures = []
    for route in routes:
        if check:
            check()
        if route.backup and on_backup:
            on_backup(route.model, failures[0])
            if check:
                check()
        try:
            img = generate_with_route(req, route, direction=direction)
        except ImageServiceError as exc:
            if check:
                check()
            failures.append(exc)
            # A policy refusal is terminal. A returned image that failed to
            # download may already have been charged, so don't regenerate it.
            if exc.kind in ("content", "image") or route is routes[-1]:
                if len(failures) == 1:
                    raise
                raise ImageServiceError(" / ".join(map(str, failures)), exc.kind,
                                        exc.status, tuple(failures)) from None
            continue
        if check:
            check()
        if save_reference:
            save_reference_image(img)
        return img
    raise AssertionError("missing image route")
