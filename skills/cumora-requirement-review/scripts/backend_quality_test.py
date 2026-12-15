#!/usr/bin/env python3
"""Run the repository quality-test contract with Windows .cmd resolution.

The shared quality-test script invokes ``subprocess.run(["mvn", ...])``. On
Windows an installed Maven is usually ``mvn.cmd``; CreateProcess does not
resolve that extension when shell=False. This wrapper patches subprocess.run in
this process only, resolving PATH entries through shutil.which and routing
.cmd/.bat launchers through cmd.exe. The repository script and its contract
remain unchanged.

Usage:
    python backend_quality_test.py --repo <recircle-platform> -- \
        evidence --target-ref <sha> [--test-file <path>]
"""

from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path


def parse_args(argv: list[str]) -> tuple[Path, list[str]]:
    repo = Path.cwd()
    if "--" in argv:
        separator = argv.index("--")
        wrapper_args = argv[:separator]
        quality_args = argv[separator + 1 :]
    else:
        wrapper_args = []
        quality_args = argv
    index = 0
    while index < len(wrapper_args):
        item = wrapper_args[index]
        if item == "--repo" and index + 1 < len(wrapper_args):
            repo = Path(wrapper_args[index + 1])
            index += 2
        elif item.startswith("--repo="):
            repo = Path(item.split("=", 1)[1])
            index += 1
        else:
            raise SystemExit(f"unknown wrapper option: {item}")
    if not quality_args:
        raise SystemExit("missing quality-test arguments; use -- <fast|evidence> ...")
    return repo.resolve(), quality_args


def install_windows_resolver() -> None:
    if os.name != "nt":
        return
    original_run = subprocess.run

    def run_with_cmd_resolution(args, *pargs, **kwargs):
        if args and isinstance(args, (list, tuple)) and isinstance(args[0], str):
            resolved = shutil.which(args[0])
            if resolved and resolved.lower().endswith((".cmd", ".bat")):
                comspec = os.environ.get("COMSPEC", "cmd.exe")
                args = [comspec, "/d", "/s", "/c", resolved, *map(str, args[1:])]
        return original_run(args, *pargs, **kwargs)

    subprocess.run = run_with_cmd_resolution


def main(argv: list[str] | None = None) -> int:
    repo, quality_args = parse_args(list(sys.argv[1:] if argv is None else argv))
    script = repo / "scripts" / "quality-test"
    if not script.is_file():
        print(f"quality-test script not found: {script}", file=sys.stderr)
        return 2
    install_windows_resolver()
    sys.argv = [str(script), *quality_args]
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
