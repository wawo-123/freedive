"""Small shared HTTP helpers for adapters (httpx only, no vendor SDKs)."""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncIterator

import httpx

from ..config import _is_loopback
from ..redact import redact
from .base import ProviderError, StreamTiming, parse_retry_after

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
USER_AGENT = "freefall/0.1"

# base URL -> (event loop, pooled client). An httpx.AsyncClient belongs to
# the loop that first used it (its pool holds loop-owned sockets and locks),
# so a client from a finished loop must never be handed to the next one: the
# CLI runs several asyncio.run() blocks in one process.
_clients: dict[str, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}


def _origin(url: str) -> str:
    """Keep local and remote pools separate without caching paths or query strings."""
    target = httpx.URL(url)
    return f"{target.scheme}://{target.netloc.decode('ascii')}"


def _sanitize_no_proxy_env() -> None:
    """Drop/normalize unbracketed IPv6 literals in NO_PROXY that crash httpx.URLPattern."""
    for key in ("NO_PROXY", "no_proxy"):
        val = os.environ.get(key)
        if not val or ":" not in val:
            continue
        cleaned: list[str] = []
        changed = False
        for part in val.split(","):
            tok = part.strip()
            if not tok:
                continue
            # Unbracketed IPv6 (e.g. "::1" or "::1/128") causes httpx.InvalidURL(":1").
            if tok.count(":") >= 2 and not tok.startswith("["):
                changed = True
                continue
            cleaned.append(tok)
        if changed:
            os.environ[key] = ",".join(cleaned)


def _new_client(base_url: str, keepalive: float = 5.0) -> httpx.AsyncClient:
    trust_env = not _is_loopback(httpx.URL(base_url).host)
    if trust_env:
        _sanitize_no_proxy_env()
    return httpx.AsyncClient(
        timeout=DEFAULT_TIMEOUT,
        headers={"user-agent": USER_AGENT},
        trust_env=trust_env,
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=keepalive),
    )


async def warm_voice_client(base_url: str) -> None:
    """Prepare TLS configuration off the event loop. No network request or audio."""
    loop = asyncio.get_running_loop()
    entry = _clients.get(base_url)
    if entry and entry[0] is loop and not entry[1].is_closed:
        return
    prepared = await asyncio.to_thread(_new_client, base_url, 90.0)
    if _clients.get(base_url) is entry:
        _clients[base_url] = (loop, prepared)
    else:
        await prepared.aclose()


def client(base_url: str = "") -> httpx.AsyncClient:
    """One pooled client per base URL and event loop so TLS sessions are reused."""
    loop = asyncio.get_running_loop()
    entry = _clients.get(base_url)
    if entry is None or entry[0] is not loop or entry[1].is_closed:
        # Match doctor: a local model should not require NO_PROXY to be reachable.
        c = _new_client(base_url)
        _clients[base_url] = (loop, c)
    else:
        c = entry[1]
    return c


async def aclose_all() -> None:
    """Close this loop's pooled clients. Clients from another loop cannot be
    closed safely from here; they are dropped and reclaimed by the GC."""
    loop = asyncio.get_running_loop()
    for key in [k for k, (owner, _) in _clients.items() if owner is loop]:
        await _clients.pop(key)[1].aclose()


def _safe_error_text(body: bytes, limit: int = 400) -> str:
    """Error message only, with credentials scrubbed. Drops account ids and
    other echoed fields; keeps the error code when the body has one."""
    text = body.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, list) and err and isinstance(err[0], dict):
            err = err[0].get("error", err[0])
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or err.get("status") or err)
            code = err.get("code") or err.get("status")
            if isinstance(code, (str, int)) and str(code) not in text:
                text = f"{code}: {text}"
        else:
            text = str(err)
    except (ValueError, AttributeError):
        pass
    # Scrub before cutting, so a key is never left half-visible at the limit.
    return redact(text)[:limit]


async def _sse_data(resp: httpx.Response) -> AsyncIterator[str | None]:
    """Mark event boundaries with None, including a missing final blank line."""
    async for line in resp.aiter_lines():
        if not line:
            yield None
        elif line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                break
            if data:
                yield data
    yield None


async def sse_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timing: StreamTiming | None = None,
    base_url: str = "",
) -> AsyncIterator[dict[str, Any]]:
    """POST `payload` and yield each SSE `data:` JSON object as it arrives."""
    c = client(base_url or _origin(url))
    async with c.stream("POST", url, headers=headers, json=payload) as resp:
        if timing:
            timing.mark_headers()
        if resp.status_code >= 400:
            body = await resp.aread()
            raise ProviderError(
                f"HTTP {resp.status_code} from {httpx.URL(url).host}: {_safe_error_text(body)}",
                status=resp.status_code, retry_after=parse_retry_after(resp.headers.get("retry-after")),
            )
        pending: list[str] = []
        async for data in _sse_data(resp):
            if data is None:
                if not pending:
                    continue
                raw = "\n".join(pending)
                pending.clear()
            elif pending:
                pending.append(data)
                continue
            else:
                # Some compatible servers omit separators between complete objects.
                raw = data
            try:
                event = json.loads(raw)
            except json.JSONDecodeError as exc:
                # Only an incomplete first line can continue after a newline.
                if data is not None and exc.pos == len(raw):
                    pending.append(data)
                continue
            if isinstance(event, dict):
                yield event


async def post_json(
    url: str, *, headers: dict[str, str], payload: dict[str, Any], base_url: str = "", timeout: float | None = None
) -> dict[str, Any]:
    c = client(base_url or _origin(url))
    resp = await c.post(url, headers=headers, json=payload, timeout=timeout or DEFAULT_TIMEOUT)
    if resp.status_code >= 400:
        raise ProviderError(
            f"HTTP {resp.status_code} from {httpx.URL(url).host}: {_safe_error_text(resp.content)}",
            status=resp.status_code, retry_after=parse_retry_after(resp.headers.get("retry-after")),
        )
    return resp.json()
