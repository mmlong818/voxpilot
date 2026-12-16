"""Standalone PyInstaller entrypoint for the bundled VoxPilot Brain executable.

Built into `voxpilot-brain.exe` during Windows Release packaging so non-technical
users do not need Python, pip, or any terminal setup on their machine.
"""
from __future__ import annotations

import importlib.abc
import importlib.machinery
import os
import sys
from pathlib import Path


def _configure_stdio() -> None:
    os.environ.setdefault("PYTHONUTF8", "1")
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class _AppSrcFinder(importlib.abc.MetaPathFinder):
    """Serve `freefall.*` modules from unpacked `app_src/` ahead of PyInstaller's frozen importer."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def find_spec(self, fullname: str, path=None, target=None):
        if fullname != "freefall" and not fullname.startswith("freefall."):
            return None
        if path is not None:
            search_path = list(path)
        else:
            parts = fullname.split(".")[:-1]
            search_path = [str(self._root.joinpath(*parts))] if parts else [str(self._root)]
        return importlib.machinery.PathFinder.find_spec(fullname, search_path, target)


def _configure_delta_src_path() -> None:
    """Prefer unpacked `app_src/` beside the executable so incremental delta updates
    of Python modules take effect immediately without rebuilding the 24 MB runtime."""
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    app_src = base / "app_src"
    if (app_src / "freefall").is_dir():
        s = str(app_src)
        if s not in sys.path:
            sys.path.insert(0, s)
        if not any(isinstance(f, _AppSrcFinder) for f in sys.meta_path):
            sys.meta_path.insert(0, _AppSrcFinder(app_src))


def main() -> int:
    _configure_stdio()
    _configure_delta_src_path()
    from freefall.cli import main as cli_main

    return int(cli_main())


if __name__ == "__main__":
    raise SystemExit(main())
