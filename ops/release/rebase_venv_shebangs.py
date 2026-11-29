#!/usr/bin/env python3
"""Rebase Python virtualenv console-script shebangs after copying a release."""
from __future__ import annotations

import pathlib
import re
import sys


def rebase(source_venv: pathlib.Path, target_venv: pathlib.Path) -> int:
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
        # A previously promoted venv may already carry a shebang that points
        # through an older candidate path. Rebase any PosterPro release venv
        # interpreter path, not only the immediate copy source.
        match = re.match(rb"^#!.*?/backend-venv/bin/python(?P<version>(?:\d+(?:\.\d+)*)?)$", first_line)
        if match:
            replacement = b"#!" + new + b"/bin/python" + match.group("version")
            path.write_bytes(replacement + data[len(first_line):])
            changed += 1
    return changed


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: rebase_venv_shebangs.py SOURCE_VENV TARGET_VENV")
    rebase(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
