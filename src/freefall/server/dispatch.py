"""Per-run bridge from the streaming planner to an acknowledging client."""

import uuid
from io import BytesIO

from PIL import Image
from ..act.backend import make_input_backend
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import Brain
from ..clock import ActionTiming
from ..commands import COORD_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, MUTATING, Command, describe_command, parse_line
from ..safety.gate import SafetyGate


def target(cmd, frame):
    meta = getattr(frame, "meta", {}) or {}
    disp = getattr(frame, "display", None)
    display_id = meta.get("display", getattr(disp, "display_id", 0) if disp is not None else 0)
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=display_id)
    if cmd.verb not in COORD_VERBS or cmd.args.get("rel"):
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=display_id,
    )


def patch_mean_diff(frame_a, frame_b, point, cmd, radius: int = 8) -> float | None:
    """Mean absolute grayscale pixel diff (0..255) around `point` between two frames.
    Returns `255.0` if frame dimensions/display changed, `0.0` if bytes are identical, or `None` if unavailable."""
    if frame_a is None or frame_b is None or point is None:
        return None
    if frame_a is frame_b:
        return 0.0
    if (frame_a.width, frame_a.height, frame_a.meta.get("display")) != (
        frame_b.width,
        frame_b.height,
        frame_b.meta.get("display"),
    ):
        return 255.0
    if frame_a.jpeg == frame_b.jpeg:
        return 0.0
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - radius, min(y, v) - radius, max(x, u) + radius + 1, max(y, v) + radius + 1)

    def _patch(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).convert("L").tobytes()

    try:
        a_bytes = _patch(frame_a)
        b_bytes = _patch(frame_b)
    except Exception:
        return None
    if len(a_bytes) != len(b_bytes):
        return 255.0
    if not a_bytes:
        return 0.0
    return sum(abs(a - b) for a, b in zip(a_bytes, b_bytes)) / len(a_bytes)


def window_drifted(
    expected_fg: dict | None,
    live_fg: dict | None,
    *,
    max_move_px: int = 32,
    check_geometry: bool = True,
) -> str | None:
    """Return a concise Chinese drift reason if the foreground window identity or geometry
    shifted between observation and execution (NOCA Control #2 / #4), else None."""
    if not isinstance(expected_fg, dict) or not isinstance(live_fg, dict):
        return None
    if expected_fg.get("is_self") or live_fg.get("is_self"):
        return None
    exp_hwnd = expected_fg.get("hwnd")
    live_hwnd = live_fg.get("hwnd")
    exp_app = str(expected_fg.get("app") or expected_fg.get("title") or "").strip()
    live_app = str(live_fg.get("app") or live_fg.get("title") or "").strip()
    if exp_hwnd and live_hwnd and exp_hwnd != live_hwnd:
        return f"前台窗口已切换（预期「{exp_app or exp_hwnd}」，当前「{live_app or live_hwnd}」）"
    if exp_app and live_app and exp_app.lower() != live_app.lower():
        return f"前台应用已切换（预期「{exp_app}」，当前「{live_app}」）"
    if check_geometry:
        exp_rect = expected_fg.get("rect")
        live_rect = live_fg.get("rect")
        if (
            isinstance(exp_rect, (list, tuple))
            and isinstance(live_rect, (list, tuple))
            and len(exp_rect) == 4
            and len(live_rect) == 4
        ):
            delta = max(abs(int(a) - int(b)) for a, b in zip(exp_rect, live_rect))
            if delta > max_move_px:
                return f"目标窗口位置或大小已移动 {delta}px"
    return None


def _live_fg_window(session) -> dict | None:
    provider = getattr(session, "fg_window_provider", None)
    if callable(provider):
        try:
            return provider()
        except Exception:
            return None
    import sys

    if sys.platform != "win32":
        return None
    try:
        from ..act.win32 import foreground_window_snapshot

        return foreground_window_snapshot()
    except Exception:
        return None


def stale(cmd, frame, latest, now):
    if cmd.verb in ELEMENT_REF_VERBS or cmd.verb == "scroll":
        return False  # elements re-read themselves; scroll on animated webpages should never false-fail
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    diff = patch_mean_diff(frame, latest, point, cmd, radius=8)
    return diff is not None and diff >= 8.0


class WireGate(SafetyGate):
    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
        )

        self.held = session.held
        # NOCA Control #4 (Exact-Call Approval Lock): track single-use confirmation IDs
        # and last invalidation reason so stale approvals can never be replayed.
        self._used_confirm_ids: set[str] = set()
        self.last_invalidation_reason: str | None = None

    async def ask(self, cmd, verdict):
        s = self.s
        key = uuid.uuid4().hex
        self.last_invalidation_reason = None
        pre_frame = s.ring.newest()
        pre_fg = (
            (pre_frame.meta.get("fg_window") if pre_frame is not None else None)
            or _live_fg_window(s)
        )
        point = target(cmd, pre_frame) if pre_frame is not None else None
        preview_rect = None
        if cmd.verb in ELEMENT_REF_VERBS and isinstance(cmd.args.get("element"), dict):
            el = cmd.args["element"]
            preview_rect = {
                "x": int(el["x"]),
                "y": int(el["y"]),
                "w": max(24, int(el["w"])),
                "h": max(24, int(el["h"])),
            }
        elif cmd.verb in COORD_VERBS:
            x = cmd.args.get("x", cmd.args.get("x1"))
            y = cmd.args.get("y", cmd.args.get("y1"))
            if x is not None and y is not None:
                preview_rect = {"x": max(0, int(x) - 26), "y": max(0, int(y) - 26), "w": 52, "h": 52}
        if preview_rect is not None:
            if pre_frame is not None:
                preview_rect["frame_w"] = int(pre_frame.width)
                preview_rect["frame_h"] = int(pre_frame.height)
            await s.emit("ink.draw", shape="rect", params=preview_rect, color="#dc2626", ttl_ms=15000)
        await s.label("Waiting for you")
        try:
            approved = await s.request(
                key,
                "confirm.request",
                60,
                confirm_id=key,
                cmd_id=s.cmd_id,
                summary=describe_command(cmd) + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
                countdown_s=60,
            )
        finally:
            if preview_rect is not None:
                await s.emit("ink.draw", shape="clear", params={})
        await s.label("Working")
        if approved is not True:
            return False
        if key in self._used_confirm_ids:
            self.last_invalidation_reason = "重复授权令牌已被拒绝"
            return False
        self._used_confirm_ids.add(key)

        # NOCA Control #4 (Exact-Call Approval Lock): verify that neither the foreground
        # window nor the target visual region drifted while waiting for human approval.
        drift_reason: str | None = None
        if cmd.verb != "open":
            live_fg = _live_fg_window(s)
            drift_reason = window_drifted(pre_fg, live_fg)
        if drift_reason is None and pre_frame is not None and point is not None:
            latest = s.ring.newest()
            if latest is not None and latest is not pre_frame:
                diff = patch_mean_diff(pre_frame, latest, point, cmd, radius=12)
                if diff is not None and diff >= 12.0:
                    drift_reason = f"目标点击区域画面已变化（像素差 {diff:.1f}）"
        if drift_reason is not None:
            self.last_invalidation_reason = drift_reason
            await s.emit(
                "say",
                text=f"安全校验：等待确认期间窗口或画面已变化（{drift_reason}），为防止误点已自动作废本次授权。",
            )
            return False
        return True

    async def finalize(self, cmd, v):
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        result = await super().finalize(cmd, v)
        if result.action == "deny" and self.last_invalidation_reason:
            result.reason = f"approval_invalidated: {self.last_invalidation_reason}"
        return result


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = ("The Demo model is scripted and runs in dry-run only. "
               "Switch to Dry-run, or pick a real model for Background or Drive.")

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    def __init__(self, session, scripted=False):
        live_host = bool(getattr(session, "host_exec", False)) and session.mode in ("drive", "background")
        backend = make_input_backend(live=True) if live_host else DryRunBackend()
        super().__init__(backend, session.clock, live=live_host)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted

    async def _emit_guide_ink(self, cmd):
        s = self.s
        color = str(cmd.args.get("color") or "#d97706")
        if cmd.verb == "circle":
            await s.emit("ink.draw", shape="circle", params=cmd.args, color=color, ttl_ms=8000)
        elif cmd.verb == "arrow":
            await s.emit("ink.draw", shape="arrow", params=cmd.args, color=color, ttl_ms=8000)
        elif cmd.verb == "highlight":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color=color, ttl_ms=8000)
        elif cmd.verb == "polyline":
            await s.emit("ink.draw", shape="polyline", params=cmd.args, color=color, ttl_ms=10000)
        elif cmd.verb == "label":
            await s.emit("ink.draw", shape="text", params=cmd.args, color=color, ttl_ms=10000)
        elif cmd.verb == "backdrop":
            await s.emit(
                "ink.draw",
                shape="backdrop",
                params={"on": bool(cmd.args.get("on", True))},
                color=str(cmd.args.get("color") or "rgba(15, 23, 42, 0.32)"),
                ttl_ms=15000 if cmd.args.get("on", True) else 0,
            )
        elif cmd.verb in ("point", "point_at") and "x" in cmd.args and "y" in cmd.args:
            await s.emit("ink.draw", shape="text", params=cmd.args, color=color, ttl_ms=8000)
        elif cmd.verb == "clear":
            await s.emit("ink.draw", shape="clear", params={})

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb in ("task", "note"):
            await s.publish_tasks()
        if s.local:
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit(
                "ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200
            )
        if s.mode == "guide" or cmd.verb in ("circle", "arrow", "highlight", "polyline", "label", "backdrop", "clear"):
            await self._emit_guide_ink(cmd)
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
            mouse_speed=getattr(s, "mouse_speed", "balanced"),
        )
        if getattr(frame, "width", 0) > 0 and getattr(frame, "height", 0) > 0:
            item["frame_w"] = int(frame.width)
            item["frame_h"] = int(frame.height)
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
        await s.label("Working")
        if getattr(s, "host_exec", False):
            import sys
            import time

            # Skydive-style InputGuard: verify stop flag & physical user input revision
            # right before sending any mutating OS input so an in-flight click never lands
            # after the user grabbed the mouse/keyboard.
            if cmd.verb in MUTATING and (
                getattr(s, "stopping", False)
                or getattr(s, "input_revision", 0) != getattr(s, "_active_input_revision", 0)
            ):
                return ExecResult(cmd, error="user_took_control: 用户已接管输入，在途动作已拦截")

            # Windows UIPI / UAC guard: detect Administrator-elevated foreground windows cleanly.
            if self.live and sys.platform == "win32" and cmd.verb in ("click", "double", "drag", "type", "press"):
                from ..act.win32 import is_foreground_elevated

                elevated, elev_title = is_foreground_elevated()
                if elevated:
                    notice = (
                        f"当前窗口「{elev_title}」以管理员权限运行，Windows 安全机制会拦截普通程序的键鼠输入；"
                        "请先切回普通窗口，或右键以「管理员身份运行」VoxPilot 后再操作。"
                    )
                    await s.emit("say", text=notice)
                    return ExecResult(cmd, error=f"elevated_window: {elev_title}")

            # Self-window exclusion guard (Skydive: "cannot control its own window"):
            # prevent misclicks/drags landing inside VoxPilot's own floating composer pill.
            if self.live and sys.platform == "win32" and cmd.verb in ("click", "double", "drag", "move") and frame is not None:
                from ..act.mapping import Mapping
                from ..act.win32 import is_point_in_self_window

                mapping = Mapping.for_frame(frame)
                pts: list[tuple[float, float]] = []
                if "x" in cmd.args and "y" in cmd.args and not cmd.args.get("rel"):
                    pts.append((float(cmd.args["x"]), float(cmd.args["y"])))
                if cmd.args.get("waypoints"):
                    pts.extend((float(wx), float(wy)) for wx, wy in cmd.args["waypoints"])
                else:
                    if "x1" in cmd.args and "y1" in cmd.args:
                        pts.append((float(cmd.args["x1"]), float(cmd.args["y1"])))
                    if "x2" in cmd.args and "y2" in cmd.args:
                        pts.append((float(cmd.args["x2"]), float(cmd.args["y2"])))
                for px, py in pts:
                    gx, gy = mapping.to_global(px, py)
                    if is_point_in_self_window(gx, gy):
                        return ExecResult(
                            cmd,
                            error="self_window_blocked: VoxPilot 不能操作自身悬浮条区域，已自动拦截防止误点",
                        )

            # Soft-sandbox App Cage: strictly confine OS input & app launches to the user-selected app.
            caged = (getattr(s, "allowed_app", "") or "").strip()
            if caged and cmd.verb in MUTATING:
                from ..instant import safe_open_url
                from ..safety.sandbox import (
                    CLEAN_BROWSER_ALIASES,
                    app_matches_cage,
                    is_browser_cage,
                )

                if cmd.verb == "open":
                    open_target = str(cmd.args.get("text") or cmd.args.get("name") or "").strip()
                    clean_browser_ok = is_browser_cage(caged) and open_target.lower() in CLEAN_BROWSER_ALIASES
                    url_ok = is_browser_cage(caged) and safe_open_url(open_target) is not None
                    if not url_ok and not clean_browser_ok and not app_matches_cage(caged, open_target):
                        notice = f"软沙箱已拦截：当前仅允许操作「{caged}」，已阻止打开「{open_target}」。"
                        await s.emit("say", text=notice)
                        return ExecResult(cmd, error=f"app_cage_blocked: open {open_target!r} outside {caged!r}")
                elif cmd.verb == "close":
                    close_target = str(cmd.args.get("text") or "").strip()
                    if close_target.lower() not in {"", "tab", "page", "window", "current", "页面", "网页", "标签", "标签页", "窗口", "当前", "当前窗口", "当前软件"}:
                        if not app_matches_cage(caged, close_target):
                            notice = f"软沙箱已拦截：当前仅允许操作「{caged}」，已阻止关闭「{close_target}」。"
                            await s.emit("say", text=notice)
                            return ExecResult(cmd, error=f"app_cage_blocked: close {close_target!r} outside {caged!r}")
                else:
                    active_app = None
                    if sys.platform == "win32":
                        from ..act.win32 import foreground_app_name

                        active_app = foreground_app_name()
                    if not active_app:
                        active_app = s.state.get("frontmost_app")
                    if active_app and not app_matches_cage(caged, active_app):
                        notice = (
                            f"软沙箱已拦截：当前前台窗口是「{active_app}」，"
                            f"专注锁笼仅允许操作「{caged}」，已暂停防止越界。"
                        )
                        await s.emit("say", text=notice)
                        return ExecResult(cmd, error=f"app_cage_blocked: foreground={active_app!r} allowed={caged!r}")

            # NOCA Control #2 (Observation-Bound Preflight): verify the foreground window
            # identity (and geometry for coordinate-targeted clicks/drags) still match the observed frame.
            if self.live and cmd.verb in MUTATING and cmd.verb not in {"open", "close"}:
                expected_fg = frame.meta.get("fg_window") if frame is not None else None
                drift = window_drifted(
                    expected_fg,
                    _live_fg_window(s),
                    check_geometry=cmd.verb in {"click", "double", "drag"},
                )
                if drift:
                    return ExecResult(cmd, error=f"observation_stale: 动作前环境校验拦截（{drift}），已重新看屏")

            # Local bundled desktop mode: notify UI (cursor overlay / timeline) and execute directly on OS.
            await s.emit("computer.commands", cmds=[item])
            if cmd.verb in ELEMENT_REF_VERBS:
                el = cmd.args.get("element") or {}
                cx = int(el.get("x", 0)) + int(el.get("w", 0)) // 2
                cy = int(el.get("y", 0)) + int(el.get("h", 0)) // 2
                if not self.live:
                    return ExecResult(cmd, posted_t=s.clock.now())
                from ..act import ax as _ax
                from ..act.mapping import Mapping

                mapping = Mapping.for_frame(frame) if frame is not None else None
                gx, gy = mapping.to_global(cx, cy) if mapping is not None else (float(cx), float(cy))
                chain = _ax.element_chain(gx, gy, depth=1)
                uia_ok = False
                if chain:
                    top_el = chain[0]
                    if cmd.verb == "el_press":
                        uia_ok = _ax.press(top_el)
                    elif cmd.verb == "el_type":
                        uia_ok = _ax.set_value(top_el, str(cmd.args.get("text", "")))
                    elif cmd.verb == "el_focus":
                        uia_ok = _ax.press(top_el)
                if uia_ok:
                    if cmd.verb in MUTATING:
                        s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
                    return ExecResult(cmd, posted_t=s.clock.now(), injected=True)
                if s.mode == "background":
                    return ExecResult(
                        cmd,
                        error="background_uia_unsupported: 该控件不支持无感后台操作，可切回「代操作」模式执行。",
                    )
                # Drive mode fallback: smoothly click (and type) at element centre.
                fallback_click = parse_line(f"click {cx} {cy}")
                if self.live and sys.platform == "win32":
                    from ..act.win32 import temporary_dock_click_through

                    with temporary_dock_click_through():
                        res = await super().execute(fallback_click, frame)
                else:
                    res = await super().execute(fallback_click, frame)
                if res.error is None and cmd.verb == "el_type":
                    from ..commands import quote as _q

                    res = await super().execute(parse_line(f"type {_q(str(cmd.args.get('text', '')))}"), frame)
                if res.error is None and cmd.verb in MUTATING:
                    s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
                return res
            if self.live:
                speed = getattr(s, "mouse_speed", "balanced")
                if speed == "deliberate":
                    import asyncio
                    await asyncio.sleep(0.35)
                elif speed == "balanced":
                    import asyncio
                    await asyncio.sleep(0.05)
                # Final millisecond fence check after mouse_speed delay.
                if cmd.verb in MUTATING and (
                    getattr(s, "stopping", False)
                    or getattr(s, "input_revision", 0) != getattr(s, "_active_input_revision", 0)
                ):
                    return ExecResult(cmd, error="user_took_control: 用户已接管输入，在途动作已拦截")
                if cmd.verb in MUTATING and cmd.verb not in {"open", "close"}:
                    expected_fg = frame.meta.get("fg_window") if frame is not None else None
                    drift = window_drifted(
                        expected_fg,
                        _live_fg_window(s),
                        check_geometry=cmd.verb in {"click", "double", "drag"},
                    )
                    if drift:
                        return ExecResult(cmd, error=f"observation_stale: 动作前环境校验拦截（{drift}），已重新看屏")
            if self.live and sys.platform == "win32" and cmd.verb in ("click", "double", "drag", "move", "scroll"):
                from ..act.win32 import temporary_dock_click_through

                with temporary_dock_click_through():
                    res = await super().execute(cmd, frame)
            else:
                res = await super().execute(cmd, frame)
            if res.error is None:
                if cmd.verb in MUTATING:
                    s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
                if cmd.verb == "scroll":
                    s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        if s.mode in ("background", "drive") and getattr(s, "mouse_speed", "balanced") == "deliberate":
            import asyncio
            await asyncio.sleep(0.35)
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not reply or reply.get("ok") is not True:
            return ExecResult(
                cmd, error=(reply or {}).get("error") or "no acknowledgement"
            )
        if cmd.verb in MUTATING:
            s.acted.append((s.clock.now(), cmd.verb, cmd.raw))
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        return ExecResult(cmd, posted_t=s.clock.now())


class SessionBrain(Brain):
    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    async def _dispatch(self, cmd, timing, frame, assessment=None):
        if cmd.verb == "point" or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            return await Brain._dispatch(self, cmd, timing, frame, assessment)
        s = self.executor.s
        if self.interrupted.is_set() or self.killswitch.stopped:
            if assessment:
                assessment.cancel()
            return
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        await s.emit("computer.safety.started", cmd_id=s.cmd_id)
        await super()._dispatch(cmd, timing, frame, assessment)
        timing.extra["cmd_id"] = s.cmd_id
        await self.report(timing)
        error = timing.extra.get("error")
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            hard_block_prefixes = (
                "user_took_control",
                "app_cage_blocked",
                "elevated_window",
                "dry_run_only",
                "guide_mode",
                "background_uia_unsupported",
            )
            err_str = str(error or "")
            is_hard_block = (
                timing.extra.get("verdict") == "deny"
                or not getattr(s, "host_exec", False)
                or err_str.startswith(hard_block_prefixes)
            )
            if err_str == "stale_target" or err_str.startswith("observation_stale"):
                self.interrupt("stale_target")
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 1.5 if getattr(s, "host_exec", False) else 5):
                    if not getattr(s, "host_exec", False):
                        self.killswitch.trigger("no fresh frame")
            elif err_str.startswith("reconciliation_required"):
                self.interrupt("command_error")
            elif is_hard_block:
                self.interrupt("command rejected")
                self.killswitch.trigger("command failed or denied")
            else:
                # Recoverable host_exec error: stop the rest of this turn's batch and let the planner adapt next turn.
                self.interrupt("command_error")

    async def report(self, timing):
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=timing.extra["cmd_id"],
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines):
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        table = self.elements.for_frame(frame.width, frame.height) if self.elements else None
        commands = [
            parse_line(line, width=frame.width, height=frame.height, elements=table)
            for line in lines
        ]
        if any(
            not isinstance(c, Command) or "\n" in line or "\r" in line
            for c, line in zip(commands, lines)
        ):
            raise ValueError("invalid command batch")
        self.task = "Direct commands"
        for i, cmd in enumerate(commands, 1):
            t = self.clock.now()
            await self._dispatch(
                cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame
            )
            if self.interrupted.is_set() or self.timings[-1].extra["verdict"] == "deny":
                break
        return self.confirmed
