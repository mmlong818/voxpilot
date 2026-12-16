"""WebSocket sessions and an owner-only local control channel.

POSIX uses a unix socket in ~/.freefall (0700). Windows has no asyncio unix
server, so there the control channel is a loopback TCP port; its port and a
random per-run token go to ~/.freefall/control-<port>.json, protected by the
user profile's ACLs, and every request must carry that token.
"""

import asyncio
import functools
import hashlib
import hmac
import ipaddress
import itertools
import json
import os
import secrets
import struct
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed

from .dispatch import DryRunOnly
from .session import Session

AUTH_SUBPROTOCOL_PREFIX = "voxpilot-auth."
APP_SUBPROTOCOL = "voxpilot.v1"
OWNER_TOKEN_ENVS = ("VOXPILOT_OWNER_TOKEN", "FREEFALL_OWNER_TOKEN")
OWNER_APP_ROLE = b"freefall owner app\n"
OWNER_BRAIN_ROLE = b"freefall owner brain\n"


def take_owner_token() -> str | None:
    """Read and pop the per-launch owner token from env so child processes never inherit it."""
    token = None
    for env_name in OWNER_TOKEN_ENVS:
        val = os.environ.pop(env_name, None)
        if token is None and val and len(val) >= 32:
            token = val
    return token


def owner_proof(token: str, role: bytes, nonce: str) -> str:
    return hmac.new(token.encode(), role + nonce.encode(), hashlib.sha256).hexdigest()


def _valid_nonce(nonce) -> bool:
    return isinstance(nonce, str) and 32 <= len(nonce) <= 128 and nonce.isascii() and nonce.isalnum()


def is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    if h in {"localhost", "::1"} or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def format_pairing_url(ws_url: str, token: str, web_origin: str = "http://127.0.0.1:5173") -> str:
    """Build a pairing URL with the token in the URL fragment (never sent to HTTP servers)."""
    base = web_origin.rstrip("/")
    return f"{base}/?brain={quote(ws_url, safe='')}#token={quote(token, safe='')}"


def extract_request_token(request) -> str | None:
    """Extract an authentication token from Authorization header, Sec-WebSocket-Protocol, or query."""
    if request is None:
        return None
    headers = getattr(request, "headers", None)
    if headers is not None:
        auth = headers.get("Authorization") or headers.get("authorization")
        if isinstance(auth, str):
            scheme, _, value = auth.strip().partition(" ")
            if scheme.lower() == "bearer" and value.strip():
                return value.strip()
        proto_header = headers.get("Sec-WebSocket-Protocol") or headers.get("sec-websocket-protocol")
        if isinstance(proto_header, str):
            for raw in proto_header.split(","):
                item = raw.strip()
                if item.startswith(AUTH_SUBPROTOCOL_PREFIX):
                    tok = item[len(AUTH_SUBPROTOCOL_PREFIX) :].strip()
                    if tok:
                        return tok
    raw_path = getattr(request, "path", "") or ""
    query = parse_qs(urlsplit(raw_path).query)
    tokens = query.get("token")
    if tokens and tokens[0].strip():
        return tokens[0].strip()
    return None


def _select_subprotocol(_conn, subprotocols):
    """Negotiate `voxpilot.v1` without echoing any `voxpilot-auth.<token>` value back."""
    if APP_SUBPROTOCOL in subprotocols:
        return APP_SUBPROTOCOL
    return None


def socket_path(port):
    directory = Path.home() / ".freefall"
    if sys.platform == "win32":
        directory.mkdir(parents=True, exist_ok=True)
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


class Hub:
    def __init__(self, cfg, *, remote_token: str | None = None, host_exec: bool = False, owner_token: str | None = None):
        self.cfg = cfg
        self.sessions = set()
        self.remote_token = remote_token.strip() if isinstance(remote_token, str) and remote_token.strip() else None
        self.host_exec = bool(host_exec)
        self._owner_token = owner_token if isinstance(owner_token, str) and len(owner_token) >= 32 else None
        self.task_ids = functools.partial(next, itertools.count(1))
        self._nonces: set[str] = set()

    @property
    def owner_only(self) -> bool:
        return self._owner_token is not None

    def owner_proof(self, data: dict) -> str | None:
        """Verify client HMAC proof and return the brain's counter-proof; pops all owner fields."""
        nonce = data.pop("owner_nonce", None)
        presented = data.pop("owner_proof", None)
        data.pop("owner_token", None)
        token = self._owner_token
        if token is None or not _valid_nonce(nonce) or not isinstance(presented, str) or nonce in self._nonces:
            return None
        if not hmac.compare_digest(presented.encode(), owner_proof(token, OWNER_APP_ROLE, nonce).encode()):
            return None
        self._nonces.add(nonce)
        return owner_proof(token, OWNER_BRAIN_ROLE, nonce)

    def is_owner(self, data: dict) -> bool:
        return self.owner_proof(data) is not None

    async def websocket(self, ws):
        req_path = urlsplit(getattr(ws.request, "path", "") or "").path
        if req_path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        if self.remote_token is not None:
            presented = extract_request_token(ws.request)
            if not presented or not hmac.compare_digest(presented, self.remote_token):
                await ws.close(1008, "unauthorized")
                return
        s = Session(self.cfg, ws, host_exec=self.host_exec, task_ids=self.task_ids)
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            proof = self.owner_proof(first["data"])
            if self.owner_only and proof is None:
                await ws.close(1008, "owner proof required")
                return
            s.owner = proof is not None
            s.owner_proof = proof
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

    async def control(self, reader, writer, *, token=None):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if token is not None:  # Windows loopback port: anyone local can connect
                presented = req.pop("token", None) if isinstance(req, dict) else None
                if not isinstance(presented, str) or not hmac.compare_digest(presented, token):
                    raise ValueError("unauthorized")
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


async def serve(
    host,
    port,
    cfg,
    *,
    remote_token: str | None = None,
    allow_origins: list[str] | None = None,
    host_exec: bool = False,
):
    token = remote_token.strip() if isinstance(remote_token, str) and remote_token.strip() else None
    if not is_loopback_host(host) and not token:
        raise ValueError(
            f"refusing to bind non-loopback host {host!r} without --remote-token or --generate-token"
        )
    if host_exec and not is_loopback_host(host):
        raise ValueError("refusing --host-exec on non-loopback host")
    hub = Hub(cfg, remote_token=token, host_exec=host_exec, owner_token=take_owner_token())
    path = socket_path(port)
    cleaned_origins = [o.strip() for o in (allow_origins or []) if o and o.strip()]
    if cleaned_origins:
        origins = [None, *cleaned_origins]
    elif token is not None:
        origins = None
    else:
        origins = [None]
    async with listen(
        hub.websocket,
        host,
        port,
        max_size=8 << 20,
        origins=origins,
        select_subprotocol=_select_subprotocol,
    ):
        if sys.platform == "win32":
            control = await _start_windows_control(hub, path)
        else:
            control = await asyncio.start_unix_server(hub.control, path)
        async with control:
            await asyncio.Future()
