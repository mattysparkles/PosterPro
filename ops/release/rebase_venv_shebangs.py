#!/usr/bin/env python3
"""Rebase Python virtualenv console-script shebangs after copying a release."""
from __future__ import annotations

import pathlib
import sys


def rebase(source_venv: pathlib.Path, target_venv: pathlib.Path) -> int:
    old = str(source_venv.resolve()).encode()
    new = str(target_venv.resolve()).encode()
    changed = 0
    for path in (target_venv / "bin").iterdir():
        if not path.is_file() or path.is_symlink():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        first_line = data.splitlines()[0] if data else b""
        if first_line.startswith(b"#!") and old in first_line:
            path.write_bytes(data.replace(old, new, 1))
            changed += 1
    return changed


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: rebase_venv_shebangs.py SOURCE_VENV TARGET_VENV")
    rebase(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
