"""Caption style and drawing.

Mirrors the engine's weather stamp (``epiframe/weather/stamp.py``): Pillow
``ImageDraw`` with the engine's Noto Sans fonts (Czech diacritics included)
and a stroke outline for readability over any photo. The caption is drawn on
the **upright** image at the top edge (the look of the original frames'
captions), inside the panel's safe margins; the caller turns it back to the
stored orientation (see the plugin).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from epiframe import fonts
from epiframe.plugins.base import Settings
from epiframe.processing.orientation import SafeMargins
from PIL import Image, ImageColor, ImageDraw

from .caption import event_levels, truncate_event
from .layout import Layout

# a stacked caption stops here: deeper folder structures keep their outer levels
# rather than covering the photo
MAX_EVENT_LINES = 4

# The stripe behind a landscape caption: 40 % black. It darkens the photo under
# the text without hiding it, so the caption stays readable over a bright sky
# and the picture is still recognisable behind it.
STRIPE_ALPHA = 102


class Vertical(Enum):
    """Which edge the caption sits on."""

    TOP = "top"
    BOTTOM = "bottom"

    @classmethod
    def from_config(cls, value: str) -> Vertical:
        try:
            return cls(value)
        except ValueError:
            valid = ", ".join(member.value for member in cls)
            raise ValueError(f"Unknown caption edge {value!r} (use {valid})") from None


class Horizontal(Enum):
    """Where the caption sits along its edge."""

    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"

    @classmethod
    def from_config(cls, value: str) -> Horizontal:
        try:
            return cls(value)
        except ValueError:
            valid = ", ".join(member.value for member in cls)
            raise ValueError(f"Unknown caption position {value!r} (use {valid})") from None


@dataclass(frozen=True)
class CaptionStyle:
    """How the caption looks; every field maps to a plugin config entry."""

    font_size: int = 32
    vertical: Vertical = Vertical.TOP
    position: Horizontal = Horizontal.LEFT
    color: str = "yellow"
    outline: str = "black"
    stroke_width: int = 2
    margin: int = 12
    line_spacing: int = 4
    bold: bool = True
    # the opacity of the stripe behind a striped (landscape) caption, 0-255
    stripe_alpha: int = STRIPE_ALPHA

    @classmethod
    def from_config(cls, config: Settings) -> CaptionStyle:
        return cls(
            font_size=config.getint("font_size"),
            vertical=Vertical.from_config(config.get("vertical")),
            position=Horizontal.from_config(config.get("position")),
            color=config.get("font_color"),
            outline=config.get("outline_color"),
            stroke_width=config.getint("stroke_width"),
            margin=config.getint("margin"),
            line_spacing=config.getint("line_spacing"),
            bold=bool(config.getint("bold")),
            stripe_alpha=config.getint("stripe_alpha"),
        )


@dataclass(frozen=True)
class _Metrics:
    """The measured text geometry every drawing path needs."""

    line_height: int
    ascent: int


def metrics(style: CaptionStyle, draw: ImageDraw.ImageDraw) -> _Metrics:
    """The line geometry of ``style``'s font, measured from a real glyph."""
    probe = draw.textbbox((0, 0), "Ag", font=_font(style), stroke_width=max(0, style.stroke_width))
    return _Metrics(line_height=int(probe[3] - probe[1]), ascent=int(probe[1]))


def _font(style: CaptionStyle):
    return fonts.text_font(style.font_size, bold=style.bold)


def _draw_stripe(image: Image.Image, box: tuple[float, float, float, float], alpha: int) -> None:
    """Darken the panel-wide rectangle ``box`` under the caption.

    Composed on a transparent overlay rather than drawn with an RGBA fill, which
    ``ImageDraw`` would replace instead of blending. The stripe spans the whole
    panel width: it reads as a band across the photo, not as an outline around
    the words.
    """
    alpha = max(0, min(255, int(alpha)))
    if alpha == 0:
        return
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(overlay).rectangle(box, fill=(0, 0, 0, alpha))
    if image.mode == "RGBA":
        image.alpha_composite(overlay)
    else:
        image.paste(overlay, (0, 0), overlay)


def draw_caption(
    image: Image.Image,
    event: str,
    date: str,
    style: CaptionStyle,
    margins: SafeMargins,
    layout: Layout = Layout.OVERLAY,
) -> None:
    """Draw the caption on the upright ``image``, in place.

    :data:`~.layout.Layout.STRIPED` (a landscape photo): the event on the left
    and the date on the right of **one line**, over the full-size photo, on a
    translucent stripe across the panel (``CaptionStyle.stripe_alpha``).
    :data:`~.layout.Layout.OVERLAY` (a portrait photo): the event's
    hierarchical levels **one per line** from the top left, the date on the
    first line at the top right, so the date keeps the same corner in both
    layouts.

    The date always takes its room and the event yields to it; an event that
    still does not fit is cut gracefully (whole hierarchical levels, then whole
    words, then letters plus an ellipsis --
    :func:`~phrame_captions.caption.truncate_event`). The caption stays inside
    ``margins.bounds`` so the panel's mount never cuts it off. Nothing is drawn
    when there is no text or the safe area is too short for a line.
    """
    if not event and not date:
        return
    draw = ImageDraw.Draw(image)
    stroke = max(0, style.stroke_width)

    left, top, right, bottom = margins.bounds(image.size, style.margin)
    if right <= left or bottom <= top:
        return

    measured = metrics(style, draw)
    if measured.line_height > bottom - top:
        return  # the safe area is too short for a line: better no caption

    fill = ImageColor.getcolor(style.color, image.mode)
    outline = ImageColor.getcolor(style.outline, image.mode)
    font = _font(style)
    measure = lambda text: draw.textlength(text, font=font)  # noqa: E731
    date_width = measure(date) if date else 0.0
    # breathing room between the two; the event yields everything left of it
    gap = style.font_size // 2 if event and date else 0
    full_width = max(0.0, (right - left) - 2 * stroke)
    event_width = max(0.0, full_width - date_width - gap)

    def put(x: float, y: float, text: str) -> None:
        draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=outline)

    if layout is Layout.STRIPED:
        # the ink starts on the safe-area top edge, as in the overlay layout --
        # the photo keeps its full size, so nothing is reserved for it
        y = float(top) - measured.ascent
        event_text = truncate_event(event, event_width, measure) if event else ""
        pieces: list[tuple[float, str]] = []
        if event_text:
            pieces.append((left, event_text))
        if date:
            pieces.append((right - date_width, date))
        # the stripe covers the ink of the whole line plus a margin, so it reads
        # as one band across the panel rather than a plate behind each word
        boxes = [draw.textbbox((x, y), text, font=font, stroke_width=stroke) for x, text in pieces]
        if boxes:
            _draw_stripe(
                image,
                (
                    0,
                    min(box[1] for box in boxes) - style.margin,
                    float(image.width),
                    max(box[3] for box in boxes) + style.margin,
                ),
                style.stripe_alpha,
            )
        for x, text in pieces:
            put(x, y, text)
        return

    # the overlay: the date keeps the top corner, the event levels stack below
    # it, each truncated to the safe width (the first line also yields to the
    # date, which sits beside it)
    y = (
        bottom - measured.line_height - measured.ascent
        if style.vertical is Vertical.BOTTOM
        else top - measured.ascent
    )
    if date:
        put(right - date_width, y, date)
    levels = event_levels(event)[:MAX_EVENT_LINES] if event else []
    for index, level in enumerate(levels):
        limit = full_width - (date_width + gap if index == 0 and date else 0.0)
        put(left, y, truncate_event(level, limit, measure))
        y += measured.line_height + style.line_spacing
