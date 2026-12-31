"""phrame_captions — burn the date and event name into the photo (FR-5).

The caption reads ``<date> · <event>`` (a place part is reserved for EXIF GPS,
off by default). The date is the photo's indexed date: for Google Drive that is
already the EXIF ``DateTimeOriginal`` (the Drive source extracts it), for local
and SMB photos it is the file time until the index learns to carry EXIF dates.

It hooks the engine's existing ``postprocess_photo`` — the overlay pass run on
the converted photo just before it is shown — so **no engine patch is needed**
(unlike ordering). The caption is drawn upright inside the panel's safe margins,
then turned back to the stored orientation, exactly like the engine's weather
stamp. Its placement follows the photo (:mod:`.layout`): a landscape photo keeps
its full size and carries the caption as one line -- event left, date right -- on
a translucent stripe across the panel; a portrait one has the event's levels
written one per line over the photo.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from epiframe.config.property import ConfigProperty, PropertyType
from epiframe.photos.model import Photo
from epiframe.plugins.base import PhotoFile
from epiframe.plugins.base import Plugin as PluginBase
from epiframe.processing.orientation import Orientation
from PIL import Image

from ..phrame_common.dates import clamp_future, format_day, parse_exif_datetime
from ..phrame_common.event import (
    EventRules,
    check_depth,
    event_from_path,
    relative_to_root,
    rules_from_config,
)
from ..phrame_common.roots import local_roots, root_of
from .layout import Layout, choose_layout
from .style import CaptionStyle, draw_caption

_LOGGER = logging.getLogger(__name__)

# EXIF tags of the shooting date, in the order the caption prefers them
_EXIF_DATETIME_ORIGINAL = 36867
_EXIF_DATETIME = 306
_EXIF_IFD = 0x8769


def exif_moment(path: Path) -> datetime | None:
    """The shooting date (EXIF ``DateTimeOriginal``, else ``DateTime``) of the
    file at ``path``, or ``None``.

    The caption reads the date from the **original** photo, not from the
    conversion output: ImageMagick strips the EXIF block while converting, and
    the engine's ``created`` of a local photo is the file mtime -- which says
    nothing when the family re-uploads the originals.
    """
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            ifd = exif.get_ifd(_EXIF_IFD)
        raw = (ifd.get(_EXIF_DATETIME_ORIGINAL) if ifd else None) or exif.get(_EXIF_DATETIME)
    except Exception:
        return None
    return parse_exif_datetime(raw if isinstance(raw, str) else None)


class Plugin(PluginBase):
    name = "phrame captions"
    author = "Martin Pecka"
    description = "Burn the date and event name into the photo"
    site = "https://github.com/peci1/phrame"
    info = "GPL-3.0-or-later; part of the phrame product layer"
    requires = "2.5"

    # a caption that cannot be drawn is a fact about the machine (e.g. its
    # FreeType is too old for Pillow's _imagingft), not about one photo: the
    # first failure is logged with its traceback, the rest are silenced, so a
    # full pre-convert pass does not flood the journal with the same error
    _caption_error_logged: bool = False

    def settings(self) -> list[ConfigProperty]:
        return [
            *super().settings(),
            ConfigProperty("font_size", PropertyType.INTEGER, min_value=6),
            ConfigProperty("vertical", possible=["top", "bottom"]),
            ConfigProperty("layout", possible=["auto", "stripe", "overlay"]),
            ConfigProperty("position", possible=["left", "center", "right"]),
            ConfigProperty("font_color"),
            ConfigProperty("outline_color"),
            ConfigProperty("stroke_width", PropertyType.INTEGER, min_value=0),
            ConfigProperty("margin", PropertyType.INTEGER, min_value=0),
            ConfigProperty("line_spacing", PropertyType.INTEGER, min_value=0),
            ConfigProperty("bold", PropertyType.BOOLEAN),
            ConfigProperty("stripe_alpha", PropertyType.INTEGER, min_value=0, max_value=255),
            ConfigProperty("event_ignore", PropertyType.STRING_LIST, delimiter=","),
            ConfigProperty("event_depth", check=check_depth),
            ConfigProperty(
                "event_overrides", PropertyType.STRING_LIST, delimiter=",", not_empty=False
            ),
        ]

    def style(self) -> CaptionStyle:
        return CaptionStyle.from_config(self.config)

    def layout_override(self) -> Layout | None:
        """The configured layout, ``None`` for ``auto`` (decide per photo)."""
        value = self.config.get("layout")
        return None if value in (None, "", "auto") else Layout.from_config(value)

    def rules(self) -> EventRules:
        return rules_from_config(
            self.config.get("event_ignore"),
            self.config.get("event_depth"),
            self.config.get("event_overrides"),
        )

    def caption_event_date(
        self, photo: PhotoFile, taken: datetime | None = None
    ) -> tuple[str, str]:
        """The ``(event, date)`` caption parts of ``photo``.

        The event sits left, the date right (see :func:`draw_caption`); each is
        empty when unknown. ``taken`` overrides the shooting date (the EXIF of
        the original, read by the caller); without it the date is the photo's
        ``created``, clamped to the present. Both empty when the photo carries
        no metadata (the test-convert / convert commands).
        """
        source = photo.photo
        if source is None:
            return ("", "")
        # The event the ordering plugin curated -- the index's ``event`` column
        # -- wins: it knows every source, Drive included, whose ids carry no
        # folders. The path derivation is the fallback for a photo the ordering
        # hook has not synced yet.
        event = (source.event or "").strip()
        if not event:
            event = event_from_path(self.event_id(source), self.rules()) or ""
        moment = clamp_future(taken if taken is not None else source.created, datetime.now())
        date = format_day(moment) if moment else ""
        return (event.strip(), date)

    def event_id(self, source: Photo) -> str:
        """The photo id used for event derivation.

        A local photo's id is its full path, so the folders above the root of
        the folder its source reads (``home``, the user name) would otherwise be
        mistaken for event folders; strip that root first. Every configured
        folder is a source of its own (engine patch 0025), so each is stripped
        against its own. Remote sources carry source-specific ids and are passed
        through untouched.
        """
        root = root_of(local_roots(self.global_config), source.source)
        return relative_to_root(source.id, root)

    def is_local(self, source: Photo) -> bool:
        """Whether ``source`` is one of the folders the engine indexes locally.

        An SMB share counts once it is mounted and configured as a folder
        (engine patch 0025), and its originals carry the EXIF date like any
        other local file.
        """
        return root_of(local_roots(self.global_config), source.source) is not None

    def postprocess_photo(self, photo: PhotoFile) -> None:
        """Burn the caption into the converted photo, in place."""
        orientation = Orientation(horizontal=photo.horizontal, rotation=photo.rotation)
        try:
            with Image.open(photo.path) as stored:
                image = orientation.upright(stored)
            source = photo.photo
            taken = None
            if source is not None and self.is_local(source):
                # the original carries the EXIF date (the conversion stripped it)
                taken = exif_moment(Path(source.id))
            event, date = self.caption_event_date(photo, taken=taken)
            if event or date:
                style = self.style()
                layout = choose_layout(image, self.layout_override())
                draw_caption(image, event, date, style, photo.margins, layout)
        except Exception:
            # A caption that cannot be drawn must not stop the slideshow: show
            # the photo as the conversion made it and log why. On a frame whose
            # FreeType is too old for Pillow's _imagingft (Raspbian Stretch)
            # this is the difference between a dark screen and a photo; a
            # conversion output Pillow cannot open is the same kind of machine
            # fault -- raising here would fail the whole conversion and record
            # a healthy photo as failed for good (the failed state is never
            # retried, ADR 0017). The first failure carries the traceback; the
            # rest stay out of the journal (a full pre-convert pass would
            # otherwise log the same error per photo).
            if not self._caption_error_logged:
                self._caption_error_logged = True
                _LOGGER.warning(
                    "caption not drawn; showing the photo without it"
                    " (further failures are not logged)",
                    exc_info=True,
                )
            else:
                _LOGGER.debug("caption not drawn; showing the photo without it")
            return  # the file stays as the conversion made it
        orientation.stored(image).save(photo.path)
