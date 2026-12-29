"""WebSocket sessions and an owner-only local control channel.

POSIX uses a 0600 unix socket in ~/.freefall (0700) plus a random per-run
token in control-<port>.token (0600) and peer-UID verification. Windows has no
asyncio unix server, so there the control channel is a loopback TCP port; its
port and random per-run token go to ~/.freefall/control-<port>.json, protected
by the user profile's ACLs, and every request must carry that token.
"""

import asyncio
import ctypes
import hmac
import json
import logging
import os
import secrets
import socket
import struct
import sys
import tempfile
from pathlib import Path

from websockets.asyncio.server import ServerConnection, serve as listen
from websockets.exceptions import ConnectionClosed, InvalidMessage, InvalidUpgrade

from .dispatch import DryRunOnly
from .session import Session


def socket_path(port):
    directory = Path.home() / ".freefall"
    if sys.platform == "win32":
        from ..win_acl import private_dir
        private_dir(directory, control=True)
        return directory / f"control-{port}.json"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid == os.getuid() and info.st_mode & 0o077 and not info.st_mode & 0o022:
        # Made earlier under the default umask: others could read it but never
        # write to it, so nothing can have been planted and tightening is safe.
        directory.chmod(0o700)
        info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.freefall must be private (0700)")
    return directory / f"control-{port}.sock"


def control_token_path(path):
    return Path(path).with_suffix(".token")


def _check_peer_uid(writer) -> bool:
    """Verify the Unix-socket peer runs as the current UID (fail closed)."""
    sock = writer.get_extra_info("socket")
    if sock is None or not hasattr(os, "getuid"):
        return False
    expected = os.getuid()
    try:
        if sys.platform.startswith("linux") and hasattr(socket, "SO_PEERCRED"):
            cred = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", cred)
            return uid == expected
        libc = ctypes.CDLL(None, use_errno=True)
        getpeereid = getattr(libc, "getpeereid", None)
        if getpeereid is None:
            return False
        euid = ctypes.c_uint32()
        egid = ctypes.c_uint32()
        if getpeereid(sock.fileno(), ctypes.byref(euid), ctypes.byref(egid)) != 0:
            return False
        return euid.value == expected
    except (OSError, ValueError, struct.error, AttributeError):
        return False


class Hub:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sessions = set()

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        s = Session(self.cfg, ws)
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            await s.create(first["data"])
            self.sessions.add(s)
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            await s.close()

    async def control(self, reader, writer, *, token=None, require_peer_uid=False):
        try:
            if require_peer_uid and not _check_peer_uid(writer):
                raise ValueError("unauthorized")
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if not isinstance(req, dict):
                raise ValueError("unauthorized")
            presented = req.pop("token", None)
            if not isinstance(token, str) or not token or not isinstance(presented, str) or not hmac.compare_digest(presented, token):
                raise ValueError("unauthorized")
            if not isinstance(req.get("op"), str):
                raise ValueError("invalid control request")
            if not self.sessions:
                result = {"offline": True}
            elif len(self.sessions) > 1:
                raise ValueError("connect only one app for MCP control")
            else:
                result = {"value": await next(iter(self.sessions)).call(**req)}
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


class _WindowsControl:
    """Loopback control server plus its endpoint file, removed on exit."""

    def __init__(self, server, path):
        self.server = server
        self.path = path

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.path.unlink(missing_ok=True)
        self.server.close()
        await self.server.wait_closed()
        return False


async def _start_windows_control(hub, path):
    token = secrets.token_hex(32)
    server = await asyncio.start_server(
        lambda r, w: hub.control(r, w, token=token), "127.0.0.1", 0, limit=256 << 10
    )
    path = Path(path)
    tmp = None
    try:
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        tmp = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"port": server.sockets[0].getsockname()[1], "token": token}))
        os.replace(tmp, path)
    except BaseException:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        server.close()
        await server.wait_closed()
        raise
    return _WindowsControl(server, path)


class _UnixControl:
    """POSIX Unix-socket control server plus its 0600 token file, removed on exit."""

    def __init__(self, server, path, token_path):
        self.server = server
        self.path = path
        self.token_path = token_path

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.token_path.unlink(missing_ok=True)
        self.path.unlink(missing_ok=True)
        self.server.close()
        await self.server.wait_closed()
        return False


async def _start_unix_control(hub, path):
    path = Path(path)
    info = path.parent.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("control socket directory must be private (0700)")
    token = secrets.token_hex(32)
    token_path = control_token_path(path)
    server = await asyncio.start_unix_server(
        lambda r, w: hub.control(r, w, token=token, require_peer_uid=True),
        str(path),
        limit=256 << 10,
    )
    tmp = None
    try:
        os.chmod(path, 0o600)
        fd, name = tempfile.mkstemp(dir=str(token_path.parent), prefix=token_path.name + ".", suffix=".tmp")
        tmp = Path(name)
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token)
        os.replace(tmp, token_path)
    except BaseException:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        token_path.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        server.close()
        await server.wait_closed()
        raise
    return _UnixControl(server, path, token_path)


class _ProbeFilter(logging.Filter):
    """Drop websockets' "opening handshake failed" traceback when the peer was
    only checking the port: the macOS app connects and closes to see whether a
    brain is listening, and plain HTTP clients send `Connection: close`. Any
    other handshake failure keeps its traceback."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.getMessage() != "opening handshake failed" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        probe = isinstance(exc, InvalidUpgrade) or (
            isinstance(exc, InvalidMessage) and isinstance(exc.__cause__, EOFError)
        )
        return not probe


def ws_logger() -> logging.Logger:
    log = logging.getLogger("freedive.server.ws")
    if not any(isinstance(f, _ProbeFilter) for f in log.filters):
        log.addFilter(_ProbeFilter())
    return log


class _SessionConnection(ServerConnection):
    async def handshake(self, *args, **kwargs):
        await super().handshake(*args, **kwargs)
        # New websockets releases return normally for malformed HTTP. Preserve
        # the diagnostic once, while _ProbeFilter still silences port probes.
        exc = self.protocol.handshake_exc
        if self.request is None and isinstance(exc, InvalidMessage):
            ws_logger().error("opening handshake failed", exc_info=exc)


async def serve(host, port, cfg):
    from ..audio.stt import warmup_stt

    hub = Hub(cfg)
    path = socket_path(port)
    warmup_task = asyncio.create_task(warmup_stt(cfg))
    try:
        async with listen(hub.websocket, host, port, max_size=8 << 20, origins=[None], logger=ws_logger(),
                          create_connection=_SessionConnection):
            if sys.platform == "win32":
                control = await _start_windows_control(hub, path)
            else:
                control = await _start_unix_control(hub, path)
            async with control:
                await asyncio.Future()
    finally:
        warmup_task.cancel()
