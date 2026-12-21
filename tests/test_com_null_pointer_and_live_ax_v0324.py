"""Offline regression tests for VoxPilot v0.3.24:
1. NULL COM pointer safety across Windows UIA (comtypes returns NULL POINTER(...) where
   `ptr is None` is False, `bool(ptr)` is False, and property access raises
   `ValueError: NULL COM pointer access`).
2. Resolver.find() fail-soft fallback to ProviderGrounder even if ax_query raises.
3. Windows UIA AXEdit / Chinese target matching ("地址栏" / "上方地址栏" -> Edge "地址和搜索栏").
4. Session._host_ax_elements_for_live() never leaks UIA/COM errors to LiveAgent.
"""
from __future__ import annotations

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image

from freefall.act import ax
from freefall.config import Config
from freefall.live.resolve import Resolver, match_ax
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame


class NullComPointer:
    """Exact replica of a comtypes NULL POINTER(IUIAutomationElement):
    `is None` is False, `bool(self)` is False, and ANY attribute access raises
    `ValueError: NULL COM pointer access`.
    """

    def __bool__(self) -> bool:
        return False

    def __getattr__(self, name: str):
        raise ValueError("NULL COM pointer access")


class FakeUiaNode:
    def __init__(self, control_type: int, name: str, rect: tuple[int, int, int, int], children=None, pattern=None):
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentBoundingRectangle = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
        self.CurrentIsOffscreen = False
        self.CurrentIsPassword = False
        self.CurrentIsEnabled = True
        self._children = list(children or [])
        self._pattern = pattern if pattern is not None else NullComPointer()

    def GetCurrentPattern(self, _pid: int):
        return self._pattern


class FakeWalker:
    """Mimics comtypes IUIAutomationTreeWalker: returns NullComPointer at end of children/siblings!"""

    def __init__(self, tree: dict[int, list[FakeUiaNode]]):
        self._tree = tree

    def GetFirstChildElement(self, node):
        kids = self._tree.get(id(node), [])
        return kids[0] if kids else NullComPointer()

    def GetNextSiblingElement(self, node):
        for kids in self._tree.values():
            for idx, k in enumerate(kids):
                if k is node:
                    return kids[idx + 1] if idx + 1 < len(kids) else NullComPointer()
        return NullComPointer()

    def GetParentElement(self, node):
        return NullComPointer()


def _make_frame() -> Frame:
    buf = BytesIO()
    Image.new("RGB", (1280, 720), (255, 255, 255)).save(buf, format="JPEG")
    return Frame(
        seq=1,
        t=1.0,
        jpeg=buf.getvalue(),
        width=1280,
        height=720,
        display=DisplayGeometry(display_id=1, x=0, y=0, width_pt=1280, height_pt=720, scale=1.0),
    )


def test_foreground_elements_handles_comtypes_null_com_pointers_without_crashing():
    """Exact reproduction of the Windows crash where GetNextSiblingElement returns a NULL
    COM pointer (`is not None`, `bool() == False`), previously crashing `_read_uia_rect` with
    `ValueError: NULL COM pointer access`."""
    addr_bar = FakeUiaNode(50004, "地址和搜索栏", (200, 40, 900, 76))
    btn = FakeUiaNode(50000, "刷新", (90, 40, 126, 76))
    root = FakeUiaNode(50032, "Microsoft Edge", (0, 0, 1280, 720), children=[btn, addr_bar])
    walker = FakeWalker({id(root): [btn, addr_bar]})
    client = SimpleNamespace(
        GetFocusedElement=lambda: root,
        ControlViewWalker=walker,
    )

    els, pwds = ax.foreground_elements(1280, 720, client=client)
    assert pwds == []
    titles = [e.get("title") for e in els]
    assert "地址和搜索栏" in titles
    assert "刷新" in titles
    addr_item = next(e for e in els if e.get("title") == "地址和搜索栏")
    assert addr_item["role"] == "AXEdit"


def test_ax_helpers_survive_null_com_client_walker_root_and_element():
    null = NullComPointer()
    assert ax._is_null_com(None) is True
    assert ax._is_null_com(null) is True
    assert ax._read_uia_rect(null) == (0.0, 0.0, 0.0, 0.0)
    assert ax._read_uia_value(null) == ""
    assert ax._describe_uia(null).title == ""
    assert ax._press_uia(ax.AXElement(ref=null)) is False
    assert ax._set_value_uia(ax.AXElement(ref=null), "bilibili.com") is False
    assert ax.foreground_elements(1280, 720, client=null) == ([], [])

    broken_walker_client = SimpleNamespace(
        GetFocusedElement=lambda: FakeUiaNode(50032, "Edge", (0, 0, 1280, 720)),
        ControlViewWalker=null,
    )
    assert ax.foreground_elements(1280, 720, client=broken_walker_client) == ([], [])
    assert ax._element_chain_uia(100, 100, client=null) == []


def test_match_ax_matches_chinese_address_bar_on_windows_edge():
    cands = [
        {"n": 1, "role": "AXButton", "title": "刷新", "x": 90, "y": 40, "w": 36, "h": 36},
        {"n": 2, "role": "AXEdit", "title": "地址和搜索栏", "x": 200, "y": 40, "w": 700, "h": 36},
        {"n": 3, "role": "AXEdit", "title": "页面搜索框", "x": 450, "y": 300, "w": 300, "h": 40},
    ]
    hit1 = match_ax("地址栏", cands)
    assert hit1 is not None and hit1[0]["title"] == "地址和搜索栏"

    hit2 = match_ax("上方地址栏", cands)
    assert hit2 is not None and hit2[0]["title"] == "地址和搜索栏"

    hit3 = match_ax("刷新按钮", cands)
    assert hit3 is not None and hit3[0]["title"] == "刷新"


def test_resolver_falls_back_to_grounder_when_ax_query_raises_null_com_error():
    frame = _make_frame()

    async def crashing_ax():
        raise ValueError("NULL COM pointer access")

    class FakeGrounder:
        name = "openai:gpt-6.1-terra"

        async def locate(self, target: str, _frame: Frame):
            assert "地址栏" in target
            return (550, 58)

    resolver = Resolver(ax_query=crashing_ax, grounder=FakeGrounder(), frame=lambda: frame)
    found = asyncio.run(resolver.find("地址栏"))
    assert found is not None
    assert (found.x, found.y) == (550, 58)
    assert found.via == "grounder:openai:gpt-6.1-terra"


def test_session_host_ax_elements_for_live_fails_soft_on_com_error(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, provider="openai:gpt-6.1-terra")
    sess = Session(cfg, host_exec=True)
    sess.ring.push(_make_frame())

    def _boom(*_a, **_kw):
        raise ValueError("NULL COM pointer access")

    monkeypatch.setattr("freefall.act.ax.foreground_elements", _boom)
    res = asyncio.run(sess._host_ax_elements_for_live())
    assert res is None
