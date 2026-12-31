"""The lat2-console codec used for fim's status-bar popups.

The table is a verbatim port of the original phrame charmap; these tests pin the
byte sequence the frame's popups are encoded to (so a regression in the table is
caught) and the round-trip / fallback behaviour.
"""

from __future__ import annotations

import pytest

from input.phrame_input.console_codec import _TABLE, decode, encode


def test_known_byte_sequence():
    # the exact bytes fim must receive for the playback popup
    assert encode("Přehrávání") == bytes(
        [0x50, 0xC9, 0x65, 0x68, 0x72, 0xA0, 0x76, 0xA0, 0x6E, 0xA1]
    )


@pytest.mark.parametrize(
    "text",
    [
        "Přehrávání",
        "Pauza",
        "Interval: 5 min",
        "Náhodné přehrávání",
        "Přehrávání v pořadí",
        "Adresa rámečku: http://192.168.1.5",
    ],
)
def test_roundtrip(text: str):
    assert decode(encode(text)) == text


def test_table_is_full_byte_range():
    assert len(_TABLE) == 256
    assert len(decode(bytes(range(256)))) == 256


def test_ascii_passthrough():
    assert encode("Interval: 300 s") == b"Interval: 300 s"


def test_unknown_character_falls_back_to_question_mark():
    # a character with no glyph in the Latin-2 table must not raise; it becomes
    # '?' (0x3F) so one unknown character can never break a popup
    snowman = "\u2603"
    assert snowman not in _TABLE
    assert encode(snowman) == b"?"
    assert encode("a\u2603b") == b"a?b"
