"""Regression tests for v0.3.35 mouse click-through trigger lifecycle in Brain Session."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from freefall.config import Config
from freefall.server.session import Session
from freefall.types import Frame


def test_live_act_and_routine_emit_working_then_listening_labels():
    async def _run():
        ws = MagicMock()
        events: list[dict] = []
        s: Session | None = None

        async def _send(raw: str):
            ev = json.loads(raw)
            events.append(ev)
            if ev.get("type") == "computer.commands" and s is not None:
                for cmd in ev["data"].get("cmds", []):
                    fut = s.pending.get(cmd["cmd_id"])
                    if fut is not None and not fut.done():
                        fut.set_result({"cmd_id": cmd["cmd_id"], "ok": True, "at": 1.0})

        ws.send = AsyncMock(side_effect=_send)
        cfg = Config(provider="fake:demo", decider="fake:low")
        s = Session(cfg, ws=ws, host_exec=False)
        await s.create({"modes": ["dry-run"], "mode": "dry-run", "displays": []})
        s.ring.push(Frame(jpeg=b"\xff\xd8\xff\xd9", width=1280, height=720, t=1.0, seq=1, changed=True))

        # 1. live_act must transition Listening -> Working -> Listening so Tauri engages
        # full OS-level WS_EX_TRANSPARENT pass-through before pointer injection!
        events.clear()
        out = await s.live_act(["wait 10"])
        assert out
        labels = [e["data"]["label"] for e in events if e["type"] == "computer.label.updated"]
        assert labels == ["Working", "Listening"]

        # 2. run_routine must also emit Working -> Listening during local routine replay.
        events.clear()
        t = s.tasks.add("replay test", activate=True)
        routine = SimpleNamespace(name="test_routine", steps=["wait 10"])
        await s.run_routine(t, routine)
        r_labels = [e["data"]["label"] for e in events if e["type"] == "computer.label.updated"]
        assert r_labels == ["Working", "Listening"]

    asyncio.run(_run())
