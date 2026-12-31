"""The caption layout: a striped one-line caption for a landscape photo, a stacked
overlay for a portrait one (``phrame_captions.layout``, ``phrame_captions.style``).

The images are synthetic panel-sized conversions -- a grey photo on the black
letterbox the engine fills -- which is exactly what the real ones look like to
:func:`~phrame_captions.layout.content_bounds`. Grey, not white: the caption's
yellow ink has to stand out from the photo for the placement assertions to mean
anything.
"""

from __future__ import annotations

from typing import cast

import pytest
from epiframe.processing.orientation import SafeMargins
from PIL import Image, ImageDraw

from plugins.phrame_captions.layout import (
    Layout,
    choose_layout,
    content_bounds,
    is_portrait,
)
from plugins.phrame_captions.style import (
    STRIPE_ALPHA,
    CaptionStyle,
    draw_caption,
)

PANEL = (1024, 600)
BLACK = (0, 0, 0)
PHOTO = (100, 100, 100)  # the photo; the caption's yellow is far brighter
INK_THRESHOLD = 160
# rows further apart than this are different lines; the real spacing between
# two caption lines is a line height plus line_spacing (~41 px), while a glyph
# sampled every seventh column can leave a few rows unlit inside one line
BAND_GAP = 8


def conversion(photo_box: tuple[int, int, int, int]) -> Image.Image:
    """A panel-sized conversion: a grey photo on the black letterbox."""
    image = Image.new("RGB", PANEL, BLACK)
    ImageDraw.Draw(image).rectangle(photo_box, fill=PHOTO)
    return image


# a 4:3 landscape photo and a 3:4 portrait one, both fitted into the panel
LANDSCAPE = conversion((112, 0, 911, 599))  # 800 x 600
PORTRAIT = conversion((287, 0, 736, 599))  # 450 x 600


def style() -> CaptionStyle:
    return CaptionStyle()


def ink_bands(image: Image.Image) -> list[tuple[int, int]]:
    """The caption's ink as runs of consecutive rows: one per drawn line.

    Sampling every seventh column keeps this fast; the caption's outline makes
    its ink unmistakable against the grey photo.
    """
    gray = image.convert("L")

    def row_is_inked(y: int) -> bool:
        # every seventh column: the caption's outline makes its ink unmistakable
        # against the grey photo, and this keeps the test fast
        brightest = max(cast(int, gray.getpixel((x, y))) for x in range(0, image.width, 7))
        return brightest > INK_THRESHOLD

    rows = [y for y in range(image.height) if row_is_inked(y)]
    bands: list[tuple[int, int]] = []
    for row in rows:
        if bands and row - bands[-1][1] <= BAND_GAP:
            bands[-1] = (bands[-1][0], row)
        else:
            bands.append((row, row))
    return bands


def grey(image: Image.Image, x: int, y: int) -> int:
    return cast(int, image.convert("L").getpixel((x, y)))


def _is_ink(image: Image.Image, x: int, y: int) -> bool:
    return grey(image, x, y) > INK_THRESHOLD


def ink_span(image: Image.Image) -> int:
    """How many rows the caption's ink covers, from its first to its last."""
    bands = ink_bands(image)
    return bands[-1][1] - bands[0][0] if bands else 0


# -- choosing the layout ----------------------------------------------------


class TestChoose:
    def test_the_photo_rectangle_is_the_letterbox_hole(self):
        assert content_bounds(LANDSCAPE) == (112, 0, 912, 600)

    def test_a_wider_photo_is_landscape(self):
        assert is_portrait(LANDSCAPE) is False

    def test_a_taller_photo_is_portrait(self):
        assert is_portrait(PORTRAIT) is True

    def test_a_photo_filling_the_panel_is_landscape(self):
        # no letterbox at all: nothing to measure, and the stripe layout works
        assert is_portrait(conversion((0, 0, 1023, 599))) is False

    def test_the_default_follows_the_photo(self):
        assert choose_layout(LANDSCAPE) is Layout.STRIPED
        assert choose_layout(PORTRAIT) is Layout.OVERLAY

    def test_an_override_wins(self):
        assert choose_layout(LANDSCAPE, Layout.OVERLAY) is Layout.OVERLAY
        assert choose_layout(PORTRAIT, Layout.STRIPED) is Layout.STRIPED

    def test_an_unknown_layout_is_rejected(self):
        with pytest.raises(ValueError, match="Unknown caption layout"):
            Layout.from_config("sideways")

    def test_the_old_top_bar_name_still_means_the_stripe(self):
        """A frame configured before the look changed must keep working."""
        assert Layout.from_config("top_bar") is Layout.STRIPED


# -- the stripe -------------------------------------------------------------


class TestStripe:
    def test_the_photo_keeps_its_full_size(self):
        """The point of the change: nothing is reserved, so the photo is not
        shrunk to make room for the caption -- it still starts at the same
        column below the caption, as it did before."""
        image = LANDSCAPE.copy()
        draw_caption(
            image, "Martin - ČR - Kunžak", "16. 12. 2020", style(), SafeMargins(), Layout.STRIPED
        )
        row = PANEL[1] - 10  # below the caption band
        assert next(x for x in range(PANEL[0]) if grey(image, x, row) == PHOTO[0]) == 112

    def test_the_band_darkens_the_whole_panel_width(self):
        """The band spans the panel, not just the words: a bright sky under the
        text stays readable, and the band reads as one stripe across the photo."""
        image = LANDSCAPE.copy()
        draw_caption(image, "Martin", "16. 12. 2020", style(), SafeMargins(), Layout.STRIPED)
        # sampled inside the photo, clear of the black letterbox
        band = [y for y in range(PANEL[1]) if grey(image, 512, y) < PHOTO[0] - 8]
        assert band, "the caption darkened nothing"
        # and it reaches both edges of the panel, so it is one stripe across the
        # photo and not a plate behind the words
        darkened = [x for y in band for x in range(0, PANEL[0], 8) if grey(image, x, y) < 92]
        assert min(darkened) < 130, "the band stops short of the left edge"
        assert max(darkened) > 890, "the band stops short of the right edge"

    def test_the_band_is_translucent_not_opaque(self):
        """40 % black: the photo is still recognisable through it."""
        image = LANDSCAPE.copy()
        draw_caption(image, "Martin", "16. 12. 2020", style(), SafeMargins(), Layout.STRIPED)
        band = [y for y in range(PANEL[1]) if grey(image, 512, y) < PHOTO[0] - 8]
        level = grey(image, 512, band[len(band) // 2])  # a row of the band, off the text
        # roughly 0.6 * the photo's grey, well clear of both black and the photo
        assert level < PHOTO[0] * 0.85, level
        assert level > PHOTO[0] * 0.4, level

    def test_a_zero_alpha_band_draws_no_band(self):
        plain = CaptionStyle(stripe_alpha=0)
        image = LANDSCAPE.copy()
        draw_caption(image, "Martin", "16. 12. 2020", plain, SafeMargins(), Layout.STRIPED)
        assert all(grey(image, 512, y) >= PHOTO[0] - 8 for y in range(PANEL[1]))

    def test_the_default_is_forty_percent(self):
        assert CaptionStyle().stripe_alpha == STRIPE_ALPHA == pytest.approx(0.4 * 255, abs=1)


# -- drawing ---------------------------------------------------------------


class TestDraw:
    def test_the_stripe_caption_is_one_line_over_the_photo(self):
        """Event left and date right, on one line, over the photo."""
        image = LANDSCAPE.copy()
        draw_caption(
            image,
            "Martin - ČR - Kunžak",
            "16. 12. 2020",
            style(),
            SafeMargins(),
            Layout.STRIPED,
        )
        bands = ink_bands(image)
        assert len(bands) == 1, f"the stripe caption must be one line, got {bands}"
        assert bands[0][0] < PANEL[1] // 2  # at the top edge

    def test_the_ink_of_both_ends_is_on_that_line(self):
        """The event is drawn on the left and the date on the right of the same
        line -- the position the reserved-bar layout used."""
        image = LANDSCAPE.copy()
        draw_caption(image, "Martin", "16. 12. 2020", style(), SafeMargins(), Layout.STRIPED)
        top, bottom = ink_bands(image)[0]
        left_ink = any(_is_ink(image, x, y) for x in range(0, 300) for y in range(top, bottom + 1))
        right_ink = any(
            _is_ink(image, x, y) for x in range(700, PANEL[0]) for y in range(top, bottom + 1)
        )
        assert left_ink and right_ink

    def test_no_date_draws_only_the_event(self):
        image = LANDSCAPE.copy()
        draw_caption(image, "Martin", "", style(), SafeMargins(), Layout.STRIPED)
        assert len(ink_bands(image)) == 1

    def test_a_portrait_caption_writes_one_level_per_line(self):
        """Three hierarchical levels take about three lines of height, while a
        flat event stays on one -- that is the difference the layout makes.

        Measured as the caption's vertical extent rather than as a count of ink
        bands: the gap between two lines is a few pixels, and sampling the rows
        cannot tell that apart from a glyph's own shape.
        """
        caption_style = style()
        stacked = PORTRAIT.copy()
        draw_caption(
            stacked, "Martin - Švýcarsko - Zürich", "5. 8. 2019", caption_style, SafeMargins()
        )
        flat = PORTRAIT.copy()
        draw_caption(flat, "Martin", "5. 8. 2019", caption_style, SafeMargins())
        assert ink_span(stacked) > 2 * ink_span(flat)
        # it starts at the top and stays in the top half of the photo
        assert ink_bands(stacked)[0][0] < caption_style.font_size
        assert ink_bands(stacked)[-1][1] < PANEL[1] // 2

    def test_no_text_draws_nothing(self):
        image = PORTRAIT.copy()
        draw_caption(image, "", "", style(), SafeMargins(), Layout.OVERLAY)
        assert not ink_bands(image)
