"""Event-level recency and novelty weights (ADR 0013).

``event_weight = recency_factor(latest taken_at in the event) *
novelty_penalty(event)`` — recent events are drawn more often, an event shown
in one of the last ``novelty_batches`` batches is suppressed down to a small
floor (never zero: small libraries must survive), and very old events keep a
floor weight so nothing is starved forever. All constants are configurable.

Photos taken within ``fresh_window`` are *fresh*: a draw anchors its run at one
of them with ``fresh_share``'s probability, so a photo synced minutes ago shows
up promptly instead of waiting for its event's turn in the weighted draw. The
novelty floor is shallow (``0.1``, not a near-zero suppression) so an event
shown earlier the same day stays reachable -- a photo shown today must be able
to come back the same day.

The floor is what keeps the draw genuinely random. A half-life decays without
bound, so with the old hard floor of 0.01 the newest event outweighed an old
one a hundredfold and the draw degenerated: the same event won over and over,
which is how a frame ended up replaying the same run after every boot. At the
default 0.25 the newest event is only four times as likely as the oldest one —
recent events still come up more, but every event stays in reach.

Pure logic, no ``epiframe`` import.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

# an event's recency factor never drops below this, however old its photos are
RECENCY_FLOOR = 0.25
# a factor at or above this counts as "recent" and earns a longer run
RECENT_FACTOR = 0.5


@dataclass(frozen=True)
class Weights:
    """The tuning constants of the event draw."""

    recency_half_life: timedelta = timedelta(days=120)
    novelty_batches: int = 3
    # shallow on purpose: at 0.02 the suppression of a just-shown event was
    # near-absolute and a photo shown today could not come back today
    novelty_floor: float = 0.1
    recency_floor: float = RECENCY_FLOOR
    # a photo taken within the window is fresh and earns the draw with
    # fresh_share's probability, anchored at the photo itself
    fresh_window: timedelta = timedelta(days=7)
    fresh_share: float = 0.5

    def __post_init__(self) -> None:
        if self.recency_half_life <= timedelta(0):
            raise ValueError("recency_half_life must be positive")
        if self.novelty_batches < 0:
            raise ValueError("novelty_batches must not be negative")
        if not 0.0 < self.novelty_floor <= 1.0:
            raise ValueError("novelty_floor must be in (0, 1]")
        if not 0.0 < self.recency_floor <= 1.0:
            raise ValueError("recency_floor must be in (0, 1]")
        if self.fresh_window <= timedelta(0):
            raise ValueError("fresh_window must be positive")
        if not 0.0 <= self.fresh_share <= 1.0:
            raise ValueError("fresh_share must be in [0, 1]")

    def recency_factor(self, latest: datetime, now: datetime) -> float:
        """``floor + (1 - floor) * 0.5 ** (age / half_life)``.

        The floor is part of the curve, not a clip: it keeps the *shape* of the
        recency preference while bounding how far it can stretch, so the newest
        event is ``1 / floor`` times as likely as the oldest instead of a
        hundred times. ``latest`` in the future (a wrong camera clock, already
        clamped by the callers) weighs as fresh.
        """
        age = now - latest
        if age <= timedelta(0):
            return 1.0
        decayed = 0.5 ** (age.total_seconds() / self.recency_half_life.total_seconds())
        return self.recency_floor + (1.0 - self.recency_floor) * decayed

    def is_recent(self, factor: float) -> bool:
        """Whether an event with this recency factor counts as a recent one."""
        return factor >= RECENT_FACTOR

    def is_fresh(self, created: datetime, now: datetime) -> bool:
        """Whether a photo taken at ``created`` is new enough for the fresh draw.

        A photo taken in the future (a wrong camera clock) counts as fresh, the
        same way :meth:`recency_factor` counts it as fresh.
        """
        return now - created <= self.fresh_window

    def novelty_factor(self, event: str, recent_events: Sequence[str]) -> float:
        """The floor when ``event`` was drawn in one of the last batches, else 1."""
        if event in recent_events[: self.novelty_batches]:
            return self.novelty_floor
        return 1.0

    def event_weight(
        self, latest: datetime, event: str, recent_events: Sequence[str], now: datetime
    ) -> float:
        """The weight of drawing ``event`` next."""
        return self.recency_factor(latest, now) * self.novelty_factor(event, recent_events)
