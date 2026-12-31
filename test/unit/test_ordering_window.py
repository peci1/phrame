"""The persisted recent window (``phrame_ordering/window.py``, FR-8)."""

from __future__ import annotations

import pytest

from plugins.phrame_ordering.window import Batch, RecentWindow


def make_window(n_batches: int, size: int, capacity: int = 64) -> RecentWindow:
    """A window with ``n_batches`` full batches, cursor on the last one."""
    window = RecentWindow(capacity=capacity)
    for index in range(n_batches):
        window.push_batch(
            Batch(
                event=f"e{index}",
                photos=tuple(f"e{index}/p{i}" for i in range(size)),
            )
        )
    return window


class TestWalk:
    def test_next_walks_forward_and_stops_at_the_end(self) -> None:
        window = make_window(2, 3)
        assert window.current() == "e1/p0"
        assert window.next() == "e1/p1"
        assert window.next() == "e1/p2"
        assert window.next() is None  # the policy draws a new batch here

    def test_previous_walks_back_across_batches(self) -> None:
        window = make_window(3, 3)  # cursor on e2/p0, the first photo of e2
        assert window.previous() == "e1/p2"  # straight across the boundary
        assert window.previous() == "e1/p1"
        assert window.previous() == "e1/p0"
        assert window.previous() == "e0/p2"
        assert window.previous() == "e0/p1"
        assert window.previous() == "e0/p0"
        assert window.previous() is None  # before the start

    def test_fr8_walk_back_then_forward_lands_on_the_start(self) -> None:
        # FR-8 at the window level: 30 steps back, then 30 forward, same photo
        window = make_window(4, 10)
        start = window.current()  # the cursor sits on the newest batch
        for _ in range(30):
            assert window.previous() is not None
        for _ in range(30):
            assert window.next() is not None
        assert window.current() == start


class TestEviction:
    def test_oldest_batches_go_first(self) -> None:
        window = RecentWindow(capacity=12)
        for index in range(5):  # 5 batches of 3 = 15 > 12
            window.push_batch(Batch(event=f"e{index}", photos=("a", "b", "c")))
        assert window.total <= 12
        assert window.current() == "a"  # cursor stays on the newest batch
        assert window.batches[-1].event == "e4"

    def test_capacity_never_drops_the_current_batch(self) -> None:
        window = RecentWindow(capacity=2)
        window.push_batch(Batch(event="e0", photos=("x", "y", "z")))  # 3 > 2 already
        assert window.total == 3  # the current batch is never evicted
        assert window.current() == "x"


class TestPersistence:
    def test_round_trip_keeps_cursor_and_batches(self) -> None:
        window = make_window(3, 5)
        window.previous()
        window.previous()
        restored = RecentWindow.from_json(window.to_json())
        assert restored.to_json() == window.to_json()
        assert restored.current() == window.current()

    def test_corrupt_state_falls_back_to_empty(self) -> None:
        for text in ["", "not json", "{}", '{"batches": "x"}', '{"batches": [[1]]}']:
            window = RecentWindow.from_json(text, fallback_capacity=64)
            assert window.batches == []
            assert window.current() is None
            assert window.capacity == 64

    def test_out_of_range_cursor_clamps(self) -> None:
        window = make_window(2, 3)
        data = window.to_json()
        restored = RecentWindow.from_json(data.replace('"batch":1', '"batch":9'))
        assert restored.batch_index == -1
        assert restored.current() is None

    def test_empty_batch_rejected_on_push(self) -> None:
        with pytest.raises(ValueError):
            RecentWindow().push_batch(Batch(event="e", photos=()))

    def test_bad_capacity_rejected(self) -> None:
        with pytest.raises(ValueError):
            RecentWindow(capacity=0)
