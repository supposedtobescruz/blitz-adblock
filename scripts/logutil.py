#!/usr/bin/env python3
"""Small shared logging helpers.

The launcher and its watcher append to ``build\\sync.log`` and
``build\\update-watch.log`` on every run. ``rotate_log`` keeps those files
bounded without ever raising into the caller: logging must not break a launch.
"""

from __future__ import annotations

import os

DEFAULT_MAX_BYTES = 1_000_000
DEFAULT_BACKUPS = 3


def rotate_log(
    path: str,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backups: int = DEFAULT_BACKUPS,
) -> bool:
    """Rotate ``path`` once it grew past ``max_bytes``.

    ``path`` becomes ``path.1``, older backups shift up (``.1`` -> ``.2`` ...)
    and the oldest beyond ``backups`` is dropped. Returns True when a rotation
    happened, False when the file was small, missing, ``backups`` is below 1
    or any OS error occurred (the error is swallowed on purpose).
    """
    if backups < 1 or max_bytes < 0:
        return False
    try:
        if os.path.getsize(path) <= max_bytes:
            return False

        oldest = "%s.%d" % (path, backups)
        if os.path.exists(oldest):
            os.remove(oldest)
        for index in range(backups, 1, -1):
            source = "%s.%d" % (path, index - 1)
            target = "%s.%d" % (path, index)
            if os.path.exists(source):
                os.replace(source, target)
        os.replace(path, "%s.1" % path)
        return True
    except OSError:
        return False
