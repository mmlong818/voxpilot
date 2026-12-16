"""Remote WebSocket authentication, pairing URLs, and non-loopback safety guards."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from websockets.asyncio.client import unix_connect
from websockets.asyncio.server import unix_serve
from websockets.exceptions import ConnectionClosed

from ws_test_server import socket_dir

from freefall import cli, server
from freefall.config import Config


def test_loopback_check_and_non_loopback_requires_token(capsys):
    assert server.is_loopback_host("127.0.0.1")
    assert server.is_loopback_host("localhost")
    assert server.is_loopback_host("::1")
    assert not server.is_loopback_host("0.0.0.0")
    assert not server.is_loopback_host("192.168.1.20")

    with pytest.raises(ValueError, match="refusing to bind non-loopback"):
        asyncio.run(server.serve("0.0.0.0", 8765, Config()))

    assert cli.main(["serve", "--host", "0.0.0.0", "--provider", "fake:demo"]) == 2
    assert "without authentication" in capsys.readouterr().err


def test_extract_token_subprotocol_and_pairing_url():
    req_bearer = SimpleNamespace(path="/v1/session", headers={"Authorization": "Bearer tok-abc"})
    assert server.extract_request_token(req_bearer) == "tok-abc"

    req_sub = SimpleNamespace(
        path="/v1/session",
        headers={"Sec-WebSocket-Protocol": "voxpilot.v1, voxpilot-auth.tok-sub-123"},
    )
    assert server.extract_request_token(req_sub) == "tok-sub-123"

    req_query = SimpleNamespace(path="/v1/session?token=tok-q", headers={})
    assert server.extract_request_token(req_query) == "tok-q"

    # Subprotocol negotiation returns only voxpilot.v1, never echoing the secret token.
    assert server._select_subprotocol(None, ["voxpilot.v1", "voxpilot-auth.secret"]) == "voxpilot.v1"
    assert server._select_subprotocol(None, ["voxpilot-auth.secret"]) is None

    url = server.format_pairing_url("wss://home.example.com/v1/session", "my-secret", "https://app.example.com/")
    assert url.startswith("https://app.example.com/?brain=wss%3A%2F%2Fhome.example.com%2Fv1%2Fsession#token=")
    assert "#token=my-secret" in url


def test_hub_enforces_remote_token_over_websocket():
    async def run():
        hub = server.Hub(Config(provider="fake:demo", decider="local"), remote_token="secret-tok-99")
        with socket_dir() as tmp:
            sock = tmp + "/ws"
            async with unix_serve(hub.websocket, sock, select_subprotocol=server._select_subprotocol):
                # 1. No token -> rejected with 1008 unauthorized
                async with unix_connect(sock, uri="ws://localhost/v1/session") as ws:
                    with pytest.raises(ConnectionClosed) as exc:
                        await ws.recv()
                    assert exc.value.rcvd.code == 1008
                    assert exc.value.rcvd.reason == "unauthorized"

                # 2. Wrong token -> rejected with 1008 unauthorized
                async with unix_connect(
                    sock,
                    uri="ws://localhost/v1/session",
                    subprotocols=["voxpilot.v1", "voxpilot-auth.wrong"],
                ) as ws:
                    with pytest.raises(ConnectionClosed) as exc:
                        await ws.recv()
                    assert exc.value.rcvd.code == 1008

                # 3. Valid subprotocol token -> negotiates voxpilot.v1 and creates session
                async with unix_connect(
                    sock,
                    uri="ws://localhost/v1/session",
                    subprotocols=["voxpilot.v1", "voxpilot-auth.secret-tok-99"],
                ) as ws:
                    assert ws.subprotocol == "voxpilot.v1"
                    await ws.send(json.dumps({"type": "session.create", "data": {"mode": "dry-run", "modes": ["dry-run"]}}))
                    created = json.loads(await asyncio.wait_for(ws.recv(), 3))
                    assert created["type"] == "session.created"

                # 4. Valid Authorization: Bearer header -> creates session
                async with unix_connect(
                    sock,
                    uri="ws://localhost/v1/session",
                    additional_headers={"Authorization": "Bearer secret-tok-99"},
                ) as ws:
                    await ws.send(json.dumps({"type": "session.create", "data": {"mode": "dry-run", "modes": ["dry-run"]}}))
                    created = json.loads(await asyncio.wait_for(ws.recv(), 3))
                    assert created["type"] == "session.created"

    asyncio.run(run())
