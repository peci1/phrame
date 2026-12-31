"""The phrame_captions plugin glue against real converted photos (FR-5).

Uses the engine's ``make_photo`` fixture: a real image on disk in a real
``PhotoFile``, so ``postprocess_photo`` runs exactly as it does on the frame
(open the stored photo, turn it upright, draw, turn it back, save).
"""

from __future__ import annotations

import dataclasses
import logging
from datetime import datetime

import pytest
from epiframe.config.property import ConfigError
from epiframe.photos.model import Photo
from epiframe.plugins.base import PhotoFile
from epiframe.plugins.testing import check_plugin
from PIL import Image, ImageChops

import plugins.phrame_captions._plugin as captions_module

TAKEN = datetime(2026, 7, 12, 14, 30)  # in the past: clamp_future leaves it alone


def with_photo(photo: PhotoFile, photo_id: str, taken: datetime | None) -> PhotoFile:
    """A copy of ``photo`` carrying a specific :class:`Photo` (or ``None``)."""
    source = None if taken is None else Photo(photo_id, "Local", taken)
    return dataclasses.replace(photo, photo=source)


def test_plugin_passes_the_engine_kit_checks(phrame_plugin):
    check_plugin(phrame_plugin("phrame_captions"))


def test_caption_event_date_come_from_date_and_folder(phrame_plugin, make_photo):
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "wedding_2026/IMG.jpg", TAKEN)
    # the event sits left, the date right; the folder below the root is the event
    assert plugin.caption_event_date(photo) == ("wedding_2026", "12. 7. 2026")


def test_caption_strips_the_local_root(phrame_plugin, make_photo, global_config):
    # the engine gives a local photo its full path as id; the folders above the
    # configured local root (home, the user) must not become the event -- that
    # was the "pi" caption on the bench. The subpath below the root is the
    # event, person first ("Martin - Slovensko"), like the old captions.
    global_config.set("local_path", "/home/pi/photos-orig")
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(
        make_photo(display="hdmi"), "/home/pi/photos-orig/Martin/Slovensko/a.jpg", TAKEN
    )
    assert plugin.caption_event_date(photo) == ("Martin - Slovensko", "12. 7. 2026")


def test_caption_without_root_event_is_date_only(phrame_plugin, make_photo, global_config):
    # a photo directly in the local folder carries no event: the date alone
    global_config.set("local_path", "/home/pi/photos-orig")
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "/home/pi/photos-orig/a.jpg", TAKEN)
    assert plugin.caption_event_date(photo) == ("", "12. 7. 2026")


def test_caption_uses_the_indexed_event(phrame_plugin, make_photo):
    # A Drive id carries no folders, so the path derivation finds nothing: the
    # event the ordering plugin curated (the index's event column) is the only
    # source of the event name -- without it the Drive captions showed a bare
    # date (the owner's "no burnt-in captions" finding, 2026-12-31).
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "1-9gvzKivydrb7s6EWki3SwRgZCGHYADg", TAKEN)
    indexed = dataclasses.replace(photo.photo, source="Drive", event="Martin - Izrael")
    assert plugin.caption_event_date(dataclasses.replace(photo, photo=indexed)) == (
        "Martin - Izrael",
        "12. 7. 2026",
    )


def test_the_indexed_event_wins_over_the_folder_derivation(phrame_plugin, make_photo):
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "wedding_2026/IMG.jpg", TAKEN)
    indexed = dataclasses.replace(photo.photo, event="Curated name")
    assert plugin.caption_event_date(dataclasses.replace(photo, photo=indexed)) == (
        "Curated name",
        "12. 7. 2026",
    )


def test_caption_event_date_without_metadata_are_empty(phrame_plugin, make_photo):
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "ignored.jpg", None)
    assert plugin.caption_event_date(photo) == ("", "")


def test_postprocess_draws_the_caption(phrame_plugin, make_photo):
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "wedding_2026/IMG.jpg", TAKEN)
    # a flat background so any change is the caption
    Image.new("RGB", (photo.width, photo.height), (128, 128, 128)).save(photo.path)
    before = Image.open(photo.path).copy()

    plugin.postprocess_photo(photo)

    after_image = Image.open(photo.path)
    assert after_image.size == (photo.width, photo.height)  # orientation round-trips
    assert ImageChops.difference(before, after_image).getbbox() is not None  # caption burned in


def test_postprocess_without_metadata_keeps_the_photo(phrame_plugin, make_photo):
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "ignored.jpg", None)
    Image.new("RGB", (photo.width, photo.height), (128, 128, 128)).save(photo.path)
    before = Image.open(photo.path).copy()

    plugin.postprocess_photo(photo)

    after_image = Image.open(photo.path)
    assert ImageChops.difference(before, after_image).getbbox() is None  # untouched


def test_postprocess_handles_a_vertical_panel(phrame_plugin, make_photo):
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi", vertical=True), "wedding_2026/IMG.jpg", TAKEN)
    Image.new("RGB", (photo.width, photo.height), (128, 128, 128)).save(photo.path)
    before = Image.open(photo.path).copy()

    plugin.postprocess_photo(photo)

    after_image = Image.open(photo.path)
    assert after_image.size == (photo.width, photo.height)
    assert ImageChops.difference(before, after_image).getbbox() is not None


def test_a_caption_failure_is_logged_once(phrame_plugin, make_photo, monkeypatch, caplog):
    # a caption that cannot be drawn is a fact about the machine (e.g. its
    # FreeType is too old for Pillow's _imagingft), not about one photo: the
    # first failure is logged with its traceback, the rest stay out of the
    # journal -- a full pre-convert pass converts hundreds of photos and must
    # not log the same error per photo
    def broken_draw(*args, **kwargs):
        raise RuntimeError("font engine too old")

    monkeypatch.setattr(captions_module, "draw_caption", broken_draw)
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "wedding_2026/IMG.jpg", TAKEN)
    Image.new("RGB", (photo.width, photo.height), (128, 128, 128)).save(photo.path)

    with caplog.at_level(logging.WARNING):
        plugin.postprocess_photo(photo)
        plugin.postprocess_photo(photo)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "caption not drawn" in warnings[0].getMessage()
    # the photo survived without its caption (the slideshow keeps showing)
    assert Image.open(photo.path).size == (photo.width, photo.height)


def test_a_conversion_output_pillow_cannot_open_keeps_the_photo(phrame_plugin, make_photo):
    # a conversion output Pillow cannot open (a corrupt conversion, a machine
    # fault) must not fail the whole conversion: the photo is kept as the
    # conversion made it, without the caption. Raising here would fail the
    # conversion and record a healthy photo as failed for good -- the failed
    # state is never retried (ADR 0017)
    plugin = phrame_plugin("phrame_captions")
    photo = with_photo(make_photo(display="hdmi"), "wedding_2026/IMG.jpg", TAKEN)
    photo.path.write_bytes(b"not an image")

    plugin.postprocess_photo(photo)  # must not raise

    assert photo.path.read_bytes() == b"not an image"  # left as it was


def test_bad_position_rejected(phrame_plugin):
    plugin = phrame_plugin("phrame_captions")
    plugin.config.set("position", "middle")
    with pytest.raises(ConfigError):
        plugin.config.check()


def test_bad_font_size_rejected(phrame_plugin):
    plugin = phrame_plugin("phrame_captions")
    plugin.config.set("font_size", "0")
    with pytest.raises(ConfigError):
        plugin.config.check()


def test_exif_moment_reads_the_shooting_date(tmp_path):
    # the conversion output lost its EXIF (ImageMagick strips it) and the file
    # mtime says nothing when the originals are re-uploaded: the caption reads
    # the date from the original photo
    path = tmp_path / "a.jpg"
    Image.new("RGB", (8, 8), "white").save(path, "JPEG")
    assert captions_module.exif_moment(path) is None  # no EXIF at all
    exif = Image.Exif()
    exif[306] = "2013:03:12 09:53:00"
    Image.new("RGB", (8, 8), "white").save(path, "JPEG", exif=exif.tobytes())
    assert captions_module.exif_moment(path) == datetime(2013, 3, 12, 9, 53)
