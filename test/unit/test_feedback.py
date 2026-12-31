"""The statusbar feedback executor (``input/phrame_input/feedback.py``).

Fakes for the inner executor and the statusbar record what the feedback layer
does, so the action -> popup mapping (the original frames' messages) is verified
without a frame.
"""

from __future__ import annotations

from input.phrame_input.actions import Action
from input.phrame_input.feedback import FeedbackExecutor, format_interval


class FakeStatusbar:
    def __init__(self) -> None:
        self.shown: list[tuple[str, float | None]] = []

    def show(self, text: str, timeout: float | None = None) -> None:
        self.shown.append((text, timeout))


class FakeInner:
    """Records what reached the engine, and in which order."""

    def __init__(self, delay: int | None = 60, random: bool = True) -> None:
        self.executed: list[Action] = []
        self.delays: list[int] = []
        self.toggles: list[bool] = []
        self.random = random
        self._delay = delay
        # the order the popup and the engine call happened in, for the tests
        # that care which came first
        self.events: list[str] = []

    def execute(self, action: Action) -> None:
        self.executed.append(action)
        self.events.append("execute")

    def current_delay(self) -> int | None:
        self.events.append("read")
        return self._delay

    def set_delay(self, seconds: int) -> None:
        self.delays.append(seconds)
        self.events.append("set")

    def toggle_random(self) -> bool:
        """Records the new mode; ``random`` is the mode before the call."""
        self.random = not self.random
        self.toggles.append(self.random)
        return self.random


class TestFormatInterval:
    def test_seconds(self):
        assert format_interval(30) == "30 s"

    def test_minutes(self):
        assert format_interval(300) == "5 min"

    def test_hours(self):
        assert format_interval(3600) == "1 hod"
        assert format_interval(7200) == "2 hod"


class TestFeedbackExecutor:
    def test_first_play_pause_shows_pauza(self):
        inner, sb = FakeInner(), FakeStatusbar()
        FeedbackExecutor(inner, sb).execute(Action.PLAY_PAUSE)
        assert sb.shown == [("Pauza", 3)]
        assert inner.executed == [Action.PLAY_PAUSE]

    def test_second_play_pause_shows_playback(self):
        inner, sb = FakeInner(), FakeStatusbar()
        fx = FeedbackExecutor(inner, sb)
        fx.execute(Action.PLAY_PAUSE)
        fx.execute(Action.PLAY_PAUSE)
        assert [text for text, _ in sb.shown] == ["Pauza", "Přehrávání"]
        assert inner.executed == [Action.PLAY_PAUSE, Action.PLAY_PAUSE]

    def test_delay_shows_the_new_interval(self):
        inner, sb = FakeInner(delay=60), FakeStatusbar()
        FeedbackExecutor(inner, sb).execute(Action.DELAY)
        assert sb.shown == [("Interval: 5 min", 10)]
        assert inner.delays == [300]
        # the interval is set through set_delay, not through execute
        assert inner.executed == []

    def test_the_popup_is_shown_before_the_engine_is_asked(self):
        """The engine takes seconds to answer while it is busy; a popup that
        arrives afterwards reads as a different press."""

        class SlowInner(FakeInner):
            def set_delay(self, seconds: int) -> None:
                super().set_delay(seconds)
                sb.shown.append(("engine answered", 0))

        sb = FakeStatusbar()
        inner = SlowInner(delay=60)
        FeedbackExecutor(inner, sb).execute(Action.DELAY)
        assert [text for text, _ in sb.shown] == ["Interval: 5 min", "engine answered"]

    def test_the_interval_advances_across_presses(self):
        inner, sb = FakeInner(delay=60), FakeStatusbar()
        fx = FeedbackExecutor(inner, sb)
        for _ in range(3):
            fx.execute(Action.DELAY)
        # 60 -> 300 -> 3600 -> 2 (wrapping), each shown before it is set
        assert inner.delays == [300, 3600, 2]
        assert [text for text, _ in sb.shown] == [
            "Interval: 5 min",
            "Interval: 1 hod",
            "Interval: 2 s",
        ]

    def test_the_engine_is_read_only_on_the_first_press(self):
        inner, sb = FakeInner(delay=60), FakeStatusbar()
        fx = FeedbackExecutor(inner, sb)
        fx.execute(Action.DELAY)
        assert inner.events.count("read") == 1
        fx.execute(Action.DELAY)
        assert inner.events.count("read") == 1  # the tracked value is used

    def test_an_unreadable_interval_still_cycles(self):
        """No popup rather than no action: the engine's own DELAY takes over."""
        inner, sb = FakeInner(delay=None), FakeStatusbar()
        FeedbackExecutor(inner, sb).execute(Action.DELAY)
        assert sb.shown == []
        assert inner.executed == [Action.DELAY]

    def test_next_shows_a_popup(self):
        inner, sb = FakeInner(), FakeStatusbar()
        FeedbackExecutor(inner, sb).execute(Action.NEXT)
        assert sb.shown == [("Další", 1.5)]
        assert inner.executed == [Action.NEXT]

    def test_prev_shows_a_popup(self):
        inner, sb = FakeInner(), FakeStatusbar()
        FeedbackExecutor(inner, sb).execute(Action.PREV)
        assert sb.shown == [("Předchozí", 1.5)]
        assert inner.executed == [Action.PREV]

    def test_qr_and_wifi_have_no_popup(self):
        """They have their own visible feedback: the QR on the panel and the
        access point coming up."""
        inner, sb = FakeInner(), FakeStatusbar()
        fx = FeedbackExecutor(inner, sb)
        for action in (Action.QR, Action.WIFI_AP):
            fx.execute(action)
        assert sb.shown == []
        assert inner.executed == [Action.QR, Action.WIFI_AP]

    def test_the_random_key_names_the_mode_it_switches_to(self):
        """C toggles between a random draw and chronological order, and the
        panel says which one is now in charge."""
        inner, sb = FakeInner(), FakeStatusbar()
        fx = FeedbackExecutor(inner, sb)
        fx.execute(Action.RANDOM)
        fx.execute(Action.RANDOM)
        assert [text for text, _ in sb.shown] == ["Chronologicky", "Náhodně"]
        assert inner.toggles == [False, True]
