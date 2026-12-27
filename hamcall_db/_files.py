"""Replace two files that belong together, so that nobody ever finds one new and one old.

The commands that rebuild tables in the repo (``build_us_locations.py`` and
``build_park_grids.py``) share this.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from pathlib import Path

__all__ = ["replace_both"]


def replace_both(new: Sequence[tuple[Path, Path]], spare_dir: Path) -> None:
    """Move two new files over their targets, given as (new file, target). Both, or neither.

    When the second can't be moved, the first target gets its old content back, from a copy
    kept in ``spare_dir``. All the files are on one disk, so each move is a single step.
    """
    (first, first_target), (second, second_target) = new
    old = None
    if first_target.exists():
        old = spare_dir / f"old-{first_target.name}"
        shutil.copy2(first_target, old)
    os.replace(first, first_target)
    try:
        os.replace(second, second_target)
    except BaseException:  # Ctrl-C too
        if old:
            os.replace(old, first_target)
        else:
            first_target.unlink()
        raise
