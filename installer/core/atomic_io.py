"""Atomic file write helpers (same-filesystem temp file + flush/fsync + os.replace)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_bytes(target: str | Path, data: bytes) -> None:
    """Atomically write bytes to `target` without risking partial/truncated writes.

    Writes to a temporary file in the same parent directory, flushes and fsyncs,
    closes the descriptor, and atomically replaces `target` via `os.replace()`.
    On any failure, removes the temporary file and leaves any existing `target` intact.
    """
    dst = Path(target)
    dst.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst.name}.",
        suffix=".tmp",
        dir=str(dst.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                # Some virtual/network filesystems do not support fsync
                pass
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(target: str | Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write UTF-8 (or specified encoding) text to `target`."""
    atomic_write_bytes(target, text.encode(encoding))
