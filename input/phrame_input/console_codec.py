"""The ``lat2-console`` text encoding for fim's status-bar popups.

fim renders its status bar / popup text (``_display_status_fmt``) with a Linux
*console* font, byte by byte: each byte indexes that font's glyph table. The
font the frames use (``FBFONT=/usr/share/consolefonts/Lat2-VGA14.psf.gz``, see
``deploy/device/phrame-fim.sh``) is a Latin-2 Terminus bitmap font whose
byte->glyph map is **not** ISO-8859-2 and **not** UTF-8 -- it is the custom
charmap the original phrame shipped as the ``lat2-console`` codec
(``legacy/util/lat2_console_codec.py``). Encoding popup text with that charmap
is the only combination that renders the Czech status messages (Přehrávání,
Pauza, Interval: ...) correctly on the panel; this module is a faithful port of
that charmap (the table below is generated verbatim from the legacy module).

Usage (from the statusbar module that sends the popups)::

    from .console_codec import encode
    fim.send(b"_display_status_fmt='" + encode("Přehrávání") + b"'; ...")

Characters with no glyph in the table (the original table lacks e.g. the
capital Č/Ř/Ů) fall back to ``?`` so a popup can never fail over one unknown
character -- the status bar is informational and must not crash the frame.
"""

from __future__ import annotations

# byte -> glyph character, verbatim from the original lat2-console
# decoding_table (legacy/util/lat2_console_codec.py). Index == the byte sent to
# fim. Generated from that module; do not hand-edit.
_TABLE = (
    "©®─┴♦┬╚╠═└┌┼─Ĺĺ⊏őˉ╦Ť≥≠╩˝↑↓→←␍®Œœ"  # 0x00-0x1F
    " !\"#$%&'()*+,-./0123456789:;<=>?"  # 0x20-0x3F
    "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_"  # 0x40-0x5F
    "`abcdefghijklmnopqrstuvwxyz{|}~¤"  # 0x60-0x7F
    "├üéâäà│çêëèïî¨╷´┘¸╵ôö┤⨅ù╣╔╗ý£ǎĄą"  # 0x80-0x9F
    "áíóúñÑć╴¿č¬ďĐ¡«»░▒đĹÍę┐ě│ĺŁł⨆ńňĚ"  # 0xA0-0xBF
    "ǍËÎÇĘĎ║ŕ⊐řŚśŞşßŠšţť╝ůűŹź╪ÉĆ█ŻżŽž"  # 0xC0-0xDF
    "ˇ╬⌄╥˙˛µ━‘’‚“”„‹›€±≥≤≠À÷≈°È·ÊÏÙ▄Û"  # 0xE0-0xFF
)

assert len(_TABLE) == 256, f"console codec table must be 256 entries, got {len(_TABLE)}"

# char -> byte, last occurrence wins (== codecs.charmap_build semantics, which
# the original used to build its encoding table from the same decoding table).
_ENCODE: dict[str, int] = {}
for _byte, _char in enumerate(_TABLE):
    _ENCODE[_char] = _byte

# Fallback for a character with no glyph in the font: '?' (0x3F).
_UNKNOWN = "?"


def encode(text: str) -> bytes:
    """Encode ``text`` for fim's status bar using the lat2-console charmap.

    Every character maps to one byte (the font's glyph index); characters with
    no entry become ``?``.
    """
    return bytes(_ENCODE.get(ch, _ENCODE[_UNKNOWN]) for ch in text)


def decode(data: bytes) -> str:
    """Inverse of :func:`encode` (for tests and debugging)."""
    return "".join(_TABLE[b] for b in data)
