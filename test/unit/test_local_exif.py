"""The local scan stamps photos with their own EXIF date (engine patch 0029).

The single-event walk orders by the index's ``created``; the scan used to stamp
it with the file modification time, so a library copied in bulk ordered by copy
time. The scan now reads EXIF ``DateTimeOriginal`` (then ``DateTimeDigitized``,
then ``DateTime``), with the modification time as the fallback for the files
that carry no usable date.

* a photo with an EXIF date is stamped with it, not with its mtime;
* the fallback chain is DateTimeOriginal -> DateTimeDigitized -> DateTime;
* a file without a date -- not an image at all, a corrupt tag, an odd shape --
  keeps the modification time, which is what the scan used anyway;
* the settings string carries an ``exif`` marker, so the frames indexed before
  the change rescan once and pick the EXIF dates up.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from epiframe.core.media_types import EXTENSIONS
from epiframe.sources.local import LocalSource, exif_created
from PIL import Image

# the EXIF date tags the scan reads, in order
TAG_ORIGINAL = 36867
TAG_DIGITIZED = 36868
TAG_DATE_TIME = 306

MTIME = datetime(2026, 12, 30, 10, 0, 0)  # the bulk-copy time; must lose


def write_photo(path: Path, tags: dict[int, str] | None = None, *, image: bool = True) -> None:
    """A photo file, with the given EXIF tags (or none), stamped with MTIME."""
    if image:
        img = Image.new("RGB", (4, 4), "white")
        exif = img.getexif()
        for tag, value in (tags or {}).items():
            exif[tag] = value
        img.save(path, exif=exif)
    else:
        path.write_bytes(b"not a jpeg")
    stamp = MTIME.timestamp()
    os.utime(path, (stamp, stamp))


def source(folder: Path) -> LocalSource:
    return LocalSource(str(folder), True, EXTENSIONS)


def test_a_photo_is_stamped_with_its_own_exif_date(tmp_path: Path) -> None:
    path = tmp_path / "20190504.jpg"
    write_photo(path, {TAG_ORIGINAL: "2019:05:04 03:02:01"})
    (photo,) = list(source(tmp_path).photos())
    assert photo.created == datetime(2019, 5, 4, 3, 2, 1)


def test_the_fallback_chain_is_original_digitized_then_datetime(tmp_path: Path) -> None:
    digitized = tmp_path / "digitized.jpg"
    write_photo(digitized, {TAG_DIGITIZED: "2015:01:02 03:04:05"})
    (first,) = list(source(tmp_path).photos())
    assert first.created == datetime(2015, 1, 2, 3, 4, 5)

    plain = tmp_path / "plain.jpg"
    write_photo(plain, {TAG_DATE_TIME: "2001:02:03 04:05:06"})
    (second,) = [p for p in source(tmp_path).photos() if p.id.endswith("plain.jpg")]
    assert second.created == datetime(2001, 2, 3, 4, 5, 6)


def test_a_photo_without_a_usable_date_keeps_the_modification_time(tmp_path: Path) -> None:
    # not an image at all, and an image with a tag shape no parser knows
    write_photo(tmp_path / "raw.jpg", image=False)
    write_photo(tmp_path / "odd.jpg", {TAG_ORIGINAL: "yesterday-ish"})
    dates = {photo.id: photo.created for photo in source(tmp_path).photos()}
    expected = MTIME
    for photo_id, created in dates.items():
        assert created == expected, photo_id


def test_exif_created_returns_none_for_every_fallback(tmp_path: Path) -> None:
    assert exif_created(str(tmp_path / "missing.jpg")) is None
    plain = tmp_path / "plain.txt"
    plain.write_bytes(b"text")
    assert exif_created(str(plain)) is None
    no_tags = tmp_path / "no-tags.jpg"
    write_photo(no_tags)
    assert exif_created(str(no_tags)) is None


def test_the_scan_settings_carry_the_exif_marker(tmp_path: Path) -> None:
    # the marker is what makes the frames indexed before the change rescan once
    assert source(tmp_path).settings.endswith("|exif")
