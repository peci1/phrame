"""Input daemon: profile, event routing and the daemon loop."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from input.phrame_input.actions import Action, RecordingExecutor
from input.phrame_input.daemon import run, run_all
from input.phrame_input.profile import Backend, DeviceProfile, TouchZone
from input.phrame_input.routing import Event, EventRouter


def tphat_profile(**overrides: object) -> DeviceProfile:
    return DeviceProfile(backend=Backend.TPHAT, **overrides)  # type: ignore[arg-type]


def touch_profile(**overrides: object) -> DeviceProfile:
    return DeviceProfile(backend=Backend.TOUCH, **overrides)  # type: ignore[arg-type]


class TestProfile:
    def test_tphat_defaults_match_the_legacy_layout(self) -> None:
        profile = tphat_profile()
        assert profile.bindings["Enter"] is Action.NEXT
        assert profile.bindings["Back"] is Action.PREV
        assert profile.bindings["A"] is Action.PLAY_PAUSE
        assert profile.bindings["D"] is Action.QR
        assert profile.bindings["C"] is Action.FOCUS_EVENT  # the event key

    def test_touch_defaults_match_the_legacy_zones(self) -> None:
        profile = touch_profile()
        assert profile.bindings["left"] is Action.PREV
        assert profile.bindings["center"] is Action.PLAY_PAUSE
        assert profile.bindings["right"] is Action.NEXT

    def test_zone_for_fractions(self) -> None:
        profile = touch_profile(display_width=900)
        assert profile.zone_for(0.1) == "left"
        assert profile.zone_for(0.5) == "center"
        assert profile.zone_for(0.9) == "right"

    def test_from_dict_custom(self) -> None:
        profile = DeviceProfile.from_dict(
            {
                "backend": "touch",
                "display_width": 1024,
                "debounce_ms": 100,
                "bindings": {"left": "next"},
                "touch_zones": [{"name": "left", "lo": 0.0, "hi": 0.5}],
            }
        )
        assert profile.display_width == 1024
        assert profile.debounce_ms == 100
        # the explicit key overrides the default; the rest of the touch
        # defaults survive (a partial bindings block replaces nothing)
        assert profile.bindings == {
            "left": Action.NEXT,
            "center": Action.PLAY_PAUSE,
            "right": Action.NEXT,
        }
        assert profile.touch_zones == (TouchZone("left", 0.0, 0.5),)

    def test_from_dict_partial_bindings_keeps_the_zone_defaults(self) -> None:
        """The 2026-12-30 frame case: the shipped profile lists only the button
        bindings next to its touch zones. Replacing the defaults left every tap
        bound to nothing -- the events arrived, the router found no action and
        dropped them in silence -- so a partial block must merge instead."""
        profile = DeviceProfile.from_dict(
            {
                "backend": ["tphat", "touch"],
                "display_width": 1024,
                "bindings": {"Enter": "next", "Back": "prev"},
            }
        )
        assert profile.bindings["Enter"] is Action.NEXT  # explicit, wins
        assert profile.bindings["left"] is Action.PREV  # zone defaults survive
        assert profile.bindings["center"] is Action.PLAY_PAUSE
        assert profile.bindings["right"] is Action.NEXT
        router = EventRouter(profile)
        # a tap in the left zone routes to an action, not to silence
        assert router.route(Event(button=None, x=100.0, t=0.0)) is Action.PREV

    def test_from_dict_unknown_backend(self) -> None:
        with pytest.raises(ValueError):
            DeviceProfile.from_dict({"backend": "keyboard"})

    def test_tphat_wifi_key_is_a_long_press(self) -> None:
        """D does double duty: a short press shows the QR, holding it
        re-provisions Wi-Fi; the routing picks one per press. C is the event
        key (a short press only -- the owner moved the Wi-Fi hold off C on
        2026-12-30 so that C stays the event key)."""
        profile = tphat_profile()
        assert profile.long_bindings["D"] is Action.WIFI_AP
        assert profile.bindings["D"] is Action.QR
        assert profile.bindings["C"] is Action.FOCUS_EVENT
        assert profile.hold_ms == 1500

    def test_navigation_keys_jump_on_a_hold(self) -> None:
        """Inside a focused event a held Back/Enter jumps to the event's first
        /last photo; the short press keeps stepping (Back = prev, Enter =
        next), so one key serves both."""
        profile = tphat_profile()
        assert profile.long_bindings["Back"] is Action.FIRST
        assert profile.long_bindings["Enter"] is Action.LAST
        assert profile.bindings["Back"] is Action.PREV
        assert profile.bindings["Enter"] is Action.NEXT

    def test_from_dict_long_bindings_and_hold(self) -> None:
        profile = DeviceProfile.from_dict(
            {
                "backend": "tphat",
                "hold_ms": 2000,
                "long_bindings": {"C": "wifi_ap"},
            }
        )
        assert profile.hold_ms == 2000
        assert profile.long_bindings["C"] is Action.WIFI_AP

    def test_bad_debounce_rejected(self) -> None:
        with pytest.raises(ValueError):
            DeviceProfile(backend=Backend.TPHAT, debounce_ms=-1)

    def test_bad_hold_rejected(self) -> None:
        with pytest.raises(ValueError):
            DeviceProfile(backend=Backend.TPHAT, hold_ms=-1)

    def test_bad_zone_rejected(self) -> None:
        with pytest.raises(ValueError):
            TouchZone("bad", 0.5, 0.2)  # lo >= hi

    def test_from_dict_two_backends(self) -> None:
        profile = DeviceProfile.from_dict(
            {
                "backend": ["tphat", "touch"],
                "display_width": 1024,
                "touch_device": "/dev/input/event1",
            }
        )
        assert profile.backends == (Backend.TPHAT, Backend.TOUCH)
        assert profile.touch_device == "/dev/input/event1"
        # the defaults of both backends merge (buttons and zone names coexist)
        assert profile.bindings["Enter"] is Action.NEXT
        assert profile.bindings["left"] is Action.PREV
        assert profile.bindings["center"] is Action.PLAY_PAUSE


class TestEventRouter:
    def test_button_maps_to_action(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=0))
        assert router.route(Event(button="Enter", t=0.0)) is Action.NEXT
        assert router.route(Event(button="Back", t=1.0)) is Action.PREV

    def test_tap_maps_through_zone(self) -> None:
        router = EventRouter(touch_profile(debounce_ms=0, display_width=900))
        assert router.route(Event(button=None, x=100.0, t=0.0)) is Action.PREV  # left
        assert router.route(Event(button=None, x=450.0, t=1.0)) is Action.PLAY_PAUSE
        assert router.route(Event(button=None, x=800.0, t=2.0)) is Action.NEXT

    def test_unmapped_button_is_ignored(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=0))
        assert router.route(Event(button="E", t=0.0)) is None  # no binding at all

    def test_debounce_ignores_rapid_repeats(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=300))
        assert router.route(Event(button="Enter", t=0.0)) is Action.NEXT
        assert router.route(Event(button="Enter", t=0.1)) is None  # too soon
        assert router.route(Event(button="Enter", t=0.29)) is None
        assert router.route(Event(button="Enter", t=0.3)) is Action.NEXT  # window passed

    def test_debounce_window_measured_from_last_action(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=300))
        router.route(Event(button="Enter", t=0.0))  # accepted at t=0
        router.route(Event(button="Back", t=0.1))  # debounced, does NOT reset the window
        assert router.route(Event(button="Back", t=0.3)) is Action.PREV  # 0.3 - 0.0 >= 0.3

    def test_tap_outside_all_zones_is_ignored(self) -> None:
        router = EventRouter(touch_profile(debounce_ms=0))
        # a single zone covering only [0, 0.5); a tap at 0.9 falls outside
        router.profile.touch_zones = (TouchZone("left", 0.0, 0.5),)
        assert router.route(Event(button=None, x=800.0, t=0.0)) is None

    def test_long_press_wifi_key(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=0, hold_ms=1500))
        # C is the event key: a short press focuses the photo on screen's event
        assert router.route(Event(button="C", t=0.0, held_s=0.5)) is Action.FOCUS_EVENT
        # ... holding D at least hold_ms re-provisions the network ...
        assert router.route(Event(button="D", t=10.0, held_s=1.5)) is Action.WIFI_AP
        # ... and so does any longer hold.
        assert router.route(Event(button="D", t=20.0, held_s=3.0)) is Action.WIFI_AP

    def test_hold_below_threshold_is_a_short_press(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=0, hold_ms=1500))
        # just under the threshold: D's short press (the QR), not the Wi-Fi key
        assert router.route(Event(button="D", t=0.0, held_s=1.4)) is Action.QR

    def test_long_press_without_a_long_binding_falls_through(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=0, hold_ms=1500))
        # A has only a short binding; holding it still plays/pauses. (The
        # navigation keys used to stand in here; they have long bindings now.)
        assert router.route(Event(button="A", t=0.0, held_s=2.0)) is Action.PLAY_PAUSE

    def test_a_hold_runs_the_navigation_jump(self) -> None:
        router = EventRouter(tphat_profile(debounce_ms=0, hold_ms=1500))
        # held Back/Enter jump to the focused event's ends ...
        assert router.route(Event(button="Back", t=0.0, held_s=2.0)) is Action.FIRST
        assert router.route(Event(button="Enter", t=10.0, held_s=2.0)) is Action.LAST
        # ... a plain press still steps
        assert router.route(Event(button="Enter", t=20.0, held_s=0.1)) is Action.NEXT

    def test_touch_tap_is_never_a_long_press(self) -> None:
        router = EventRouter(touch_profile(debounce_ms=0))
        # a tap has held_s 0.0 and the touch profile has no long-press bindings
        assert router.profile.long_bindings == {}
        assert router.route(Event(button=None, x=100.0, t=0.0)) is Action.PREV


class FakeBackend:
    def __init__(self, events: list[Event]) -> None:
        self._events = events
        self.closed = False

    def events(self) -> Iterator[Event]:
        yield from self._events

    def close(self) -> None:
        self.closed = True


class ThrowingExecutor:
    def __init__(self, fail_on: Action) -> None:
        self.seen: list[Action] = []
        self._fail_on = fail_on

    def execute(self, action: Action) -> None:
        self.seen.append(action)
        if action is self._fail_on:
            raise RuntimeError("engine busy")


class TestDaemonLoop:
    def test_runs_routed_actions_in_order(self) -> None:
        profile = tphat_profile(debounce_ms=0)
        backend = FakeBackend(
            [Event(button="Enter", t=0.0), Event(button="Back", t=1.0), Event(button="A", t=2.0)]
        )
        executor = RecordingExecutor()
        run(profile, backend=backend, executor=executor)
        assert executor.seen == [Action.NEXT, Action.PREV, Action.PLAY_PAUSE]
        assert backend.closed  # the backend is always released

    def test_a_failing_action_does_not_stop_the_daemon(self) -> None:
        profile = tphat_profile(debounce_ms=0)
        backend = FakeBackend([Event(button="Enter", t=0.0), Event(button="Back", t=1.0)])
        executor = ThrowingExecutor(fail_on=Action.NEXT)
        run(profile, backend=backend, executor=executor)
        assert executor.seen == [Action.NEXT, Action.PREV]  # kept going after the failure

    def test_debounced_events_never_reach_the_executor(self) -> None:
        profile = tphat_profile(debounce_ms=300)
        backend = FakeBackend([Event(button="Enter", t=0.0), Event(button="Enter", t=0.1)])
        executor = RecordingExecutor()
        run(profile, backend=backend, executor=executor)
        assert executor.seen == [Action.NEXT]

    def test_presses_are_dropped_while_the_access_point_is_up(self) -> None:
        # During AP mode the slideshow is down; only the Wi-Fi key -- which
        # toggles the AP back off -- is acted on. Every other press is dropped
        # instead of queued: a queued press is what replayed in a burst when a
        # blocked session finally returned (the 2026-12-31 finding).
        profile = tphat_profile(debounce_ms=0, hold_ms=1500)
        backend = FakeBackend(
            [
                Event(button="Enter", t=0.0),  # next -- dropped (AP up)
                Event(button="D", t=1.0, held_s=2.0),  # wifi_ap -- the cancel
                Event(button="Back", t=2.0),  # prev -- dropped
            ]
        )
        executor = RecordingExecutor()
        executor.ap_active = True
        run(profile, backend=backend, executor=executor)
        assert executor.seen == [Action.WIFI_AP]

    def test_short_press_of_the_wifi_key_also_toggles_the_access_point(self) -> None:
        # The owner expected both a short and a long press of the Wi-Fi key to
        # leave AP mode (2026-12-31 finding): the hold distinction exists to
        # keep the key's normal action (the QR) out of the way, and there is
        # nothing else to do while a session runs -- so the short press of the
        # key whose *long* binding is wifi_ap toggles the AP back down too.
        profile = tphat_profile(debounce_ms=0, hold_ms=1500)
        backend = FakeBackend(
            [
                Event(button="D", t=0.0, held_s=0.1),  # short press -> qr, but AP up
                Event(button="Enter", t=1.0),  # next -- dropped (AP up)
                Event(button="C", t=2.0, held_s=0.1),  # another non-wifi key -- dropped
            ]
        )
        executor = RecordingExecutor()
        executor.ap_active = True
        run(profile, backend=backend, executor=executor)
        # the short press became wifi_ap (the cancel); the others were dropped
        assert executor.seen == [Action.WIFI_AP]


class TestDaemonLoopAll:
    def test_consumes_every_backend_until_all_are_done(self) -> None:
        profile = DeviceProfile(
            backend=Backend.TPHAT, extra_backends=(Backend.TOUCH,), debounce_ms=0
        )
        buttons = FakeBackend([Event(button="Enter", t=0.0)])
        touch = FakeBackend([Event(button=None, x=100.0, t=1.0)])  # left zone
        executor = RecordingExecutor()
        run_all(profile, backends=[buttons, touch], executor=executor)
        assert sorted(action.value for action in executor.seen) == ["next", "prev"]
        assert buttons.closed and touch.closed  # both released
