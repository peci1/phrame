"""The phrame_ordering plugin glue: config validation and the policy factory."""

from __future__ import annotations

from datetime import timedelta

import pytest
from epiframe.config.property import ConfigError
from epiframe.plugins.testing import check_plugin


def test_plugin_passes_the_engine_kit_checks(phrame_plugin):
    plugin = phrame_plugin("phrame_ordering")
    check_plugin(plugin)  # metadata, requires, configuration valid


def test_policy_from_the_committed_config(phrame_plugin):
    config = phrame_plugin("phrame_ordering").policy_config()
    assert config.cycle_fast == timedelta(seconds=15)
    assert config.batch_fast == 5
    assert config.batch_slow == 3
    assert config.batch_swing == 2
    assert config.recent_bonus == 2
    assert config.window_capacity == 64
    assert config.weights.recency_half_life.days == 120
    assert config.weights.novelty_batches == 3
    assert config.weights.recency_floor == 0.25
    assert config.weights.fresh_window == timedelta(days=7)
    assert config.weights.fresh_share == 0.5
    assert config.rules.ignore == frozenset({"dcim", "photos"})
    assert config.rules.depth == "path"
    assert config.rules.overrides == {}


def test_mode_recency_random_defers_to_the_engine(phrame_plugin):
    plugin = phrame_plugin("phrame_ordering")
    plugin.config.set("mode", "recency_random")
    assert plugin.policy() is None


def test_disabled_plugin_has_no_policy(phrame_plugin):
    plugin = phrame_plugin("phrame_ordering")
    plugin.config.set("is_enabled", "0")
    assert plugin.policy() is None


def test_enabled_plugin_yields_a_policy(phrame_plugin):
    assert phrame_plugin("phrame_ordering").policy() is not None


def test_bad_run_lengths_rejected(phrame_plugin):
    plugin = phrame_plugin("phrame_ordering")
    plugin.config.set("batch_slow", "0")
    with pytest.raises(ConfigError):
        plugin.config.check()


def test_chronological_order_defers_to_the_engine(phrame_plugin, global_config):
    """The TPhat's random/linear key turns the engine's randomise filter off;
    the plugin then stops drawing and the engine walks the photos in order."""
    plugin = phrame_plugin("phrame_ordering")
    assert plugin.policy() is not None
    global_config.set("randomize", "0")
    assert plugin.policy() is None


def test_the_slide_interval_reaches_the_policy(phrame_plugin, global_config):
    """The run length depends on how long a photo stays on screen, so the
    engine's own interval must reach the policy."""
    plugin = phrame_plugin("phrame_ordering")
    global_config.set("slide_interval", "7")
    assert plugin.policy_config().cycle == timedelta(seconds=7)


def test_bad_depth_rejected(phrame_plugin):
    plugin = phrame_plugin("phrame_ordering")
    plugin.config.set("event_depth", "middle")
    with pytest.raises(ConfigError):
        plugin.config.check()
