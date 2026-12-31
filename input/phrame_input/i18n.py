"""User-facing strings for the input daemon's statusbar popups.

The frame's audience reads Czech, so the popups render in Czech -- but the code
stays in English: every string is referenced by a stable English key and
translated here, the same mechanism as ``webui/phrame_webui/i18n.py``. Adding a
language means adding a column, not touching the daemon.
"""

from __future__ import annotations

# The daemon's language. The frame ships in Czech; switching this is the only
# change needed for another language.
LANGUAGE = "cs"

# English key -> per-language text. ``en`` is the fallback (and the source
# language the code is written in).
_STRINGS: dict[str, dict[str, str]] = {
    "next": {"cs": "Další", "en": "Next"},
    "previous": {"cs": "Předchozí", "en": "Previous"},
    "pause": {"cs": "Pauza", "en": "Pause"},
    "playing": {"cs": "Přehrávání", "en": "Playing"},
    "random": {"cs": "Náhodně", "en": "Random"},
    "chronological": {"cs": "Chronologicky", "en": "Chronological"},
    # the event key (C): focusing the photo on screen's event, or back to all
    "playing_event": {"cs": "Přehrávám {event}", "en": "Playing {event}"},
    "whole_library": {"cs": "Celá knihovna", "en": "Whole library"},
    "interval_set": {"cs": "Interval: {value}", "en": "Interval: {value}"},
    "seconds": {"cs": "s", "en": "s"},
    "minutes": {"cs": "min", "en": "min"},
    "hours": {"cs": "hod", "en": "h"},
}


def t(key: str, language: str = LANGUAGE, **params: object) -> str:
    """The user-facing string for ``key`` in ``language``.

    Falls back to English, then to the key itself, so a missing translation can
    never crash the daemon. ``**params`` fill ``{...}`` placeholders.
    """
    entry = _STRINGS.get(key, {})
    text = entry.get(language) or entry.get("en") or key
    return text.format(**params) if params else text


def format_interval(seconds: int, language: str = LANGUAGE) -> str:
    """A slide interval the way the statusbar shows it: ``30 s``, ``5 min``, ``1 hod``."""
    if seconds < 60:
        return f"{int(seconds)} {t('seconds', language)}"
    if seconds < 3600:
        return f"{int(seconds // 60)} {t('minutes', language)}"
    return f"{int(seconds // 3600)} {t('hours', language)}"
