"""The single-page web UI, rendered per language.

A phone-first page with four tabs. **Photos** (the default): the current photo
fills the screen with previous / play-pause / next / interval controls and swipe
navigation. **Events**: the indexed events, one tap to show just one event.
**Sources**: what feeds the library. **Wi-Fi**: the current connection and the
networks in range, with a connect form. Every user-visible string comes from
:mod:`.i18n` (the page is Czech on the frame); the JavaScript gets the translated
strings as a JSON object.

The page source lives in ``templates/`` beside this module: ``index.html`` is a
Jinja2 template (autoescaping on) whose ``{{ S.<key> }}`` expressions are the
per-language :func:`.i18n.bundle`, and ``style.css`` / ``app.js`` are plain
assets read as text and inlined -- they contain no template logic, so a ``{{``
in future JavaScript can never be parsed as an expression. The served artifact
stays one self-contained HTML file, so the phone caches a single response.

The assets and the template are read once when this module is imported: a
missing or unreadable file fails the daemon's start, loudly, instead of every
request.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .i18n import LANGUAGE, bundle

_TEMPLATE_DIR = Path(__file__).parent / "templates"

_ENV = Environment(
    loader=FileSystemLoader(_TEMPLATE_DIR),
    # the page is served as one HTML document; every other extension here is a
    # plain asset read as text, never parsed
    autoescape=select_autoescape(("html",)),
    # the page is static per language and the language never changes at
    # runtime, so neither the files nor the compiled template are re-read
    auto_reload=False,
    # the template ends with a newline like the assets do; dropping it would
    # shift the rendered page away from the files byte for byte
    keep_trailing_newline=True,
)


def _load_assets() -> tuple[str, str]:
    """The stylesheet and the script, as text, read once.

    A missing or unreadable file raises here -- at import, so the daemon's
    start fails on it -- rather than as a 500 on every request.
    """
    return (
        (_TEMPLATE_DIR / "style.css").read_text(encoding="utf-8"),
        (_TEMPLATE_DIR / "app.js").read_text(encoding="utf-8"),
    )


_STYLE, _SCRIPT = _load_assets()
_PAGE = _ENV.get_template("index.html")


def _script_json(value: object) -> str:
    """``value`` as JSON, safe to inline in the page's ``<script>`` block.

    ``<``, ``>`` and ``&`` become unicode escapes, so no translated string can
    ever end the block or open a tag inside it.
    """
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


@cache
def _render(language: str) -> str:
    return _PAGE.render(
        lang=language,
        # the template's static strings, and the whole table handed to the
        # page's JavaScript as its I18N object: one registration, no
        # hand-kept key list that a new string can forget to join
        S=bundle(language),
        i18n=_script_json(bundle(language)),
        style=_STYLE,
        script=_SCRIPT,
    )


def render_page(language: str = LANGUAGE) -> str:
    """The web UI page with every string translated into ``language``."""
    return _render(language)
