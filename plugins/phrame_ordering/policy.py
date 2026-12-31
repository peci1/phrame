"""The event-batch ordering policy (ADR 0013, FR-7/FR-8).

The default selection mode: runs of 5-10 photos from one event, chronological
within the run; the next event is drawn with recency weighting and novelty
suppression at event granularity; a per-event cursor makes a return visit show
different photos; prev/next walk the recent window deterministically.

A photo taken within the fresh window (``weights.fresh_window``, a week by
default) is *fresh*: with ``weights.fresh_share``'s probability a draw anchors
its run at a fresh photo, so a newly added photo shows up promptly instead of
waiting for its event's turn in the weighted draw (ADR 0013).

The policy is pure logic over the engine's :class:`~epiframe.photos.model.Photo`
values; the engine's ``0008-ordering-hook`` change (on the fork's ``phrame``
branch) feeds it the selection and asks it for the next/previous photo, and
:meth:`EventBatchPolicy.state` is kept between runs in the service process
(the photo change runs there, engine patch ``0013-inprocess-update``, ADR
0018) — no SD-card write and no RAM file.

Drive photo ids are opaque, so the engine records each Drive photo's folder
path while it lists (a commit on the fork's ``phrame`` branch) and the event
is derived from that path; a photo whose duplicate in another source carries
an event inherits it. SMB and local photos group by their real folder
structure.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from epiframe.photos.model import Photo

from ..phrame_common.event import EventRules, derive_event
from ..phrame_common.roots import root_of
from .weights import Weights
from .window import Batch, RecentWindow


@dataclass
class PolicyConfig:
    """Everything the policy tunes (mirrors the plugin's ``config.cfg``)."""

    # the run length depends on how long a photo stays on screen: a short cycle
    # can carry a longer run from one event, a long one only a short taste of it
    cycle: timedelta = timedelta(seconds=300)  # the engine's slide_interval
    cycle_fast: timedelta = timedelta(seconds=15)
    batch_fast: int = 5  # photos per event run when the cycle is cycle_fast or less
    batch_slow: int = 3  # ... and when it is longer
    batch_swing: int = 2  # the run length varies within +/- this
    recent_bonus: int = 2  # a recent event's run is this much longer
    window_capacity: int = 64
    rules: EventRules = field(default_factory=EventRules)
    weights: Weights = field(default_factory=Weights)
    # the engine's local folders, by source name (engine patch 0025): a local
    # photo's id is its full path, so the folders above a source's root would
    # otherwise be mistaken for event folders
    local_roots: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.cycle_fast <= timedelta(0):
            raise ValueError("cycle_fast must be positive")
        if min(self.batch_fast, self.batch_slow) < 1:
            raise ValueError("batch_fast and batch_slow must be positive")
        if self.batch_swing < 0:
            raise ValueError("batch_swing must not be negative")
        if self.recent_bonus < 0:
            raise ValueError("recent_bonus must not be negative")
        if self.window_capacity < 1:
            raise ValueError("window_capacity must be positive")

    def base_length(self, recent: bool) -> int:
        """The un-jittered run length of an event: the photos the slide interval
        can carry — ``batch_fast`` when a photo stays on screen for no longer
        than ``cycle_fast``, ``batch_slow`` when it stays longer — plus
        ``recent_bonus`` for a recent event, whose photos are worth lingering on
        a little longer at any interval."""
        base = self.batch_fast if self.cycle <= self.cycle_fast else self.batch_slow
        return base + self.recent_bonus if recent else base


def event_of(photo: Photo, rules: EventRules, local_roots: Mapping[str, str]) -> str:
    """The event ``photo`` belongs to: the indexed name, or the folder's.

    The event comes from the indexed ``photos.event`` column (filled at sync by
    the ``sync_events`` hook); a photo without one -- an older index that has
    not been re-synced yet -- is derived from its path the same way
    (:func:`derive_event`), so the two always agree. A photo with no event -- at
    the folder's root, or a remote id -- has the empty name, and that empty name
    is a name like any other: the plugin groups under it and the owner can hide
    it from the Sources tab.

    Each source is derived against *its own* folder, so a photo of a second
    local folder (an SMB share, a second card) keeps the event its own tree
    gives it instead of losing it under the primary folder's root.
    """
    if photo.event is not None:
        return photo.event
    return derive_event(photo.id, rules, root_of(local_roots, photo.source)) or ""


def group_by_event(
    candidates: Iterable[Photo], rules: EventRules, local_roots: Mapping[str, str]
) -> tuple[dict[str, list[Photo]], dict[str, Photo]]:
    """Group ``candidates`` by event (:func:`event_of`) and index them by id.

    A photo with no event groups under the empty key, not a made-up
    ``(source, folder)`` bucket. Within an event the photos are chronological;
    ids break ties deterministically.

    Shared by :meth:`EventBatchPolicy.set_candidates` and the plugin's
    cross-change grouping cache, so a cached grouping and a fresh one always
    agree.
    """
    groups: dict[str, list[Photo]] = {}
    by_id: dict[str, Photo] = {}
    for photo in candidates:
        groups.setdefault(event_of(photo, rules, local_roots), []).append(photo)
        by_id[photo.id] = photo
    for photos in groups.values():
        photos.sort(key=lambda photo: (photo.created, photo.id))
    return groups, by_id


class EventBatchPolicy:
    """Draws event batches and walks them with prev/next.

    ``rng`` and ``now`` are injectable so tests are deterministic; the engine
    runs with the defaults.
    """

    def __init__(
        self,
        config: PolicyConfig,
        *,
        rng: random.Random | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self._rng = rng or random.Random()
        self._now = now or datetime.now
        self.window = RecentWindow(capacity=config.window_capacity)
        self._cursors: dict[str, int] = {}
        self._groups: dict[str, list[Photo]] = {}
        self._by_id: dict[str, Photo] = {}
        # "show only this event" (the phone's Sources tab), and where the walk
        # through it has got to; see set_focus()
        self._focus: str | None = None
        self._focus_position = 0

    # ---------------------------------------------------------------- candidates

    def set_candidates(self, candidates: Iterable[Photo]) -> None:
        """(Re)group the current selection by event; call after every sync.

        The grouping itself lives in :func:`group_by_event`, shared with the
        plugin's cross-change cache.
        """
        self._groups, self._by_id = group_by_event(
            candidates, self.config.rules, self.config.local_roots
        )

    def load_groups(self, groups: dict[str, list[Photo]], by_id: dict[str, Photo]) -> None:
        """Use an already-grouped selection (the plugin caches the grouping
        across photo changes -- rebuilding it costs seconds on a Zero W)."""
        self._groups = groups
        self._by_id = by_id

    def drop_events(self, events: Iterable[str]) -> int:
        """Take ``events`` out of the window and of the per-event cursors.

        Hiding an event has to stop it being drawn, and the recent window is the
        one place a hidden event could still come back from: its already-drawn
        run would be walked photo by photo, which is exactly what hiding it was
        meant to end. The cursor is clamped rather than reset, so the walk goes
        on where it still can.
        """
        wanted = frozenset(events)
        if not wanted:
            return 0
        kept = [batch for batch in self.window.batches if batch.event not in wanted]
        removed = len(self.window.batches) - len(kept)
        if not removed:
            return 0
        position = self.window.batch_index
        self.window.batches = kept
        self._cursors = {
            event: cursor for event, cursor in self._cursors.items() if event not in wanted
        }
        if not kept:
            self.window.batch_index = -1
            self.window.photo_index = -1
            return removed
        self.window.batch_index = min(position, len(kept) - 1)
        batch = kept[self.window.batch_index]
        self.window.photo_index = min(self.window.photo_index, batch.size - 1)
        return removed

    # -------------------------------------------------------------------- focus

    def set_focus(self, event: str | None) -> None:
        """Show only the photos of ``event``; ``None`` shows the whole library.

        The owner picked one event on the phone (the Sources tab) and the plugin
        serves it chronologically from its start until the event runs out, then
        reports ``None`` from :meth:`next` so the caller drops the request and
        the normal draw resumes -- a focus is a visit, not a new setting.

        Asking for the event that is already focused changes nothing: the walk
        continues where it is, so a repeated request does not restart the event.
        """
        if event is None:
            self._focus = None
            self._focus_position = 0
            return
        if event != self._focus:
            self._focus = event
            self._focus_position = 0

    def focused_event(self) -> str | None:
        """The event being shown alone, if any."""
        return self._focus

    def focus_progress(self) -> tuple[int, int] | None:
        """The 1-based position of the last drawn photo within the focused
        event, and how many photos the event has; ``None`` when nothing is
        focused or the event has no photos.

        The walk position counts the photos already shown, so after a draw it is
        exactly the ordinal of the photo on screen (``next``/``previous``/
        :meth:`jump` all leave it there). The web UI shows it beside the focused
        event's name ("3 / 24"); the total is the event's whole chronological
        group -- the same deduplicated set the Sources tab counts.
        """
        if self._focus is None or self._focus_position <= 0:
            # nothing focused, or focused but nothing drawn yet in it
            return None
        photos = self._groups.get(self._focus, [])
        if not photos:
            return None
        return self._focus_position, len(photos)

    def _focused_photos(self) -> list[Photo]:
        if self._focus is None:
            return []
        return self._groups.get(self._focus, [])

    def _focused_next(self) -> Photo | None:
        photos = self._focused_photos()
        if self._focus_position >= len(photos):
            return None  # the event is done
        photo = photos[self._focus_position]
        self._focus_position += 1
        return photo

    def _focused_previous(self) -> Photo | None:
        photos = self._focused_photos()
        if not photos:
            return None  # the event has no photos; the caller ends the visit
        # The position counts the photos already shown, so the one on screen is
        # ``position - 1`` and the one to step back to is ``position - 2`` --
        # exactly what the recent window does, so prev means the same thing
        # inside a focused event as it does anywhere else.
        index = self._focus_position - 2
        if index < 0:
            # At the event's first photo already: stay on it. Reporting
            # "nothing" here would leave the visit and let the engine draw
            # another event's photo -- a prev tap on the first photo used to
            # jump the frame out of the event it was watching.
            self._focus_position = 1
            return photos[0]
        self._focus_position = index + 1
        return photos[index]

    def jump(self, kind: str) -> Photo | None:
        """Jump to an end of the focused event; ``None`` without a focus.

        The one-shot request the web UI's First/Last buttons and the held
        TPhat keys make (``plugins/phrame_common/nav``): ``"first"`` shows the
        event's oldest photo, ``"last"`` its newest. The walk position follows
        the jump -- the position counts the photos already shown, so after a
        jump prev steps back into the event and next carries on from there.
        """
        photos = self._focused_photos()
        if not photos:
            return None
        if kind == "first":
            self._focus_position = 1
            return photos[0]
        if kind == "last":
            self._focus_position = len(photos)
            return photos[-1]
        raise ValueError(f"unknown jump kind: {kind!r}")

    # --------------------------------------------------------------- navigation

    def next(self) -> Photo | None:
        """The next photo: within the current run, a new batch when exhausted.

        While an event is focused the walk stays inside it and never draws a new
        batch; ``None`` means the focused event ran out.
        """
        if self._focus is not None:
            return self._focused_next()
        photo = self._window_photo(self.window.next())
        if photo is not None:
            return photo
        batch = self._draw_batch()
        if batch is None:
            return None
        self.window.push_batch(batch)
        return self._by_id.get(batch.photos[0])

    def previous(self) -> Photo | None:
        """The previous photo within the window; ``None`` before its start.

        While an event is focused the walk stays inside it: prev on the
        event's first photo returns that photo, so stepping back never leaves
        the focused event. ``None`` only when the focused event has no photos.
        """
        if self._focus is not None:
            return self._focused_previous()
        return self._window_photo(self.window.previous())

    def _window_photo(self, photo_id: str | None) -> Photo | None:
        if photo_id is None:
            return None
        return self._by_id.get(photo_id)

    # -------------------------------------------------------------------- draw

    def _recent_events(self) -> list[str]:
        """The events of the recent batches, most recent first."""
        return [batch.event for batch in reversed(self.window.batches)]

    def draw_weights(self, now: datetime | None = None) -> dict[str, float]:
        """The weight of drawing each candidate event now (for tests and UI)."""
        events = sorted(self._groups)
        recent = self._recent_events()
        moment = now or self._now()
        return {
            event: self.config.weights.event_weight(
                self._groups[event][-1].created, event, recent, moment
            )
            for event in events
        }

    def _fresh_candidates(self, moment: datetime) -> list[tuple[str, int]]:
        """``(event, position)`` of every photo taken within the fresh window.

        The position is the photo's index inside its event's group -- the
        photos are chronological there, so the fresh ones are a suffix of the
        group and the scan stops at the first older photo. Events are walked in
        sorted order, so the candidate list -- and the random pick among it --
        is deterministic for a given library.
        """
        cutoff = moment - self.config.weights.fresh_window
        found: list[tuple[str, int]] = []
        for event in sorted(self._groups):
            photos = self._groups[event]
            for index in range(len(photos) - 1, -1, -1):
                if photos[index].created < cutoff:
                    break
                found.append((event, index))
        return found

    def _anchor_batch(self, event: str, index: int, moment: datetime) -> Batch:
        """A run from ``event`` starting at its fresh photo (group position
        ``index``).

        The run keeps the usual length and swing but never wraps: it starts at
        the fresh photo and stops at the end of the event, so the freshly taken
        photo is the first one shown. The event's cursor follows the run, so the
        next visit continues after it.
        """
        photos = self._groups[event]
        recency = self.config.weights.recency_factor(photos[-1].created, moment)
        take = self.config.base_length(self.config.weights.is_recent(recency))
        swing = self.config.batch_swing
        take = max(1, min(take + self._rng.randint(-swing, swing), len(photos) - index))
        run = photos[index : index + take]
        self._cursors[event] = (index + len(run)) % len(photos)
        return Batch(event=event, photos=tuple(photo.id for photo in run))

    def _draw_batch(self) -> Batch | None:
        events = sorted(self._groups)
        if not events:
            return None
        moment = self._now()
        # A photo taken within the fresh window earns the draw with
        # fresh_share's probability: the run starts at that photo, so a freshly
        # taken photo shows up promptly -- and the draw picks its event with it.
        # The weighted draw below runs for the other half.
        fresh = self._fresh_candidates(moment)
        if fresh and self._rng.random() < self.config.weights.fresh_share:
            event, index = self._rng.choice(fresh)
            return self._anchor_batch(event, index, moment)
        # draw_weights() is keyed in the sorted order of ``events``
        weights = self.draw_weights()
        event = self._rng.choices(events, weights=list(weights.values()), k=1)[0]
        photos = self._groups[event]
        recency = self.config.weights.recency_factor(photos[-1].created, moment)
        take = self.config.base_length(self.config.weights.is_recent(recency))
        swing = self.config.batch_swing
        take = max(1, min(take + self._rng.randint(-swing, swing), len(photos)))
        cursor = self._cursors.get(event)
        if cursor is None:
            # A first visit to an event in this process starts at a *random*
            # photo, not at its first one: the cursors are process state and are
            # empty after every boot, so a fixed start made each boot replay the
            # same opening run of whatever event was drawn first.
            cursor = self._rng.randrange(len(photos) - take + 1)
        if cursor + take > len(photos):
            take = len(photos) - cursor  # never wrap: runs stay chronological
        run = photos[cursor : cursor + take]
        self._cursors[event] = (cursor + len(run)) % len(photos)
        return Batch(event=event, photos=tuple(photo.id for photo in run))

    # ------------------------------------------------------------- persistence

    def state(self) -> dict[str, str]:
        """The policy state, kept in the service process between photo changes.

        Only the window and the cursors -- the state that makes prev/next
        deterministic. The RNG state is deliberately **not** kept: the draw
        sequence needs no continuity (a fresh ``random.Random`` is just as
        random). ``restore`` keeps the process RNG when no ``rng`` entry is
        present, so states persisted by older versions (which had one) still
        restore cleanly.
        """
        state = {
            "window": self.window.to_json(),
            "cursors": json.dumps(self._cursors, separators=(",", ":")),
        }
        if self._focus is not None:
            # the focused event and its walk position, so prev/next inside it
            # stay continuous across photo changes. The request itself lives in
            # its own file and is read again on every change; this only says
            # where the walk through it has got to.
            state["focus"] = self._focus
            state["focus_position"] = str(self._focus_position)
        return state

    def restore(self, state: Mapping[str, str]) -> None:
        """Rebuild the state from ``state``; corrupt entries fall back to empty."""
        text = state.get("window")
        if text:
            self.window = RecentWindow.from_json(
                text, fallback_capacity=self.config.window_capacity
            )
        text = state.get("cursors")
        if text:
            try:
                cursors = json.loads(text)
            except json.JSONDecodeError:
                cursors = {}
            self._cursors = {
                str(key): int(value)
                for key, value in cursors.items()
                if isinstance(value, int) and not isinstance(value, bool)
            }
        text = state.get("rng")
        if text:
            try:
                version, integers, gaussian = json.loads(text)
                self._rng.setstate((version, tuple(integers), gaussian))
            except (ValueError, TypeError):
                pass  # keep the fresh RNG rather than fail to start
        # The caller applies the request afterwards (``set_focus``), so a focus
        # restored here and still asked for keeps its position while a changed or
        # dropped one starts over. ``None`` is checked explicitly: the photos
        # without an event are focused with "", which must survive the round trip.
        focused = state.get("focus")
        self._focus = None if focused is None else str(focused)
        try:
            position = int(state.get("focus_position", "0"))
        except ValueError:
            position = 0
        self._focus_position = position if position >= 0 else 0
