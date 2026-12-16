"""Build file-level update manifest & incremental delta zip for VoxPilot Windows releases.

Given the compiled Windows application directory layout:
  - <app_exe>  (e.g. desktop/src-tauri/target/release/VoxPilot.exe -> installed as VoxPilot.exe)
  - <resources_dir> (e.g. desktop/src-tauri/resources -> installed as resources/...)

Outputs in <out_dir>:
  1. `update-manifest.json`: SHA-256 + size for every installed file
  2. `VoxPilot_delta_from_<prev_version>_to_<version>.zip` (when `--prev-manifest` is given
     and the resulting zip saves bandwidth compared to the full installer):
       - `delta-meta.json`: { from_version, to_version, files: { rel_path: sha256 }, removed: [...] }
       - `files/<rel_path>`: only added or modified files
"""
from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def collect_app_files(app_exe: Path, resources_dir: Path) -> dict[str, Path]:
    """Map installed relative POSIX paths -> local source Path."""
    mapping: dict[str, Path] = {}
    if app_exe.is_file():
        mapping[app_exe.name] = app_exe
    if resources_dir.is_dir():
        for p in sorted(resources_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = "resources/" + p.relative_to(resources_dir).as_posix()
            # Skip Python bytecode caches so manifests stay deterministic.
            if "/__pycache__/" in f"/{rel}/" or rel.endswith(".pyc"):
                continue
            mapping[rel] = p
    return mapping


def build_manifest(version: str, files: dict[str, Path]) -> dict[str, Any]:
    entries: dict[str, dict[str, Any]] = {}
    for rel in sorted(files):
        p = files[rel]
        entries[rel] = {
            "sha256": sha256_file(p),
            "size": p.stat().st_size,
        }
    return {
        "schema": 1,
        "version": version.lstrip("vV"),
        "files": entries,
    }


def build_delta_zip(
    prev_manifest: dict[str, Any],
    curr_manifest: dict[str, Any],
    curr_files: dict[str, Path],
    out_dir: Path,
) -> Path | None:
    prev_ver = str(prev_manifest.get("version") or "").lstrip("vV")
    curr_ver = str(curr_manifest.get("version") or "").lstrip("vV")
    if not prev_ver or not curr_ver or prev_ver == curr_ver:
        return None

    prev_entries: dict[str, dict[str, Any]] = prev_manifest.get("files") or {}
    curr_entries: dict[str, dict[str, Any]] = curr_manifest.get("files") or {}

    changed: dict[str, str] = {}
    for rel, meta in curr_entries.items():
        old = prev_entries.get(rel)
        if old is None or old.get("sha256") != meta["sha256"]:
            changed[rel] = meta["sha256"]

    removed = sorted(rel for rel in prev_entries if rel not in curr_entries)

    delta_name = f"VoxPilot_delta_from_{prev_ver}_to_{curr_ver}.zip"
    delta_path = out_dir / delta_name
    meta_payload = {
        "from_version": prev_ver,
        "to_version": curr_ver,
        "files": dict(sorted(changed.items())),
        "removed": removed,
    }

    with zipfile.ZipFile(delta_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("delta-meta.json", json.dumps(meta_payload, ensure_ascii=False, indent=2))
        for rel in sorted(changed):
            zf.write(curr_files[rel], arcname=f"files/{rel}")

    return delta_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--app-exe", required=True)
    parser.add_argument("--resources-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--prev-manifest", default="")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = collect_app_files(Path(args.app_exe), Path(args.resources_dir))
    manifest = build_manifest(args.version, files)
    manifest_path = out_dir / "update-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {manifest_path} ({len(manifest['files'])} files)")

    if args.prev_manifest and Path(args.prev_manifest).is_file():
        prev = json.loads(Path(args.prev_manifest).read_text(encoding="utf-8-sig"))
        delta_path = build_delta_zip(prev, manifest, files, out_dir)
        if delta_path is not None:
            size_mb = delta_path.stat().st_size / (1024 * 1024)
            print(f"Wrote incremental delta: {delta_path.name} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
