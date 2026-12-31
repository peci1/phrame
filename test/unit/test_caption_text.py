"""Caption text construction (``phrame_captions/caption.py``, FR-5)."""

from __future__ import annotations

from datetime import datetime

from plugins.phrame_captions.caption import (
    caption_parts,
    caption_text,
    event_levels,
    truncate_event,
    wrap,
)

DATE = datetime(2026, 7, 12, 14, 30)


class TestCaptionText:
    def test_all_parts(self) -> None:
        assert caption_text(DATE, "Prague", "Wedding") == "12. 7. 2026 · Prague · Wedding"

    def test_date_and_event(self) -> None:
        assert caption_text(DATE, None, "Wedding") == "12. 7. 2026 · Wedding"

    def test_date_only(self) -> None:
        assert caption_text(DATE, None, None) == "12. 7. 2026"

    def test_no_date(self) -> None:
        assert caption_text(None, "Prague", "Wedding") == "Prague · Wedding"

    def test_nothing_is_empty(self) -> None:
        assert caption_text(None, None, None) == ""

    def test_blank_parts_drop_out(self) -> None:
        assert caption_text(DATE, "  ", "  ") == "12. 7. 2026"

    def test_parts_are_stripped(self) -> None:
        assert caption_parts(DATE, " Prague ", " Wedding ") == [
            "12. 7. 2026",
            "Prague",
            "Wedding",
        ]

    def test_czech_diacritics_survive(self) -> None:
        assert caption_text(DATE, "Příbram", "Svačina") == "12. 7. 2026 · Příbram · Svačina"


class TestWrap:
    def test_short_text_is_one_line(self) -> None:
        assert wrap("12. 7. 2026 · Wedding", 40) == ["12. 7. 2026 · Wedding"]

    def test_folds_on_the_separator(self) -> None:
        text = "12. 7. 2026 · Prague · Wedding"
        # the first line takes as many parts as fit (here exactly 20 chars)
        assert wrap(text, 20) == ["12. 7. 2026 · Prague", "Wedding"]

    def test_folds_earlier_when_tighter(self) -> None:
        text = "12. 7. 2026 · Prague · Wedding"
        assert wrap(text, 14) == ["12. 7. 2026", "Prague · Wedding"]

    def test_single_long_part_is_kept(self) -> None:
        assert wrap("AAAAAAAAAA", 3) == ["AAAAAAAAAA"]

    def test_zero_width_is_one_line(self) -> None:
        assert wrap("a · b", 0) == ["a · b"]


class TestEventLevels:
    def test_splits_the_hierarchy(self) -> None:
        assert event_levels("Martin - ČR - Kunžak") == ["Martin", "ČR", "Kunžak"]

    def test_a_single_level_is_one_part(self) -> None:
        assert event_levels("Wedding") == ["Wedding"]

    def test_empty(self) -> None:
        assert event_levels("") == []


class TestTruncateEvent:
    # ``measure`` is the character count, so the cut hierarchy is verified
    # independently of any font; style.py feeds it real font metrics.
    @staticmethod
    def measure(text: str) -> float:
        return float(len(text))

    def test_fits_unchanged(self) -> None:
        assert truncate_event("Wedding", 20, self.measure) == "Wedding"

    def test_drops_whole_trailing_levels(self) -> None:
        assert truncate_event("Martin - Slovensko - Kunžak", 20, self.measure) == (
            "Martin - Slovensko"
        )

    def test_drops_levels_until_it_fits(self) -> None:
        assert truncate_event("Martin - Slovensko - Kunžak", 10, self.measure) == "Martin"

    def test_a_single_level_drops_whole_words(self) -> None:
        assert truncate_event("Big Red Barn Dance", 12, self.measure) == "Big Red Barn"

    def test_a_single_word_drops_letters_with_an_ellipsis(self) -> None:
        assert truncate_event("Kunžak", 5, self.measure) == "Kunž…"

    def test_a_long_first_level_falls_through_to_letters(self) -> None:
        # one long word, no levels and no spaces to drop: letters + ellipsis
        assert truncate_event("Martinovaská", 6, self.measure) == "Marti…"

    def test_nothing_fits_is_empty(self) -> None:
        # not even one letter plus an ellipsis fits
        assert truncate_event("Kunžak", 1, self.measure) == ""
