"""OS input injection, key mapping, input monitoring, and accessibility helpers."""
from __future__ import annotations

from .._win32 import OUR_TAG
from .ax import AXElement, element_chain, is_trusted, press
from .backend import live_backend, make_input_backend
from .events import HeldState, OSEvent, plan_events, release_all
from .executor import ExecResult, Executor
from .interrupt import UserInputMonitor
from .keys import (
    KEY_CODES,
    MODIFIER_FLAGS,
    MODIFIERS,
    WIN_EXTENDED_VKS,
    WIN_VK_CODES,
    flags_for,
    is_win_extended,
    normalize_key,
    parse_combo,
    win_vk_for,
)
from .mapping import Mapping
from .quartz import DryRunBackend
from .win32 import Win32Backend, WindowsBackend

get_backend = make_input_backend

__all__ = [
    "AXElement",
    "DryRunBackend",
    "ExecResult",
    "Executor",
    "HeldState",
    "KEY_CODES",
    "MODIFIERS",
    "MODIFIER_FLAGS",
    "Mapping",
    "OSEvent",
    "OUR_TAG",
    "UserInputMonitor",
    "WIN_EXTENDED_VKS",
    "WIN_VK_CODES",
    "Win32Backend",
    "WindowsBackend",
    "element_chain",
    "flags_for",
    "get_backend",
    "is_trusted",
    "is_win_extended",
    "live_backend",
    "make_input_backend",
    "normalize_key",
    "parse_combo",
    "plan_events",
    "press",
    "release_all",
    "win_vk_for",
]
