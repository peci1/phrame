"""Event weights (``phrame_ordering/weights.py``, ADR 0013)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from plugins.phrame_ordering.weights import RECENCY_FLOOR, Weights

NOW = datetime(2026, 12, 25, 12, 0)


class TestRecencyFactor:
    def test_fresh_is_one(self) -> None:
        weights = Weights()
        assert weights.recency_factor(NOW, NOW) == 1.0

    def test_one_half_life_halves_the_decay_part(self) -> None:
        """The floor is part of the curve, not a clip: one half-life takes the
        *decayed* part to a half, so the factor is floor + (1 - floor) / 2."""
        weights = Weights(recency_half_life=timedelta(days=120))
        assert weights.recency_factor(NOW - timedelta(days=120), NOW) == pytest.approx(
            RECENCY_FLOOR + (1.0 - RECENCY_FLOOR) * 0.5
        )

    def test_two_half_lives_quarters_the_decay_part(self) -> None:
        weights = Weights(recency_half_life=timedelta(days=120))
        assert weights.recency_factor(NOW - timedelta(days=240), NOW) == pytest.approx(
            RECENCY_FLOOR + (1.0 - RECENCY_FLOOR) * 0.25
        )

    def test_very_old_approaches_the_floor(self) -> None:
        weights = Weights(recency_half_life=timedelta(days=1))
        factor = weights.recency_factor(NOW - timedelta(days=365), NOW)
        assert RECENCY_FLOOR <= factor < RECENCY_FLOOR + 1e-6

    def test_the_ratio_to_an_old_event_is_bounded(self) -> None:
        """Regression for "every boot replays the same sequence": the recency
        preference must be a preference, not a landslide. With no floor the
        newest event outweighed an old one a hundredfold, one event won the
        draw over and over, and the frame replayed the same run after every
        boot; the floor caps the ratio at 1 / floor."""
        weights = Weights(recency_half_life=timedelta(days=120))
        fresh = weights.recency_factor(NOW, NOW)
        ancient = weights.recency_factor(NOW - timedelta(days=3650), NOW)
        assert fresh / ancient < 1.0 / RECENCY_FLOOR + 1e-9

    def test_recent_is_the_longer_run(self) -> None:
        weights = Weights()
        assert weights.is_recent(weights.recency_factor(NOW - timedelta(days=3), NOW))
        assert not weights.is_recent(weights.recency_factor(NOW - timedelta(days=730), NOW))

    def test_future_counts_as_fresh(self) -> None:
        weights = Weights()
        assert weights.recency_factor(NOW + timedelta(days=5), NOW) == 1.0

    def test_non_positive_half_life_rejected(self) -> None:
        with pytest.raises(ValueError):
            Weights(recency_half_life=timedelta(0))


class TestNovelty:
    def test_recent_event_suppressed_to_floor(self) -> None:
        weights = Weights(novelty_batches=3)
        assert weights.novelty_factor("wedding", ["wedding", "x", "y"]) == weights.novelty_floor

    def test_event_older_than_the_window_is_free(self) -> None:
        weights = Weights(novelty_batches=3)
        assert weights.novelty_factor("wedding", ["a", "b", "c", "wedding"]) == 1.0

    def test_zero_window_never_suppresses(self) -> None:
        weights = Weights(novelty_batches=0)
        assert weights.novelty_factor("wedding", ["wedding"]) == 1.0

    def test_the_floor_lets_a_shown_event_come_back_the_same_day(self) -> None:
        """The floor is shallow on purpose: at 0.02 the suppression of a
        just-shown event was near-absolute, and a photo shown today could not
        come back today. At 0.1 the other events still outweigh it, but it
        stays reachable within the day."""
        weights = Weights()
        assert weights.novelty_floor == pytest.approx(0.1)
        # a just-shown event still loses to an untouched one of the same recency
        assert weights.novelty_factor("a", ["a"]) < 1.0

    def test_bad_values_rejected(self) -> None:
        with pytest.raises(ValueError):
            Weights(novelty_batches=-1)
        with pytest.raises(ValueError):
            Weights(novelty_floor=0.0)
        with pytest.raises(ValueError):
            Weights(novelty_floor=1.5)
        with pytest.raises(ValueError):
            Weights(recency_floor=0.0)
        with pytest.raises(ValueError):
            Weights(recency_floor=1.5)


class TestFreshDraw:
    def test_a_photo_within_the_window_is_fresh(self) -> None:
        weights = Weights()
        assert weights.is_fresh(NOW - timedelta(days=7), NOW)
        assert not weights.is_fresh(NOW - timedelta(days=7) - timedelta(seconds=1), NOW)

    def test_a_future_photo_counts_as_fresh(self) -> None:
        # a wrong camera clock must not hide a photo from the fresh draw
        assert Weights().is_fresh(NOW + timedelta(days=5), NOW)

    def test_the_defaults_are_the_owners_share(self) -> None:
        weights = Weights()
        assert weights.fresh_window == timedelta(days=7)
        assert weights.fresh_share == 0.5

    def test_bad_values_rejected(self) -> None:
        with pytest.raises(ValueError):
            Weights(fresh_window=timedelta(0))
        with pytest.raises(ValueError):
            Weights(fresh_share=-0.1)
        with pytest.raises(ValueError):
            Weights(fresh_share=1.1)


class TestEventWeight:
    def test_recency_and_novelty_combine(self) -> None:
        weights = Weights(recency_half_life=timedelta(days=120), novelty_batches=2)
        half_life_old = NOW - timedelta(days=120)
        half_life = weights.recency_factor(half_life_old, NOW)
        assert weights.event_weight(half_life_old, "a", ["a"], NOW) == pytest.approx(
            half_life * weights.novelty_floor
        )
        assert weights.event_weight(half_life_old, "b", ["a"], NOW) == pytest.approx(half_life)
