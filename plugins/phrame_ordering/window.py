"""The recent window behind prev/next (FR-8, ADR 0013).

The window holds the recent batches — each one an event plus its photo ids in
display order — and a cursor into them. ``next``/``previous`` walk the cursor
one photo at a time, deterministically, across batch boundaries; the window is
kept in the service process between photo changes (the photo change runs there,
engine patch ``0013-inprocess-update``), serialised to JSON in the process state:
it survives photo changes, and resets when the service restarts or reboots
(ADR 0018).

Pure logic, no ``epiframe`` import.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

DEFAULT_CAPACITY = 64


@dataclass(frozen=True)
class Batch:
    """One drawn run: an event and its photo ids in display order."""

    event: str
    photos: tuple[str, ...]

    @property
    def size(self) -> int:
        return len(self.photos)


@dataclass
class RecentWindow:
    """Recent batches plus a cursor; ``batch_index``/``photo_index`` are the
    cursor, ``(-1, -1)`` meaning "before the first photo"."""

    capacity: int = DEFAULT_CAPACITY
    batches: list[Batch] = field(default_factory=list)
    batch_index: int = -1
    photo_index: int = -1

    def __post_init__(self) -> None:
        if self.capacity < 1:
            raise ValueError("capacity must be positive")

    # ------------------------------------------------------------------ reading

    @property
    def total(self) -> int:
        """Photos kept in the window."""
        return sum(batch.size for batch in self.batches)

    def current(self) -> str | None:
        """The photo id at the cursor, ``None`` before the first photo."""
        if self.batch_index < 0:
            return None
        return self.batches[self.batch_index].photos[self.photo_index]

    # ----------------------------------------------------------------- writing

    def push_batch(self, batch: Batch) -> None:
        """Append a drawn batch and move the cursor to its first photo."""
        if not batch.photos:
            raise ValueError("An empty batch cannot be pushed")
        self.batches.append(batch)
        self.batch_index = len(self.batches) - 1
        self.photo_index = 0
        self._evict()

    def _evict(self) -> None:
        """Drop the oldest batches over the capacity, never the current one."""
        while self.total > self.capacity and self.batch_index > 0:
            self.batches.pop(0)
            self.batch_index -= 1

    def next(self) -> str | None:
        """Step the cursor one photo forward; ``None`` past the last batch."""
        if self.batch_index < 0:
            return None
        batch = self.batches[self.batch_index]
        if self.photo_index + 1 < batch.size:
            self.photo_index += 1
            return self.current()
        if self.batch_index + 1 < len(self.batches):
            self.batch_index += 1
            self.photo_index = 0
            return self.current()
        return None

    def previous(self) -> str | None:
        """Step the cursor one photo back; ``None`` before the first batch."""
        if self.batch_index < 0:
            return None
        if self.photo_index > 0:
            self.photo_index -= 1
            return self.current()
        if self.batch_index > 0:
            self.batch_index -= 1
            self.photo_index = self.batches[self.batch_index].size - 1
            return self.current()
        return None

    # ------------------------------------------------------------- persistence

    def to_json(self) -> str:
        return json.dumps(
            {
                "capacity": self.capacity,
                "batch": self.batch_index,
                "photo": self.photo_index,
                "batches": [[batch.event, list(batch.photos)] for batch in self.batches],
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, text: str, fallback_capacity: int = DEFAULT_CAPACITY) -> RecentWindow:
        """Rebuild a window; a corrupt or oversized state falls back to empty."""
        try:
            data = json.loads(text)
            batches = []
            for item in data["batches"]:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    raise ValueError("a batch must be [event, [photo ids]]")
                batches.append(
                    Batch(event=str(item[0]), photos=tuple(str(photo) for photo in item[1]))
                )
            window = cls(
                capacity=int(data.get("capacity") or fallback_capacity),
                batches=[batch for batch in batches if batch.photos],
            )
            window.batch_index = int(data.get("batch", -1))
            window.photo_index = int(data.get("photo", -1))
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            return cls(capacity=fallback_capacity)
        if window.batch_index < -1 or window.batch_index >= len(window.batches):
            window.batch_index, window.photo_index = -1, -1
        elif window.batch_index == -1:
            window.photo_index = -1
        elif not 0 <= window.photo_index < window.batches[window.batch_index].size:
            window.photo_index = window.batches[window.batch_index].size - 1
        return window
