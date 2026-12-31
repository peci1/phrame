"""Event grouping rules (``plugins/phrame_common/event.py``, ADR 0013)."""

from __future__ import annotations

import pytest

from plugins.phrame_common.event import (
    EventRules,
    event_from_path,
    fallback_event,
    relative_to_root,
    rules_from_config,
)


class TestEventFromPath:
    def test_deepest_folder_is_the_event(self) -> None:
        assert event_from_path("wedding_2026/IMG_1234.jpg", EventRules()) == "wedding_2026"

    def test_depth_levels(self) -> None:
        path = "2024/prague/trip.jpg"  # folders: 2024, prague; file: trip.jpg
        assert event_from_path(path, EventRules(depth=1)) == "2024"
        assert event_from_path(path, EventRules(depth=2)) == "prague"
        assert event_from_path(path, EventRules(depth="last")) == "prague"

    def test_shallow_path_falls_back_to_last(self) -> None:
        assert event_from_path("2024/trip.jpg", EventRules(depth=5)) == "2024"

    def test_depth_path_joins_all_folders(self) -> None:
        # the family's tree is person/event/...; the caption and the batch both
        # want the whole subpath ("Martin - Slovensko"), like the old captions
        rules = EventRules(depth="path")
        assert event_from_path("Martin/Slovensko/a.jpg", rules) == "Martin - Slovensko"
        assert event_from_path("Martin/a.jpg", rules) == "Martin"
        assert event_from_path("loose.jpg", rules) is None

    def test_path_depth_skips_ignored(self) -> None:
        rules = EventRules(ignore=frozenset({"dcim"}), depth="path")
        assert event_from_path("Martin/DCIM/a.jpg", rules) == "Martin"

    def test_ignored_folders_skipped(self) -> None:
        rules = EventRules(ignore=frozenset({"dcim", "photos"}))
        assert event_from_path("DCIM/100CANON/IMG.jpg", rules) == "100CANON"
        assert event_from_path("photos/hike/a.jpg", rules) == "hike"

    def test_override_wins(self) -> None:
        rules = EventRules(overrides={"trip": "Prague 2024"})
        assert event_from_path("2024/trip/a.jpg", rules) == "Prague 2024"

    def test_no_folder_gives_none(self) -> None:
        assert event_from_path("IMG.jpg", EventRules()) is None

    def test_invalid_depth_rejected(self) -> None:
        with pytest.raises(ValueError):
            EventRules(depth=0)
        with pytest.raises(ValueError):
            EventRules(depth="middle")


class TestFallbackEvent:
    def test_source_and_top_folder(self) -> None:
        assert fallback_event("hikes/day1/a.jpg", "Local") == "Local/hikes"

    def test_root_file_is_the_source(self) -> None:
        assert fallback_event("a.jpg", "Drive") == "Drive"


class TestRelativeToRoot:
    def test_strips_the_configured_root(self) -> None:
        # the engine's local source ids are the full paths as configured; the
        # folders above the root (home, the user) must not become events
        assert (
            relative_to_root("/home/pi/photos-orig/Martin/a.jpg", "/home/pi/photos-orig")
            == "Martin/a.jpg"
        )

    def test_trailing_slash_of_the_root(self) -> None:
        assert relative_to_root("/data/photos/a.jpg", "/data/photos/") == "a.jpg"

    def test_photo_at_the_root_has_no_folders(self) -> None:
        assert relative_to_root("/data/photos/a.jpg", "/data/photos") == "a.jpg"

    def test_other_paths_and_no_root_untouched(self) -> None:
        assert relative_to_root("/elsewhere/a.jpg", "/data/photos") == "/elsewhere/a.jpg"
        assert relative_to_root("Martin/a.jpg", None) == "Martin/a.jpg"


class TestRulesFromConfig:
    def test_parses_all_entries(self) -> None:
        rules = rules_from_config("DCIM, photos", "2", "trip=Prague 2024, x=y")
        assert rules.ignore == frozenset({"dcim", "photos"})
        assert rules.depth == 2
        assert rules.overrides == {"trip": "Prague 2024", "x": "y"}

    def test_empty_config_is_the_default(self) -> None:
        rules = rules_from_config("", "", "")
        assert rules.ignore == frozenset()
        assert rules.depth == "last"
        assert rules.overrides == {}

    def test_path_depth_parsed(self) -> None:
        assert rules_from_config("", "path", "").depth == "path"

    def test_bad_depth_raises(self) -> None:
        with pytest.raises(ValueError):
            rules_from_config("", "abc", "")
        with pytest.raises(ValueError):
            EventRules(depth="paths")
