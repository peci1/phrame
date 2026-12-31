"""phrame_ordering — event-batched ordering with deterministic prev/next.

The default selection mode of the phrame product (ADR 0013): runs of 5-10
photos from one event, chronological within the run; the next event is drawn
recency-weighted with novelty suppression; prev/next walk a recent window kept
in the service process.

Activation is the engine's ``select_photo`` hook (the fork's
``0008-ordering-hook`` commit, design in ADR 0014): on every photo
change the plugin groups the selection by event, draws from it and walks the
window. The photo change runs in the service process (engine patch
``0013-inprocess-update``), so the window lives in the process (``_WINDOW``
below) instead of crossing a subprocess boundary — no SD-card write and no
``/dev/shm`` file for the prev/next memory, ADR 0018. It survives photo
changes and resets when the service restarts or reboots. ``mode =
recency_random`` (or a disabled plugin) defers to the engine's own per-photo
random mode.
"""

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, NamedTuple

from epiframe.config.property import ConfigProperty, PropertyType
from epiframe.core.logs import get_logger
from epiframe.photos.model import Photo
from epiframe.plugins.base import Plugin as PluginBase

from ..phrame_common.event import (
    check_depth,
    derive_event,
    rules_from_config,
)
from ..phrame_common.exclusions import excluded_candidates, read_excluded
from ..phrame_common.focus import clear_focus, read_focus, write_current_event
from ..phrame_common.nav import clear_nav, read_nav
from ..phrame_common.roots import local_roots, root_of
from .policy import EventBatchPolicy, PolicyConfig, event_of, group_by_event
from .weights import Weights

log = get_logger("phrame_ordering")

if TYPE_CHECKING:
    from epiframe.photos.index import PhotoIndex
    from epiframe.photos.selection import Selection

# the prev/next window and the per-event cursors, held in the service process:
# the photo change runs here (engine patch 0013), so this module stays loaded
# across changes and the window persists without a file (ADR 0018)
_WINDOW: dict[str, str] = {}


class _Grouping(NamedTuple):
    """One cached grouping, and the key it was built for."""

    key: tuple
    groups: dict[str, list[Photo]]
    by_id: dict[str, Photo]
    #: the events left out of ``groups``, so the caller can end a focus on one
    excluded: frozenset[str]


# the event-grouped candidates, cached across photo changes: rebuilding (fetch
# every candidate and group it) costs seconds on a Zero W, while the selection
# only changes when the library, the conversion settings or the event rules
# change. Key = (conversion fingerprint, gated candidate count, event rules, the
# exclusion list); a matching key reuses the grouping (ADR 0014/0018). The
# exclusion list comes from its file on every change -- it is the one part of
# the key the owner can change from the phone -- so hiding an event takes effect
# on the next photo change, without a restart.
_GROUPS: _Grouping | None = None


def _without(
    groups: dict[str, list[Photo]], by_id: dict[str, Photo], excluded: frozenset[str]
) -> tuple[dict[str, list[Photo]], dict[str, Photo]]:
    """The grouping with ``excluded``'s events taken out.

    The photos of a hidden event leave the selection the policy draws from, not
    the library: the index keeps them, so showing the event again brings them
    back. They leave the id index too, so no photo of a hidden event can be
    reached by id while it is hidden.
    """
    if not excluded:
        return groups, by_id
    kept = {event: photos for event, photos in groups.items() if event not in excluded}
    visible = {photo.id for photos in kept.values() for photo in photos}
    return kept, {key: photo for key, photo in by_id.items() if key in visible}


class Plugin(PluginBase):
    name = "phrame ordering"
    author = "Martin Pecka"
    description = "Event-batched, recency-weighted ordering with deterministic prev/next"
    site = "https://github.com/peci1/phrame"
    info = "GPL-3.0-or-later; part of the phrame product layer"
    requires = "2.5"

    def settings(self) -> list[ConfigProperty]:
        return [
            *super().settings(),
            ConfigProperty("mode", possible=["event_batch", "recency_random"]),
            # the run length depends on the engine's own slide_interval, which
            # this plugin only reads (from the global config)
            ConfigProperty(
                "cycle_fast",
                PropertyType.INTEGER,
                min_value=1,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "batch_fast",
                PropertyType.INTEGER,
                min_value=1,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "batch_slow",
                PropertyType.INTEGER,
                min_value=1,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "batch_swing",
                PropertyType.INTEGER,
                min_value=0,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "recent_bonus",
                PropertyType.INTEGER,
                min_value=0,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "window",
                PropertyType.INTEGER,
                min_value=8,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "recency_half_life_days",
                PropertyType.INTEGER,
                min_value=1,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "event_novelty_batches",
                PropertyType.INTEGER,
                min_value=0,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "recency_floor",
                PropertyType.FLOAT,
                min_value=0.0,
                max_value=1.0,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "fresh_window_days",
                PropertyType.INTEGER,
                min_value=1,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty(
                "fresh_share",
                PropertyType.FLOAT,
                min_value=0.0,
                max_value=1.0,
                dependency="mode",
                dependency_value="event_batch",
            ),
            ConfigProperty("event_ignore", PropertyType.STRING_LIST, delimiter=","),
            ConfigProperty("event_depth", check=check_depth),
            ConfigProperty(
                "event_overrides", PropertyType.STRING_LIST, delimiter=",", not_empty=False
            ),
        ]

    def policy_config(self) -> PolicyConfig:
        """The policy configuration from this plugin's entries.

        Raises ``ValueError`` on values that do not make sense together; the
        engine reports it as a configuration problem like every other plugin
        config error.
        """
        config = self.config
        return PolicyConfig(
            cycle=timedelta(seconds=self.global_config.getint("slide_interval")),
            cycle_fast=timedelta(seconds=config.getint("cycle_fast")),
            batch_fast=config.getint("batch_fast"),
            batch_slow=config.getint("batch_slow"),
            batch_swing=config.getint("batch_swing"),
            recent_bonus=config.getint("recent_bonus"),
            window_capacity=config.getint("window"),
            rules=rules_from_config(
                config.get("event_ignore"),
                config.get("event_depth"),
                config.get("event_overrides"),
            ),
            weights=Weights(
                recency_half_life=timedelta(days=config.getint("recency_half_life_days")),
                novelty_batches=config.getint("event_novelty_batches"),
                recency_floor=float(config.get("recency_floor")),
                fresh_window=timedelta(days=config.getint("fresh_window_days")),
                fresh_share=float(config.get("fresh_share")),
            ),
            local_roots=local_roots(self.global_config),
        )

    def policy(self, focused: bool = False) -> EventBatchPolicy | None:
        """The configured event-batch policy.

        ``None`` -- the engine picks, and with ``Filtering.randomize`` off it
        walks the photos chronologically -- when the plugin is disabled, when
        ``mode`` is not ``event_batch``, or when the engine's randomise filter is
        off. That last case is what the input daemon's random/linear key toggles
        (``Action.RANDOM``): one engine setting decides whether photos are drawn
        at all, and the plugin only draws when they are.

        ``focused`` lifts the randomise condition: the owner explicitly asked to
        see one event (the phone's Sources tab), which is a request about *what*
        to show rather than about *how* photos are drawn, so it is honoured even
        in linear mode -- where the engine would otherwise walk the library in
        order and the visit would be invisible.
        """
        if not self.enabled or self.config.get("mode") != "event_batch":
            return None
        if not focused and not self.global_config.getint("randomize"):
            log.debug("ordering: Filtering.randomize is off, deferring to the engine")
            return None
        return EventBatchPolicy(self.policy_config())

    def select_photo(
        self,
        index: "PhotoIndex",
        selection: "Selection",
        failed: Photo | None,
        previous: bool = False,
    ) -> Photo | None:
        """The ordering policy's photo; ``None`` defers to the engine's pick.

        Restores the window/cursors from the process state (``_WINDOW`` — the
        photo change runs in the service process, engine patch 0013, so no file
        is needed and nothing is written to the SD card, ADR 0018), groups the
        current selection by event -- cached across changes and without the
        excluded ones, see :meth:`_grouped_candidates` -- and walks one step
        (``previous`` steps back). The state is written back after every step,
        so the window survives to the next photo change; a service restart or
        reboot resets it. Only the window and cursors are kept — the RNG state
        is not (the draw sequence needs no continuity).
        """
        # the owner's "show only this event" request from the phone's Sources
        # tab; read again on every change because the request is momentary
        focus = read_focus()
        policy = self.policy(focused=focus is not None)
        if policy is None:
            log.debug("ordering: disabled or recency_random, deferring to the engine")
            return None
        # a focus serves the photos of its event whatever their conversion
        # state: the pre-convert gate (``converted_under``) would otherwise hide
        # the photos of an event the watcher has not reconversioned yet (an older
        # event after a caption or layout change) and "play this event" would
        # find an empty group. The normal draw stays gated, so a photo change
        # never converts.
        groups, by_id, excluded = self._grouped_candidates(
            index, selection, ungated=focus is not None
        )
        policy.restore(dict(_WINDOW))
        if excluded:
            # a hidden event must not come back from the runs already drawn
            policy.drop_events(excluded)
        policy.load_groups(groups, by_id)
        if focus is not None and focus.event in excluded:
            # the event the owner is looking at alone has just been hidden: the
            # visit is over, and the library goes on without it
            log.info(f"ordering: the focused event '{focus.event or '(bez názvu)'}' is excluded")
            clear_focus()
            _WINDOW.pop("focus", None)
            _WINDOW.pop("focus_position", None)
            focus = None
        policy.set_focus(focus.event if focus is not None else None)
        # a one-shot "jump to the event's first/last photo" request (the web
        # UI's First/Last buttons, a held TPhat key); consumed here whatever
        # change carries it -- the button, or the interval landing on the same
        # moment. Without a focus it degrades to the normal step.
        photo: Photo | None = None
        nav = read_nav()
        if nav is not None:
            clear_nav()
            if focus is not None:
                photo = policy.jump(nav.kind)
                if photo is not None:
                    log.info(f"ordering: jumped to the {nav.kind} photo of '{focus.label}'")
        if photo is None:
            photo = policy.previous() if previous else policy.next()
            if photo is None and focus is not None:
                # the focused event cannot supply the photo -- it ran out
                # forwards or has none at all: end the visit instead of showing
                # nothing, and carry on with the whole library. Handing the
                # choice back to the engine would draw another event's photo
                # while the owner is watching one.
                clear_focus()
                policy.set_focus(None)
                if not self.global_config.getint("randomize"):
                    # linear mode: the owner asked for order, so the engine picks
                    return None
                # the library fallback draws converted photos: the focus
                # visit grouped without the pre-convert gate, so regroup
                # gated before stepping out of the event
                groups, by_id, _ = self._grouped_candidates(index, selection)
                policy.load_groups(groups, by_id)
                photo = policy.next()
                log.info("ordering: the focused event ran out, back to the library")
        if photo is not None:
            _WINDOW.clear()
            _WINDOW.update(policy.state())
            # what the main tab shows as "play this event" -- the same tmpfs
            # seam as the focus, so no engine endpoint and no SD-card write
            current = event_of(photo, policy.config.rules, policy.config.local_roots)
            # while the focused event is on screen, report where the drawn photo
            # stands in it, so the main tab shows the ordinal ("3 / 24") beside
            # the event's name. The policy's own focus is the source of truth: a
            # library draw, or a visit that ran out and stepped back to the
            # library, has no focus and reports no position.
            position = total = None
            focused = policy.focused_event()
            if focused is not None and focused == current:
                progress = policy.focus_progress()
                if progress is not None:
                    position, total = progress
            write_current_event(current, photo.id, position=position, total=total)
            log.debug(f"ordering: drew {photo.id}")
        return photo

    def _grouped_candidates(
        self, index: "PhotoIndex", selection: "Selection", ungated: bool = False
    ) -> tuple[dict[str, list[Photo]], dict[str, Photo], frozenset[str]]:
        """The event-grouped candidates without the excluded events, cached
        across photo changes.

        ``ungated`` drops the pre-convert gate (``converted_under``) from the
        selection: a focus serves the photos of its event whatever their
        conversion state, because the gate would otherwise hide the photos of an
        event the watcher has not reconversioned yet and "play this event" would
        find an empty group. The candidates stay deduplicated -- the signature
        condition applies to both queries -- while normal playback stays gated,
        so a photo change never converts.

        Fetching and grouping the whole selection costs seconds on a Zero W,
        but it only changes when the conversion fingerprint, the number of gated
        candidates (a photo added, removed or converted), the event rules or the
        exclusion list change. The key carries all four, so a matching key
        reuses the grouping and a changed one rebuilds it (ADR 0014/0018); the
        exclusion list is read from its file on every change, so hiding or
        showing an event on the phone takes effect at the next photo change
        rather than at the next restart.

        The cache holds the grouping *without* the excluded events, keyed by the
        exclusion list itself: showing an event again changes the key, so the
        next photo change rebuilds with it back. The photos of a hidden event
        leave the draw, not the library -- the index keeps them.

        The third value is the set of events left out, which the caller needs to
        end a focus on an event that was just hidden.
        """
        global _GROUPS
        config = self.policy_config()
        excluded = read_excluded()
        grouped = selection
        if ungated and getattr(selection, "converted_under", None) is not None:
            grouped = replace(selection, converted_under=None)
        key = (
            getattr(grouped, "converted_under", None),
            index.count(grouped),
            tuple(self.config.get("event_ignore") or ()),
            self.config.get("event_depth"),
            tuple(self.config.get("event_overrides") or ()),
            tuple(sorted(config.local_roots.items())),
            excluded,
        )
        if _GROUPS is not None and _GROUPS.key == key:
            return _GROUPS.groups, _GROUPS.by_id, _GROUPS.excluded
        groups, by_id = group_by_event(index.candidates(grouped), config.rules, config.local_roots)
        dropped = excluded_candidates(groups)
        groups, by_id = _without(groups, by_id, dropped)
        _GROUPS = _Grouping(key, groups, by_id, dropped)
        return groups, by_id, dropped

    def sync_events(self, index: "PhotoIndex", source: str) -> None:
        """Fill ``photos.event`` of ``source``'s photos so ordering groups by an
        indexed ``GROUP BY`` instead of re-deriving the event per photo.

        Runs right after the source synced (engine ``sync_events`` hook), in two
        passes. First the folder structure of the photos the hook has not filled
        yet (``event IS NULL``), so an unchanged library costs nothing (the SD
        card, ADR 0018): the event is the photo's folder structure below the
        source's root (the same rules the caption and the batch use, ADR 0013),
        and a photo with no derivable event -- one at the root of the folder --
        is stored as the empty string, a settled "no event", so it is not derived
        again. A remote source's photo id is an opaque cloud id, so it records
        each photo's folder path while it lists (``index.photo_paths``) and the
        event is derived from that path instead.

        Then inheritance: a photo still without an event takes the event of the
        duplicate that has one (engine patch 0027). The same picture indexed in
        a folder and in a flat cloud listing is one event, not a folder event
        plus an anonymous pile -- the draw, the Sources tab and the caption all
        read the indexed column, so one write fixes all three. Local folders
        sync before the cloud, so the duplicate with the event is there to take.
        """
        global _GROUPS
        config = self.policy_config()
        root = root_of(config.local_roots, source)
        missing = index.photos_missing_events(source)
        if missing:
            # the recorded folder path of the photo, or its id (a local id is
            # already a path; a remote id without a recorded path carries none)
            seeds = index.photo_paths(source)
            events: dict[str, str | None] = {
                photo_id: derive_event(seeds.get(photo_id, photo_id), config.rules, root) or ""
                for photo_id in missing
            }
            changed = index.set_events(source, events)
            if changed:
                _GROUPS = None
                log.debug(f"ordering: filled the events of {changed} new photos of '{source}'")
        inheritable = index.inheritable_events(source)
        if inheritable:
            changed = index.set_events(source, inheritable)
            if changed:
                # the grouping cache is keyed by the gated count and the config,
                # not by events (ADR 0014): a batch of changed events would sit
                # in the stale grouping -- the library still drawn as
                # "(bez názvu)" -- until the next photo is converted, so the
                # hook that changed the events drops the cache itself
                _GROUPS = None
                log.info(
                    f"ordering: inherited the events of {changed} photos"
                    f" of '{source}' from their duplicates"
                )
