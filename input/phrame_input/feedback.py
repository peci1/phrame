"""Statusbar feedback for input actions.

The original frames showed a transient popup on the fim statusbar whenever a
button changed the slideshow state (``Přehrávání`` / ``Pauza`` / ``Interval:
X``). The engine itself only ever sends fim ``reload``; this is the input
daemon's layer that puts that feedback back -- the owner chose input-daemon
button feedback over engine-side popups.

Play/pause state is not exposed by the engine's status API, so it is tracked
here and toggled optimistically on each press -- correct for the button-driven
use this feedback serves (the engine is only briefly busy on a photo change,
so a press that collides with one is rare).
"""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from plugins.phrame_common.focus import read_current_event, read_focus

from .actions import Action
from .i18n import format_interval, t
from .rest import next_delay_step
from .statusbar import Statusbar

logger = logging.getLogger(__name__)


@runtime_checkable
class SlideshowControl(Protocol):
    """What :class:`FeedbackExecutor` drives: run actions, cycle the delay."""

    def execute(self, action: Action) -> None: ...

    def current_delay(self) -> int | None:
        """The slide interval, from the executor's own cache.

        Must not reach the engine: a press has to show its popup immediately,
        and reading the engine's settings costs seconds while it is busy.
        """
        ...

    def set_delay(self, seconds: int) -> None:
        """Set the slide interval to ``seconds``."""
        ...

    def toggle_random(self) -> bool:
        """Switch between a random draw and chronological order."""
        ...


# every action gets a popup, so the owner sees what the frame heard even when
# the effect is subtle (next/prev) or happens elsewhere (the interval)
POPUPS = {
    Action.NEXT: t("next"),
    Action.PREV: t("previous"),
}
# a photo change is itself the feedback; these live only briefly
SHORT_POPUP = 1.5


class FeedbackExecutor:
    """Runs :class:`~.actions.Action`s and shows the matching statusbar popup.

    Wraps the real executor (the engine REST client) so the daemon loop is
    unchanged. Every popup is shown **before** the action runs: the engine takes
    seconds to answer while it is busy converting photos, and feedback that
    arrives afterwards reads as a different press -- which is what made the
    interval popup lag several seconds behind the button.

    The slide interval and the selection mode are tracked here rather than read
    from the engine on each press, so the next value is known -- and can be shown
    -- before anything is asked of the engine. A value changed from the web UI in
    the meantime is not seen until the daemon restarts; the press still advances
    from the last value this daemon knows about.
    """

    def __init__(self, inner: SlideshowControl, statusbar: Statusbar) -> None:
        self._inner = inner
        self._statusbar = statusbar
        self._held = False  # optimistic; the frame starts out playing
        # the interval is tracked here so a press can predict the next step and
        # show it at once instead of asking the engine first
        self._interval: int | None = None
        # the selection mode, for the same reason: random is the shipped default
        self._random = True

    @property
    def ap_active(self) -> bool:
        """Whether the Wi-Fi key has an access-point session running.

        Delegates to the wrapped executor. The daemon reads this to drop the
        other keys while a session runs -- the slideshow is down then, and a
        queued press is what replayed in a burst when the session ended.
        """
        return bool(getattr(self._inner, "ap_active", False))

    def execute(self, action: Action) -> None:
        if action is Action.PLAY_PAUSE:
            self._held = not self._held
            self._statusbar.show(t("pause") if self._held else t("playing"), timeout=3)
            self._inner.execute(action)
        elif action is Action.DELAY:
            self._cycle_delay()
        elif action is Action.RANDOM:
            self._toggle_random()
        elif action is Action.FOCUS_EVENT:
            self._toggle_event_focus()
        else:
            text = POPUPS.get(action)
            if text:
                self._statusbar.show(text, timeout=SHORT_POPUP)
            self._inner.execute(action)

    def _toggle_random(self) -> None:
        """Switch between a random draw and chronological order.

        The new mode is known before the switch, so the panel can name it at
        once -- the same reasoning as the interval popup.
        """
        state = not self._random
        self._statusbar.show(t("random") if state else t("chronological"), timeout=3)
        self._random = state
        self._inner.toggle_random()

    def _toggle_event_focus(self) -> None:
        """The event key's popup: name the event about to play, or the library.

        Shown before the press runs -- the same reasoning as the interval popup
        -- so it names the focus the press will set (or clear), read from the
        same tmpfs seam the executor acts on.
        """
        if read_focus() is not None:
            self._statusbar.show(t("whole_library"), timeout=3)
        else:
            drawn = read_current_event()
            if drawn is not None:
                self._statusbar.show(t("playing_event", event=drawn.label), timeout=3)
        self._inner.execute(Action.FOCUS_EVENT)

    def _cycle_delay(self) -> None:
        """Advance the slide interval, showing the new value as it is chosen."""
        current = self._interval
        if current is None:
            # first press since the daemon started: pay the (slow) read once,
            # here, rather than on every press
            current = self._inner.current_delay()
        if current is None:
            self._inner.execute(Action.DELAY)
            return
        step = next_delay_step(current)
        self._statusbar.show(t("interval_set", value=format_interval(step)), timeout=10)
        self._interval = step
        self._inner.set_delay(step)
