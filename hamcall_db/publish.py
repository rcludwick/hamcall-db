"""Reading the last published JSON and replacing a set of published files together."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path


def load_previous(path: Path) -> dict[str, object] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def replace_together(folder: Path, contents: Mapping[str, bytes]) -> None:
    """Replace the files that differ, all of them or none.

    Everything is first written to a staging folder, so a full disk is found before any
    published file is touched. The files being replaced are kept there too, and put back
    if a later rename fails. (A power cut between two renames is the one gap left.)
    """
    changed = [name for name, data in contents.items() if _read(folder / name) != data]
    if not changed:
        return
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".staging-") as staging:
        new, old = Path(staging, "new"), Path(staging, "old")
        new.mkdir()
        old.mkdir()
        for name in changed:
            (new / name).write_bytes(contents[name])
            (new / name).chmod(0o644)
            if (folder / name).exists():
                os.link(folder / name, old / name)
        done: list[str] = []
        try:
            for name in changed:
                os.replace(new / name, folder / name)
                done.append(name)
        except BaseException:
            for name in done:
                if (old / name).exists():
                    os.replace(old / name, folder / name)
                else:
                    (folder / name).unlink()
            raise
