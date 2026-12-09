"""One running app per data folder.

A second one would empty the upload cache of the first, and restoring a backup must not replace
databases that are open. The operating system releases the lock even after a crash.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

from people_analytics.settings import Settings


class DataInUseError(RuntimeError):
    """Another process works with this data folder."""


if sys.platform == "win32":
    import msvcrt

    def _lock(file: BinaryIO) -> None:
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(file: BinaryIO) -> None:
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(file: BinaryIO) -> None:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(file: BinaryIO) -> None:
        fcntl.flock(file, fcntl.LOCK_UN)


@contextmanager
def data_lock(settings: Settings) -> Iterator[None]:
    path = settings.lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as file:
        try:
            _lock(file)
        except OSError:
            raise DataInUseError(
                f"Застосунок уже запущено з текою даних {path.parent}. Спершу зупиніть його."
            ) from None
        try:
            yield
        finally:
            _unlock(file)
