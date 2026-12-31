"""Caption drawing (``phrame_captions/style.py``).

The caption is yellow text with a black stroke on a gray photo, so the drawn
ink is simply "pixels that are not the background". Positions are checked
against ``SafeMargins.bounds`` with a small tolerance for the stroke and
anti-aliasing.
"""

from __future__ import annotations

import pytest
from epiframe.processing.orientation import SafeMargins
from PIL import Image, ImageChops

from plugins.phrame_captions.style import CaptionStyle, Horizontal, Vertical, draw_caption

BG = (128, 128, 128)
TOLERANCE = 4  # stroke + anti-aliasing may bleed a couple of pixels


def make_image(width: int = 800, height: int = 480) -> Image.Image:
    return Image.new("RGB", (width, height), BG)


def ink_bbox(image: Image.Image) -> tuple[int, int, int, int] | None:
    """The bounding box of every pixel that is not the background."""
    background = Image.new("RGB", image.size, BG)
    # the bounding box of the non-black region of the difference = the ink
    return ImageChops.difference(image, background).convert("L").getbbox()


class TestDrawCaption:
    def test_caption_appears_in_the_top_safe_area_by_default(self) -> None:
        # the default look matches the original frames' captions: top edge
        image = make_image()
        margins = SafeMargins(left=40, top=30, right=40, bottom=30)
        style = CaptionStyle(margin=10)
        assert style.vertical is Vertical.TOP
        draw_caption(image, "Wedding", "12. 7. 2026", style, margins)
        left, top, right, bottom = margins.bounds(image.size, style.margin)
        box = ink_bbox(image)
        assert box is not None
        x0, y0, x1, y1 = box
        assert x0 >= left - TOLERANCE and x1 <= right + TOLERANCE
        assert y0 >= top - TOLERANCE and y1 <= bottom + TOLERANCE
        assert y1 < image.height // 2  # at the top, not the middle

    def test_vertical_bottom_appears_in_the_bottom_safe_area(self) -> None:
        image = make_image()
        margins = SafeMargins(left=40, top=30, right=40, bottom=30)
        style = CaptionStyle(vertical=Vertical.BOTTOM, margin=10)
        draw_caption(image, "Wedding", "12. 7. 2026", style, margins)
        left, top, right, bottom = margins.bounds(image.size, style.margin)
        box = ink_bbox(image)
        assert box is not None
        x0, y0, x1, y1 = box
        assert x0 >= left - TOLERANCE and x1 <= right + TOLERANCE
        assert y0 >= top - TOLERANCE and y1 <= bottom + TOLERANCE
        assert y0 > image.height // 2  # at the bottom, not the middle

    def test_no_text_draws_nothing(self) -> None:
        image = make_image()
        draw_caption(image, "", "", CaptionStyle(), SafeMargins())
        assert ink_bbox(image) is None

    def test_event_alone_hugs_the_left_edge(self) -> None:
        image = make_image()
        draw_caption(image, "Wedding", "", CaptionStyle(), SafeMargins())
        box = ink_bbox(image)
        assert box is not None
        assert box[0] < image.width // 4  # the event sits on the left

    def test_date_alone_hugs_the_right_edge(self) -> None:
        image = make_image()
        draw_caption(image, "", "12. 7. 2026", CaptionStyle(), SafeMargins())
        box = ink_bbox(image)
        assert box is not None
        assert box[2] > 3 * image.width // 4  # the date sits on the right

    def test_event_and_date_share_the_line(self) -> None:
        image = make_image()
        draw_caption(image, "Wedding", "12. 7. 2026", CaptionStyle(), SafeMargins())
        box = ink_bbox(image)
        assert box is not None
        # event on the left, date on the right: the ink spans most of the width
        assert box[0] < image.width // 4
        assert box[2] > 3 * image.width // 4

    def test_long_event_is_cut_and_stays_within_bounds(self) -> None:
        # an over-long event is truncated to leave room for the date; nothing
        # is drawn past the right edge (the cut itself is unit-tested in
        # test_caption.py against truncate_event)
        image = make_image()
        long_event = "Some Very Long Event Name " * 12
        draw_caption(image, long_event, "12. 7. 2026", CaptionStyle(), SafeMargins())
        box = ink_bbox(image)
        assert box is not None
        assert box[2] <= image.width  # stays on the image
        assert box[2] > image.width // 2  # and the date is still out there

    def test_tiny_safe_area_draws_nothing(self) -> None:
        image = make_image(width=100, height=80)
        # margins leave no room for a 32px caption
        margins = SafeMargins(left=40, top=30, right=40, bottom=30)
        draw_caption(image, "Wedding", "12. 7. 2026", CaptionStyle(margin=10), margins)
        assert ink_bbox(image) is None

    def test_unknown_position_rejected(self) -> None:
        with pytest.raises(ValueError):
            Horizontal.from_config("middle")

    def test_unknown_vertical_rejected(self) -> None:
        with pytest.raises(ValueError):
            Vertical.from_config("middle")
