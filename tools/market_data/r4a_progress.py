"""Coarse progress journal for bounded R4A replay profiling."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any


class DurableProgressJournal:
    """Append sparse JSONL checkpoints and sync each checkpoint to disk."""

    def __init__(
        self,
        path: Path,
        *,
        every_steps: int = 1024,
        every_seconds: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if every_steps < 1 or every_seconds <= 0:
            raise ValueError("progress intervals must be positive")
        self._path = path
        self._every_steps = every_steps
        self._every_seconds = every_seconds
        self._clock = clock
        self._stream = path.open("x", encoding="utf-8", newline="\n")
        self._last_steps = -1
        self._last_time = clock()
        self._sequence = 0

    @property
    def path(self) -> Path:
        return self._path

    def append(self, sample: dict[str, Any], *, force: bool = False) -> bool:
        """Persist a sample when a coarse step or elapsed-time interval expires."""
        now = self._clock()
        steps = sample.get("raw_step_count")
        if type(steps) is not int or steps < 0:
            raise ValueError("progress sample requires a nonnegative raw_step_count")
        due = (
            force
            or self._last_steps < 0
            or steps - self._last_steps >= self._every_steps
            or now - self._last_time >= self._every_seconds
        )
        if not due:
            return False
        payload = dict(sample)
        payload["journal_sequence"] = self._sequence
        payload["checkpoint_monotonic_seconds"] = now
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self._stream.write(encoded + "\n")
        self._stream.flush()
        os.fsync(self._stream.fileno())
        self._last_steps = steps
        self._last_time = now
        self._sequence += 1
        return True

    def close(self) -> None:
        if not self._stream.closed:
            self._stream.flush()
            os.fsync(self._stream.fileno())
            self._stream.close()

    def __enter__(self) -> DurableProgressJournal:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
