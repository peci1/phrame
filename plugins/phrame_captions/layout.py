"""Which caption layout a photo gets (``layout.py``).

A landscape photo keeps its **full size** and the caption sits over it, one line
-- the event on the left, the date on the right -- on a translucent dark stripe
across the panel; a portrait photo has the event's hierarchical levels written
one per line at the top left, also over the photo. Which of the two a photo is
comes from the photo itself, not from the file's name: the engine's conversion
fits the photo into the panel and fills the rest with a flat colour, so the shape
of that colour-free rectangle tells us whether the photo is taller than it is
wide.

Pure image logic, no ``epiframe`` import.
"""

from __future__ import annotations

from enum import Enum

from PIL import Image, ImageChops

# a pixel counts as background only when it is within this of the corner colour:
# the letterbox is a flat fill, but JPEG leaves ringing near a hard edge
BACKGROUND_TOLERANCE = 16

# An earlier revision gave the landscape photo a black bar *reserved* at the top
# and shrank the photo below it. That look is now a stripe over the full-size
# photo; a frame still configured with the old name means the same thing.
_ALIASES = {"top_bar": "stripe"}


class Layout(Enum):
    """How the caption is placed on the panel."""

    OVERLAY = "overlay"  # portrait: over the photo, one event level per line
    STRIPED = "stripe"  # landscape: one line over the photo, on a dark stripe

    @classmethod
    def from_config(cls, value: str) -> Layout:
        try:
            return cls(_ALIASES.get(value, value))
        except ValueError:
            valid = ", ".join(member.value for member in cls)
            raise ValueError(f"Unknown caption layout {value!r} (use {valid})") from None


def content_bounds(image: Image.Image) -> tuple[int, int, int, int] | None:
    """The photo's rectangle inside the panel-sized conversion, ``None`` if it
    fills the panel (or the image is not a photo).

    The engine's conversion fits the photo into the panel and fills the rest
    with a flat colour, so the rectangle of pixels that differ from the corner
    colour *is* the photo.
    """
    if image.width < 4 or image.height < 4:
        return None
    gray = image.convert("L")
    corner = gray.getpixel((0, 0))
    background = Image.new("L", gray.size, corner)
    differ = ImageChops.difference(gray, background).point(
        lambda level: 255 if level > BACKGROUND_TOLERANCE else 0
    )
    return differ.getbbox()


def is_portrait(image: Image.Image) -> bool:
    """Whether the photo inside ``image`` is taller than it is wide."""
    bounds = content_bounds(image)
    if bounds is None:
        return False
    left, top, right, bottom = bounds
    return (bottom - top) > (right - left)


def choose_layout(image: Image.Image, override: Layout | None = None) -> Layout:
    """The layout for ``image``: a stripe for a landscape photo, an overlay for a
    portrait one. ``override`` wins, so a frame can force one look."""
    if override is not None:
        return override
    return Layout.OVERLAY if is_portrait(image) else Layout.STRIPED
