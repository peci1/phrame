"""The event-batch policy (``phrame_ordering/policy.py``, ADR 0013, FR-7/FR-8)."""

from __future__ import annotations

import random
from collections import Counter
from datetime import datetime, timedelta

import pytest
from epiframe.photos.model import Photo

from plugins.phrame_common.event import EventRules, derive_event
from plugins.phrame_ordering.policy import EventBatchPolicy, PolicyConfig
from plugins.phrame_ordering.weights import Weights
from plugins.phrame_ordering.window import Batch
from test.fixtures.make_library import EVENTS, NOW, two_year_library


def photo(path: str, created: datetime, source: str = "Local") -> Photo:
    return Photo(path, source, created)


def event_photos(event: str, count: int, start: datetime = NOW) -> list[Photo]:
    """``count`` photos of one event, ``start`` minus one hour each."""
    return [photo(f"{event}/img_{i:02d}.jpg", start - timedelta(hours=i)) for i in range(count)]


def library() -> list[Photo]:
    """Three events of different sizes and ages, plus a root-level photo.

    The ages keep every event above the recency floor with distinct weights
    (3 d ~ 0.98, 200 d ~ 0.32, 500 d ~ 0.06 with a 120 d half-life).
    """
    photos = event_photos("wedding_2026", 12, NOW - timedelta(days=3))
    photos += event_photos("summer_trip", 7, NOW - timedelta(days=200))
    photos += event_photos("birthday", 3, NOW - timedelta(days=500))
    photos.append(photo("loose.jpg", NOW - timedelta(days=400)))
    return photos


def make_policy(seed: int = 7) -> EventBatchPolicy:
    return EventBatchPolicy(PolicyConfig(), rng=random.Random(seed), now=lambda: NOW)


def draw_batches(policy: EventBatchPolicy, count: int) -> list[Batch]:
    """Advance until ``count`` new batches were drawn; return them."""
    drawn: list[Batch] = []
    while len(drawn) < count:
        before = len(policy.window.batches)
        policy.next()
        if len(policy.window.batches) > before:
            drawn.append(policy.window.batches[-1])
    return drawn


def _back_twenty(policy: EventBatchPolicy) -> list[Photo]:
    """Step back through the window; ``None`` steps (before its start) skipped."""
    shown = []
    for _ in range(20):
        photo = policy.previous()
        if photo is None:
            break
        shown.append(photo)
    return list(reversed(shown))


class TestBatchShape:
    def test_runs_are_single_event_and_chronological(self) -> None:
        policy = make_policy()
        policy.set_candidates(library())
        by_id = {p.id: p for p in library()}
        for batch in draw_batches(policy, 40):
            times = [by_id[photo_id].created for photo_id in batch.photos]
            assert times == sorted(times), f"run not chronological: {batch.event}"

    def test_run_lengths_within_bounds(self) -> None:
        config = PolicyConfig()
        policy = EventBatchPolicy(config, rng=random.Random(7), now=lambda: NOW)
        photos = library()
        policy.set_candidates(photos)
        groups: dict[str, list[Photo]] = {}
        for p in photos:
            # the same derivation set_candidates uses; a photo with no event
            # (the loose one) groups under the empty key
            event = derive_event(p.id, EventRules(), None) or ""
            groups.setdefault(event, []).append(p)
        for group in groups.values():
            group.sort(key=lambda p: (p.created, p.id))
        fresh = config.weights
        lengths: set[int] = set()
        for batch in draw_batches(policy, 60):
            ids = [p.id for p in groups[batch.event]]
            recency = fresh.recency_factor(groups[batch.event][-1].created, NOW)
            longest = config.base_length(fresh.is_recent(recency)) + config.batch_swing
            assert len(batch.photos) <= longest, f"run too long: {batch.event}"
            lengths.add(len(batch.photos))
            # a run is a contiguous slice of its event, and it stops at the end
            # of the event instead of wrapping around to its start
            start = ids.index(batch.photos[0])
            assert list(batch.photos) == ids[start : start + len(batch.photos)]
            assert start + len(batch.photos) <= len(ids)
        # the swing makes consecutive runs differ in length, not a fixed one
        assert len(lengths) > 1, f"every run had the same length: {lengths}"

    def test_run_length_follows_the_slide_interval(self) -> None:
        """A short cycle carries a longer run from one event; a long one only a
        short taste of it, and a recent event a bit more at any interval."""
        fast = PolicyConfig(cycle=timedelta(seconds=10))
        slow = PolicyConfig(cycle=timedelta(seconds=600))
        assert fast.base_length(recent=False) == 5
        assert fast.base_length(recent=True) == 7  # the recent bonus
        assert slow.base_length(recent=False) == 3
        assert slow.base_length(recent=True) == 5

    def test_small_event_is_a_whole_event_batch(self) -> None:
        policy = make_policy()
        policy.set_candidates(event_photos("birthday", 3))
        batches = draw_batches(policy, 5)
        assert all(batch.event == "birthday" for batch in batches)
        assert all(len(batch.photos) <= 3 for batch in batches)

    def test_single_photo_event_is_a_batch_of_one(self) -> None:
        policy = make_policy()
        policy.set_candidates([photo("loose.jpg", NOW)])
        batches = draw_batches(policy, 3)
        assert all(batch.photos == ("loose.jpg",) for batch in batches)

    def test_ties_break_deterministically_by_id(self) -> None:
        # the photos are aged out of the fresh window on purpose: this test is
        # about the tie order inside a run, and the fresh draw deliberately
        # anchors runs at freshly taken photos (see TestFreshDraw)
        policy = make_policy()
        policy.set_candidates(
            [
                photo("ev/b.jpg", NOW - timedelta(days=30)),
                photo("ev/a.jpg", NOW - timedelta(days=30)),
                photo("ev/c.jpg", NOW - timedelta(days=30)),
            ]
        )
        batch = draw_batches(policy, 1)[0]
        assert batch.photos == ("ev/a.jpg", "ev/b.jpg", "ev/c.jpg")

    def test_empty_library_draws_nothing(self) -> None:
        policy = make_policy()
        policy.set_candidates([])
        assert policy.next() is None
        assert policy.previous() is None


class TestEventDraw:
    def test_recent_events_outdraw_old_ones(self) -> None:
        policy = make_policy(seed=11)
        policy.set_candidates(two_year_library())
        events = Counter(batch.event for batch in draw_batches(policy, 300))
        # novelty suppression (three batches) costs the recent event draws it
        # would otherwise win, so the margin is a preference, not a landslide
        assert events["wedding_2026"] > events.get("vintage_2024", 0)

    def test_the_recency_preference_is_bounded(self) -> None:
        """Regression for "every boot replays the same sequence": the recency
        weight must still prefer a recent event, but the ratio to an old one is
        bounded by the floor -- unbounded, one event won over and over and the
        draw degenerated."""
        fresh = Weights()
        recent = fresh.recency_factor(NOW - timedelta(days=3), NOW)
        old = fresh.recency_factor(NOW - timedelta(days=730), NOW)
        assert recent > 3 * old
        assert old >= fresh.recency_floor

    def test_the_draw_is_not_degenerate(self) -> None:
        """Over a few hundred draws of a two-year library no event may take an
        overwhelming share, and none may be starved."""
        policy = make_policy(seed=11)
        # the library is aged out of the fresh window: this test is about the
        # recency floor bounding the weighted draw, and the fresh draw
        # deliberately concentrates draws on newly taken photos (TestFreshDraw)
        policy.set_candidates(two_year_library(now=NOW - timedelta(days=10)))
        events = Counter(batch.event for batch in draw_batches(policy, 400))
        expected = {name for name, _, _ in EVENTS}
        assert expected <= set(events), f"starved events: {expected - set(events)}"
        share = max(events.values()) / sum(events.values())
        assert share < 0.25, f"one event took {share:.0%} of the draws"

    def test_every_event_eventually_shows(self) -> None:
        policy = make_policy(seed=13)
        policy.set_candidates(two_year_library())
        events = Counter(batch.event for batch in draw_batches(policy, 3000))
        expected = {name for name, _, _ in EVENTS}
        assert expected <= set(events), f"starved events: {expected - set(events)}"

    def test_shown_event_is_suppressed_for_a_while(self) -> None:
        policy = make_policy()
        policy.set_candidates(library())
        policy.window.push_batch(Batch(event="wedding_2026", photos=("wedding_2026/img_00.jpg",)))
        weights = policy.draw_weights(now=NOW)
        fresh = Weights()
        # suppressed to the novelty floor, still scaled by the event's recency
        expected = fresh.recency_factor(NOW - timedelta(days=3), NOW) * fresh.novelty_floor
        assert weights["wedding_2026"] == pytest.approx(expected)
        assert weights["summer_trip"] > weights["wedding_2026"]

    def test_recency_weight_of_each_event(self) -> None:
        policy = make_policy()
        policy.set_candidates(library())
        weights = policy.draw_weights(now=NOW)
        assert weights["wedding_2026"] > weights["summer_trip"] > weights["birthday"]


class TestCursors:
    def test_return_visits_show_different_photos(self) -> None:
        # one 12-photo event: successive passes never repeat a photo until the
        # event is exhausted, then the cursor wraps and a new pass starts at 0.
        # The photos are aged out of the fresh window: the fresh draw anchors
        # runs at freshly taken photos and moves the cursor with them, so this
        # tests the cursor walk on its own (TestFreshDraw covers the anchor).
        policy = make_policy(seed=5)
        policy.set_candidates(event_photos("ev", 12, NOW - timedelta(days=30)))
        seen: list[str] = []
        while len(seen) < 12:
            batch = draw_batches(policy, 1)[0]
            assert batch.event == "ev"
            assert all(p not in seen for p in batch.photos), f"repeat: {batch.photos}"
            seen.extend(batch.photos)
        assert sorted(seen) == sorted(f"ev/img_{i:02d}.jpg" for i in range(12))

    def test_cursor_survives_persistence(self) -> None:
        # aged out of the fresh window: the test is about the cursor surviving
        # the process boundary, not about the fresh anchor (TestFreshDraw)
        photos = event_photos("ev", 12, NOW - timedelta(days=30))
        policy = make_policy(seed=5)
        policy.set_candidates(photos)
        first = draw_batches(policy, 1)[0]
        state = policy.state()

        restored = make_policy(seed=5)
        restored.set_candidates(photos)
        restored.restore(state)
        second = draw_batches(restored, 1)[0]
        # the restored policy resumes at the cursor: its first new photo was
        # not shown by the batch before it
        assert second.photos[0] not in set(first.photos)


class TestFreshDraw:
    """Photos taken within the fresh window earn the draw with fresh_share's
    probability, anchored at the photo itself: a photo added this week shows up
    about half the time instead of waiting for its event's turn."""

    def fresh_library(self) -> list[Photo]:
        """One fresh event (two photos taken yesterday) among twenty old ones.

        The old events carry the weighted half of the draws; with their number
        the fresh event's own recency preference stays small, so the measured
        share tracks the fresh branch rather than the weighting.
        """
        photos = event_photos("new_trip", 2, NOW - timedelta(days=1))
        for index in range(20):
            photos += event_photos(f"old_{index:02d}", 5, NOW - timedelta(days=180 + index))
        return photos

    def make(self, seed: int = 7, **weights: object) -> EventBatchPolicy:
        config = PolicyConfig(weights=Weights(**weights))  # type: ignore[arg-type]
        return EventBatchPolicy(config, rng=random.Random(seed), now=lambda: NOW)

    def test_every_draw_anchors_on_a_fresh_photo_when_the_share_is_one(self) -> None:
        policy = self.make(seed=7, fresh_share=1.0)
        policy.set_candidates(self.fresh_library())
        fresh_ids = {"new_trip/img_00.jpg", "new_trip/img_01.jpg"}
        for batch in draw_batches(policy, 20):
            assert batch.event == "new_trip"  # the only fresh event is drawn with it
            assert batch.photos[0] in fresh_ids  # the run starts at the fresh photo
            # the run is a suffix of the event starting at the fresh photo
            event = policy._groups["new_trip"]
            ids = [p.id for p in event]
            start = ids.index(batch.photos[0])
            assert list(batch.photos) == ids[start:]

    def test_a_fresh_photo_shows_about_half_the_time(self) -> None:
        """The default 0.5 share: over a few hundred draws a fresh photo is
        part of about half the runs -- the anchored half, plus the few the
        weighted half lands on the (recent) fresh event."""
        policy = self.make(seed=11)
        policy.set_candidates(self.fresh_library())
        fresh_ids = {"new_trip/img_00.jpg", "new_trip/img_01.jpg"}
        batches = draw_batches(policy, 400)
        shown = sum(1 for batch in batches if fresh_ids & set(batch.photos))
        share = shown / len(batches)
        assert 0.35 < share < 0.75, f"fresh photos showed in {share:.0%} of the runs"

    def test_the_share_zero_leaves_the_weighted_draw_alone(self) -> None:
        """With the share at 0 the fresh branch never fires: the draw is the
        weighted one alone, so a fresh photo shows only as often as the
        weighting prefers it."""
        policy = self.make(seed=11, fresh_share=0.0)
        policy.set_candidates(self.fresh_library())
        fresh_ids = {"new_trip/img_00.jpg", "new_trip/img_01.jpg"}
        batches = draw_batches(policy, 400)
        shown = sum(1 for batch in batches if fresh_ids & set(batch.photos))
        assert shown / len(batches) < 0.3

    def test_without_fresh_photos_the_draw_is_unchanged(self) -> None:
        """A library with nothing new: the share is irrelevant, the weighted
        draw carries every run."""
        policy = self.make(seed=7, fresh_share=1.0)
        # every photo older than the fresh window
        policy.set_candidates(two_year_library(now=NOW - timedelta(days=10)))
        batches = draw_batches(policy, 20)
        assert {batch.event for batch in batches} <= {name for name, _, _ in EVENTS}

    def test_the_anchored_run_moves_the_events_cursor(self) -> None:
        """The next visit to the event continues after the anchored run, so the
        fresh photos are not replayed on every return."""
        policy = self.make(seed=7, fresh_share=1.0)
        policy.set_candidates(self.fresh_library())
        batch = draw_batches(policy, 1)[0]
        event = policy._groups[batch.event]
        ids = [p.id for p in event]
        start = ids.index(batch.photos[0])
        cursor = policy._cursors[batch.event]
        assert cursor == (start + len(batch.photos)) % len(event)


class TestNavigation:
    def test_fr8_advance_thirty_return_thirty(self) -> None:
        policy = make_policy()
        policy.set_candidates(library())
        start = policy.next()  # the photo we start from
        assert start is not None
        for _ in range(30):
            assert policy.next() is not None
        for _ in range(30):
            assert policy.previous() is not None
        assert policy.window.current() == start.id

    def test_next_walks_within_a_run(self) -> None:
        # aged out of the fresh window: the test is about walking inside a run,
        # not about the fresh anchor (TestFreshDraw)
        photos = event_photos("ev", 12, NOW - timedelta(days=30))
        policy = make_policy()
        policy.set_candidates(photos)
        first = policy.next()
        second = policy.next()
        assert first is not None and second is not None
        # a run starts at a random photo of its event (the cursors are process
        # state, so a fixed start replayed the same photos after every boot),
        # but next always walks forward inside it, chronologically
        assert first.id != second.id
        by_id = {p.id: p for p in photos}
        assert by_id[second.id].created > by_id[first.id].created
        assert len(policy.window.batches) == 1  # still inside the first batch

    def test_the_first_visit_to_an_event_starts_at_a_random_photo(self) -> None:
        """An event's opening run is not always its first photo."""
        starts = set()
        for seed in range(20):
            policy = make_policy(seed=seed)
            policy.set_candidates(event_photos("ev", 12))
            first = policy.next()
            assert first is not None
            starts.add(first.id)
        assert len(starts) > 5, f"only {len(starts)} distinct run starts"

    def test_exhausting_a_run_draws_a_new_batch(self) -> None:
        policy = make_policy()
        policy.set_candidates(event_photos("ev", 6))
        batches = draw_batches(policy, 2)
        assert len(batches) == 2  # the second draw happened instead of stalling
        assert all(batch.event == "ev" for batch in batches)
        assert all(batch.photos for batch in batches)

    def test_previous_before_the_start_is_none(self) -> None:
        policy = make_policy()
        policy.set_candidates(library())
        policy.next()
        assert policy.previous() is None  # only one photo shown so far

    def test_deterministic_with_the_same_seed(self) -> None:
        def sequence(seed: int) -> list[str]:
            policy = make_policy(seed=seed)
            policy.set_candidates(library())
            return [p.id for p in (policy.next() for _ in range(50)) if p is not None]

        assert sequence(42) == sequence(42)


class TestPersistence:
    def test_state_carries_only_the_window_and_cursors(self) -> None:
        """The RNG state is deliberately not persisted: it is the bulk of the
        serialised state (several KB per photo change -- SD-card wear,
        ADR 0018) and the draw sequence needs no continuity."""
        policy = make_policy(seed=9)
        policy.set_candidates(library())
        policy.next()
        assert set(policy.state()) == {"window", "cursors"}

    def test_state_round_trip_resumes_the_window(self) -> None:
        """What must survive the process boundary is the prev/next memory:
        the restored policy walks back through the same photos."""
        policy = make_policy(seed=9)
        policy.set_candidates(library())
        for _ in range(20):
            policy.next()
        state = policy.state()

        restored = make_policy(seed=9)
        restored.set_candidates(library())
        restored.restore(state)
        assert restored.window.current() == policy.window.current()
        assert restored.window.total == policy.window.total
        assert [p.id for p in _back_twenty(restored)] == [p.id for p in _back_twenty(policy)]

    def test_corrupt_state_falls_back_to_fresh(self) -> None:
        policy = make_policy()
        policy.set_candidates(library())
        policy.restore({"window": "{corrupt", "cursors": "{also", "rng": "[1, 2]"})
        assert policy.window.batches == []
        assert policy.next() is not None  # still usable afterwards


def test_local_root_stripped_before_grouping():
    # the engine gives a local photo its full path as id; without stripping the
    # configured root the user's home folders would become the event ("pi" on
    # the bench). The subpath below the root is the event, person first.
    cfg = PolicyConfig(
        local_roots={"Local": "/home/pi/photos-orig"}, rules=EventRules(depth="path")
    )
    policy = EventBatchPolicy(cfg, rng=random.Random(7), now=lambda: NOW)
    # the photos are aged out of the fresh window: the test is about the root
    # stripping, and the fresh draw anchors runs at freshly taken photos
    policy.set_candidates(
        [
            photo("/home/pi/photos-orig/Martin/Slovensko/a.jpg", NOW - timedelta(days=30)),
            photo(
                "/home/pi/photos-orig/Martin/Slovensko/b.jpg",
                NOW - timedelta(days=30, hours=1),
            ),
            photo("/home/pi/photos-orig/Jitka/Amerika/c.jpg", NOW - timedelta(days=300)),
        ]
    )
    drawn = draw_batches(policy, 2)
    assert {batch.event for batch in drawn} == {"Martin - Slovensko", "Jitka - Amerika"}
    martin = next(batch for batch in drawn if batch.event == "Martin - Slovensko")
    # chronological within the run (oldest first), ids as the engine knows
    # them (full paths)
    assert martin.photos == (
        "/home/pi/photos-orig/Martin/Slovensko/b.jpg",
        "/home/pi/photos-orig/Martin/Slovensko/a.jpg",
    )


class TestHiddenEvents:
    """``drop_events``: a hidden event must not come back from the window.

    The window holds runs already drawn; hiding an event while one of its runs is
    in there would otherwise let "previous" walk back into the event the owner
    just hid.
    """

    def filled(self) -> EventBatchPolicy:
        policy = make_policy(seed=7)
        policy.set_candidates(library())
        draw_batches(policy, 8)
        assert policy.window.batches, "the fixture needs a drawn window"
        return policy

    def test_a_hidden_run_leaves_the_window(self) -> None:
        policy = self.filled()
        hidden = policy.window.batches[-1].event
        removed = policy.drop_events([hidden])
        assert removed >= 1
        assert hidden not in {batch.event for batch in policy.window.batches}

    def test_the_cursor_stays_on_a_run_that_is_there(self) -> None:
        """The cursor is clamped, not reset: the walk goes on where it still
        can, so hiding an event does not teleport the frame."""
        policy = self.filled()
        policy.next()
        position = policy.window.batch_index
        policy.drop_events([policy.window.batches[0].event])
        assert -1 <= policy.window.batch_index <= max(len(policy.window.batches) - 1, -1)
        assert position >= policy.window.batch_index
        assert (
            0 <= policy.window.photo_index < policy.window.batches[policy.window.batch_index].size
        )

    def test_nothing_hidden_changes_nothing(self) -> None:
        policy = self.filled()
        before = (policy.window.batches, policy.window.batch_index, policy.window.photo_index)
        assert policy.drop_events([]) == 0
        assert policy.drop_events(["not - an - event"]) == 0
        assert (
            policy.window.batches,
            policy.window.batch_index,
            policy.window.photo_index,
        ) == before

    def test_hiding_every_run_empties_the_window(self) -> None:
        """The last event hidden leaves nothing to walk; the plugin then draws a
        fresh batch from what the library still offers."""
        policy = self.filled()
        policy.drop_events([batch.event for batch in policy.window.batches])
        assert policy.window.batches == []
        assert policy.window.batch_index == -1
        assert policy.window.photo_index == -1
        assert policy.next() is not None

    def test_a_hidden_run_cannot_be_walked_back_into(self) -> None:
        policy = self.filled()
        hidden = policy.window.batches[0].event
        policy.drop_events([hidden])
        assert hidden not in {photo.event for photo in _back_twenty(policy) if photo}
