"""Provider and decider egress allowlist (ported from upstream Freefall #957).

An MCP or session caller may request a specific provider, decider, or Live
provider. Since that choice determines where screen frames and microphone audio
are sent, the Brain checks every caller-chosen spec against the user's own
configuration:

- the spec the Brain itself is configured with (`provider`, `decider`,
  `live_provider`);
- explicit entries in `allowed_providers` / `allowed_deciders` (from user
  config or environment only — untrusted repo-local configs cannot add any);
- strictly local / offline backends that never leave this machine (`fake`,
  `local`, `heuristic`, `none`, or loopback self-hosted servers).

Anything else raises ValueError and is never silently substituted.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from ..config import Config, _is_loopback, split_spec

OFFLINE_DECIDERS = frozenset({"local", "heuristic", "none", "fake"})
OFFLINE_PROVIDERS = frozenset({"fake"})
SELF_HOSTED = frozenset({"openai-compatible", "ollama", "lmstudio", "vllm", "nemotron"})


def _loopback_server(cfg: Config, vendor: str) -> bool:
    try:
        url = cfg.base_url(vendor)
    except ValueError:
        return False
    if not url and vendor == "nemotron":
        url = "http://127.0.0.1:8000/v1"
    return _is_loopback(urlsplit(url).hostname)


def is_local(kind: str, spec: str, cfg: Config) -> bool:
    """True when `spec` keeps all screen frames and audio strictly on this machine."""
    vendor, rest = split_spec(spec)
    if kind == "decider":
        if vendor in OFFLINE_DECIDERS:
            return True
        if vendor == "structured":
            return bool(rest) and is_local("provider", rest, cfg)
        return vendor in SELF_HOSTED and _loopback_server(cfg, vendor)
    if vendor in OFFLINE_PROVIDERS:
        return True
    return vendor in SELF_HOSTED and _loopback_server(cfg, vendor)


def _same(spec: str, allowed: str) -> bool:
    if allowed.strip() == "*":
        return True
    vendor, rest = split_spec(spec)
    a_vendor, a_rest = split_spec(allowed)
    if not a_vendor or vendor != a_vendor:
        return False
    return not a_rest or rest == a_rest


def configured(kind: str, cfg: Config) -> list[str]:
    """Return all user-approved specs for `kind`: provider, decider, or live provider."""
    if kind == "decider":
        return [cfg.decider, *getattr(cfg, "allowed_deciders", ())]
    if kind == "live provider":
        live = getattr(cfg, "live_provider", "") or ""
        return [live, cfg.provider, *getattr(cfg, "allowed_providers", ())]
    return [cfg.provider, *getattr(cfg, "allowed_providers", ())]


def check(kind: str, spec: object, cfg: Config) -> str:
    """Return stripped `spec` if allowed by user config or strictly local, else raise ValueError."""
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 256:
        raise ValueError(f"invalid {kind}")
    spec = spec.strip()
    allowed = [s for s in configured(kind, cfg) if isinstance(s, str) and s.strip()]
    if any(_same(spec, a) for a in allowed) or is_local(kind, spec, cfg):
        return spec
    setting = "allowed_deciders" if kind == "decider" else "allowed_providers"
    raise ValueError(
        f"{kind} {spec!r} is not allowed: only configured targets ({', '.join(repr(a) for a in allowed)}) "
        f"or strictly local backends may receive frames (add others to {setting} in user config)"
    )
