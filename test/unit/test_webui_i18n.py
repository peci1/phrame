"""The web UI's i18n: English keys, Czech on the frame, safe fallbacks."""

from __future__ import annotations

import re

from webui.phrame_webui.i18n import _STRINGS, format_interval, t
from webui.phrame_webui.ui import render_page

#: A string the page shows is a ``__TOKEN__`` that :func:`render_page` replaces
#: with the translation.
PLACEHOLDER = re.compile(r"__[A-Z_]+__")


def test_every_key_is_translated_in_every_language():
    """A key the Czech column is missing falls back to English on a frame whose
    whole audience reads Czech, so the omission must fail here."""
    for key, translations in _STRINGS.items():
        assert translations.get("cs"), f"{key} has no Czech"
        assert translations.get("en"), f"{key} has no English"


def test_the_hide_and_show_controls_are_translated():
    """The Sources tab's hiding controls: the empty name is a group like any
    other, and the label has to say what was hidden."""
    assert t("hide_event") == "Skrýt"
    assert t("show_event") == "Zobrazit"
    assert t("hidden_event", event="Martin") == "Skryto: Martin"
    assert t("hidden_events") == "Skryté události"
    assert t("showing_again", event="Martin") == "Ukazuje se znovu: Martin"


def test_the_version_labels_are_translated():
    """The Wi-Fi tab names both deployed releases in the reader's language --
    and the page's I18N bundle has to pass them to the JavaScript, or the tab
    would silently read undefined."""
    assert t("app_version") == "Aplikace"
    assert t("fleet_version") == "Konfigurace"
    assert t("app_version", "en") == "App"
    assert t("fleet_version", "en") == "Config"
    for language, app, fleet in (("cs", "Aplikace", "Konfigurace"), ("en", "App", "Config")):
        page = render_page(language)
        assert app in page, f"{language} page lacks the app-version label"
        assert fleet in page, f"{language} page lacks the fleet-version label"


def test_czech_is_the_default_language():
    assert t("previous") == "Předchozí"
    assert t("next") == "Další"
    assert t("pause") == "Pauza"
    assert t("play") == "Přehrát"


def test_english_is_available():
    assert t("previous", "en") == "Previous"
    assert t("pause", "en") == "Pause"


def test_unknown_language_falls_back_to_english():
    assert t("previous", "de") == "Previous"


def test_unknown_key_returns_the_key():
    assert t("no_such_key") == "no_such_key"


def test_placeholder_substitution():
    assert t("interval_set", value="5 min") == "Interval: 5 min"


def test_the_rendered_page_leaves_no_placeholder_behind():
    """A new string needs three coordinated edits: the token in the template,
    its ``.replace()`` in :func:`render_page`, and the ``I18N`` entry the page's
    JavaScript reads. One of them forgotten puts a token on the frame's own
    screen, where the owner would be the one to notice it, so both languages are
    rendered here and scanned."""
    for language in ("cs", "en"):
        page = render_page(language)
        assert not PLACEHOLDER.search(page), f"{language} kept a placeholder"
        assert page


def test_no_js_function_is_declared_twice():
    """One script, one namespace: the page is a single ``<script>`` block, so two
    ``function`` declarations of the same name silently shadow each other and the
    last one wins. That is how the Sources tab's list renderer once replaced the
    Wi-Fi tab's -- no error, no failed test, and the owner's saved-network list
    simply stopped appearing while the sources box filled with Wi-Fi rows.

    Nothing here executes the JavaScript (the host has no ``node``), so the only
    cheap guard is to read the declarations and insist each name appears once.
    """
    page = render_page("cs")
    names = re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", page)
    duplicates = sorted({name for name in names if names.count(name) > 1})
    assert not duplicates, f"the page declares these twice: {duplicates}"


def test_the_source_forms_are_translated():
    """The Sources tab's add forms, both languages: the labels are what tells
    the owner which of the fields is a password and which is a folder link."""
    assert t("add_share") == "Přidat sdílení"
    assert t("add_drive") == "Přidat složku Google Drive"
    assert t("share_password") == "Heslo"
    assert t("drive_folder") == "Odkaz na složku nebo její ID"
    assert t("add_drive", "en") == "Add a Google Drive folder"
    assert t("drive_folder", "en") == "Folder link or id"


def test_the_events_order_toggle_is_translated():
    """The events tab orders its list with the same linked pair the main tab
    uses: by name or newest first. Both languages, or the toggle reads as an
    untranslated token on the frame's own screen."""
    assert t("sort_name") == "Jméno"
    assert t("sort_newest") == "Nejnovější"
    assert t("sort_name", "en") == "Name"
    assert t("sort_newest", "en") == "Newest"


def test_czech_diacritics_survive():
    # the UI must render Czech accented characters, not mojibake
    assert t("previous") == "Předchozí"
    assert "ř" in t("previous")


class TestFormatInterval:
    def test_seconds(self):
        assert format_interval(30) == "30 s"

    def test_minutes(self):
        assert format_interval(300) == "5 min"
        assert format_interval(60) == "1 min"

    def test_hours(self):
        assert format_interval(3600) == "1 h"
        assert format_interval(7200) == "2 h"

    def test_english_units(self):
        assert format_interval(300, "en") == "5 min"
        assert format_interval(3600, "en") == "1 h"
