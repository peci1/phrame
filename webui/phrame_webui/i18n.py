"""User-facing strings for the web UI.

The frame's audience reads Czech, so the UI renders in Czech -- but the code
stays in English: every user-visible string is referenced by a stable English
key and translated here. Adding a language means adding a column, not touching
the server or the page. This mirrors the project's i18n intent for task 6
("written in English in code and i18n'd and l10n'd").
"""

from __future__ import annotations

# The UI language. The frame ships in Czech; switching this (or choosing per
# client later) is the only change needed for another language.
LANGUAGE = "cs"

# English key -> per-language text. ``en`` is the fallback for any language (and
# the source language the code is written in).
_STRINGS: dict[str, dict[str, str]] = {
    "title": {"cs": "Phrame", "en": "Phrame"},
    "previous": {"cs": "Předchozí", "en": "Previous"},
    "next": {"cs": "Další", "en": "Next"},
    # jump to an end of the focused event (the main tab's extra buttons)
    "first": {"cs": "První", "en": "First"},
    "last": {"cs": "Poslední", "en": "Last"},
    "play": {"cs": "Přehrát", "en": "Play"},
    "pause": {"cs": "Pauza", "en": "Pause"},
    # the panel popup after a pause/resume press (input/phrame_input/feedback.py
    # shows the same words, so the panel reads the same whichever control acted)
    "playing": {"cs": "Přehrávání", "en": "Playing"},
    "interval": {"cs": "Interval", "en": "Interval"},
    "interval_set": {"cs": "Interval: {value}", "en": "Interval: {value}"},
    "seconds": {"cs": "s", "en": "s"},
    "minutes": {"cs": "min", "en": "min"},
    "hours": {"cs": "h", "en": "h"},
    "loading": {"cs": "Načítání…", "en": "Loading…"},
    "no_photo": {"cs": "Zatím není žádná fotka", "en": "No photo yet"},
    # -- the Wi-Fi tab --
    "photos": {"cs": "Fotky", "en": "Photos"},
    "wifi": {"cs": "Wi-Fi", "en": "Wi-Fi"},
    "connected_to": {"cs": "Připojeno k {ssid}", "en": "Connected to {ssid}"},
    "not_connected": {"cs": "Nepřipojeno", "en": "Not connected"},
    "ip_address": {"cs": "IP adresa", "en": "IP address"},
    "configured_networks": {"cs": "Uložené sítě", "en": "Saved networks"},
    "available_networks": {"cs": "Dostupné sítě", "en": "Available networks"},
    "scanning": {"cs": "Hledám sítě…", "en": "Scanning…"},
    "no_networks": {"cs": "Nebyly nalezeny žádné sítě", "en": "No networks found"},
    "rescan": {"cs": "Hledat znovu", "en": "Rescan"},
    "connect": {"cs": "Připojit", "en": "Connect"},
    "password": {"cs": "Heslo", "en": "Password"},
    "connecting": {"cs": "Připojuji…", "en": "Connecting…"},
    "connected_ok": {"cs": "Připojeno", "en": "Connected"},
    "connect_failed": {"cs": "Připojení se nezdařilo", "en": "Connection failed"},
    "cancel": {"cs": "Zrušit", "en": "Cancel"},
    # the deployed releases at the bottom of the Wi-Fi tab
    "app_version": {"cs": "Aplikace", "en": "App"},
    "fleet_version": {"cs": "Konfigurace", "en": "Config"},
    # -- the sources tab --
    "sources": {"cs": "Zdroje", "en": "Sources"},
    "source_count": {"cs": "{count} fotek", "en": "{count} photos"},
    "source_range": {"cs": "{oldest} – {newest}", "en": "{oldest} – {newest}"},
    "events": {"cs": "Události", "en": "Events"},
    "no_sources": {"cs": "Zatím není indexováno žádné foto", "en": "Nothing indexed yet"},
    "play_everything": {"cs": "Přehrát vše", "en": "Play everything"},
    "playing_event": {"cs": "Přehrávám {event}", "en": "Playing {event}"},
    "playing_all": {"cs": "Přehrávám celou knihovnu", "en": "Playing the whole library"},
    # the main tab's linked toggle pair: whole library vs the event on screen
    "mode_all": {"cs": "Vše", "en": "Everything"},
    "mode_event": {"cs": "Událost", "en": "Event"},
    # the events tab's ordering toggle: the same linked pair, ordering the list
    # by name or newest event first
    "sort_name": {"cs": "Jméno", "en": "Name"},
    "sort_newest": {"cs": "Nejnovější", "en": "Newest"},
    # the photos whose folder gives no event name (at a folder's root, or a
    # remote id without folders) -- the plugin groups them under the empty name
    "unnamed_event": {"cs": "(bez názvu)", "en": "(no name)"},
    "event_photos": {"cs": "{count} fotek", "en": "{count} photos"},
    # the conversion progress bar on the Sources and Events tabs: the watcher
    # converts photos ahead of the slideshow, and the bar says how far it has
    # got through a source or an event it is converting right now
    "converting": {"cs": "Konvertuji {done} / {total}", "en": "Converting {done} / {total}"},
    # the dimmed bar of a group the watcher has not reached yet: it converts
    # newest first, so a newly added source of old photos waits in the queue --
    # the bar says so instead of showing nothing at all
    "queued": {"cs": "Čeká {done} / {total}", "en": "Waiting {done} / {total}"},
    # the floating scroll controls: a tab's view scrolls inside itself and a
    # phone has no Home/End key, so these buttons do the same jump. The label
    # is the button's accessible name and tooltip (the glyph carries the rest)
    "scroll_top": {"cs": "Na začátek", "en": "To the top"},
    "scroll_bottom": {"cs": "Na konec", "en": "To the bottom"},
    # -- hiding an event: the choice outlives a reboot, unlike the focus --
    "hide_event": {"cs": "Skrýt", "en": "Hide"},
    "show_event": {"cs": "Zobrazit", "en": "Show"},
    "hidden_events": {"cs": "Skryté události", "en": "Hidden events"},
    "hidden_event": {"cs": "Skryto: {event}", "en": "Hidden: {event}"},
    "showing_again": {"cs": "Ukazuje se znovu: {event}", "en": "Showing again: {event}"},
    # the exclusion list is the one thing here written to the SD card, so a full
    # or worn card can stop it -- the owner must not be told the change worked
    "save_failed": {"cs": "Nepodařilo se uložit", "en": "Could not save"},
    # -- the configured sources: the two forms that add one. A NAS share is
    # installed by a root helper on the frame, so this tab is the only place
    # the owner can bring one -- and remove it again.
    "no_extra_sources": {
        "cs": "Žádné další složky ani sdílení",
        "en": "No extra folders or shares",
    },
    "add_share": {"cs": "Přidat sdílení", "en": "Add a share"},
    "add_local": {"cs": "Přidat složku", "en": "Add a folder"},
    "add_drive": {"cs": "Přidat složku Google Drive", "en": "Add a Google Drive folder"},
    # the plain local folder: one that already lives on the frame (say, on a
    # USB disk). Nothing is installed, so the form is a path and an optional
    # name -- the engine indexes it on its next sync.
    "local_path": {"cs": "Cesta ke složce", "en": "Folder path"},
    "local_name": {"cs": "Název (nepovinné)", "en": "Name (optional)"},
    "local_hint": {
        "cs": (
            "Složka na frame (např. z USB disku); frame ji začne indexovat při další synchronizaci."
        ),
        "en": (
            "A folder on the frame (e.g. from a USB disk); the engine indexes it on its next sync."
        ),
    },
    # the docs snippet of the add-folder form: a folder only shows up once it is
    # shared in Drive with the frame's own service account, whose address the
    # engine reports (or not, when the frame has no readable key)
    "drive_share_with": {
        "cs": "Složku v Google Drive nechte sdílet s touto adresou (oprávnění Čtenář):",
        "en": "Share the Drive folder with this address (permission Reader):",
    },
    "drive_no_account": {
        "cs": "Frame nemá nastavený Google Drive účet – složku zatím nelze přidat.",
        "en": "This frame has no Google Drive account configured – folders cannot be added yet.",
    },
    "share_name": {"cs": "Název", "en": "Name"},
    "share_host": {"cs": "Server", "en": "Host"},
    "share_share": {"cs": "Sdílená složka", "en": "Share"},
    # the share field also takes folders below the share (a CIFS prefixpath
    # mounts that folder as the root), so what a file browser shows below the
    # server can be pasted here as it is -- spaces and diacritics included
    "share_hint": {
        "cs": "Název sdílené složky, volitelně s podcestí uvnitř ní (např. Zalohy/Fotky/Rodina)",
        "en": "The share name, optionally with folders below it (e.g. Zalohy/Fotky/Rodina)",
    },
    "share_user": {"cs": "Uživatel", "en": "User"},
    "share_password": {"cs": "Heslo", "en": "Password"},
    "share_mount": {"cs": "Montážní bod (nepovinné)", "en": "Mount point (optional)"},
    "drive_folder": {"cs": "Odkaz na složku nebo její ID", "en": "Folder link or id"},
    "remove_source": {"cs": "Odebrat", "en": "Remove"},
    # removing a defined source is destructive (it unmounts a share or drops a
    # folder), so the trash bin asks before doing it
    "confirm_remove_share": {"cs": "Odebrat sdílení {name}?", "en": "Remove the share {name}?"},
    "confirm_remove_folder": {
        "cs": "Odebrat složku {folder}?",
        "en": "Remove the folder {folder}?",
    },
    # a plain local folder is only dropped from the index -- its files stay
    "confirm_remove_local": {
        "cs": "Přestat indexovat {name}?",
        "en": "Stop indexing {name}?",
    },
    # a folder on a disk that is not plugged in is not an error, just not
    # indexable yet -- the same reason a share reports its mount state
    "folder_present": {"cs": "přítomna", "en": "present"},
    "folder_missing": {"cs": "nenalezena", "en": "missing"},
    # a NAS that is down is exactly what the owner wants to see here: the share
    # stays listed and the engine reports the folder as unavailable
    "share_mounted": {"cs": "připojeno", "en": "mounted"},
    "share_not_mounted": {"cs": "nedostupné", "en": "not available"},
    # installing a share means sudo and a round trip to the NAS
    "working": {"cs": "Pracuji…", "en": "Working…"},
    "share_added": {"cs": "Přidáno sdílení {name}", "en": "Added the share {name}"},
    "share_removed": {"cs": "Odebráno sdílení {name}", "en": "Removed the share {name}"},
    "folder_added": {"cs": "Přidána složka {folder}", "en": "Added the folder {folder}"},
    "folder_removed": {"cs": "Odebrána složka {folder}", "en": "Removed the folder {folder}"},
    # removing the last folder switches Google Drive off with it (the engine
    # refuses an empty folder list while the source is on), so the tab says so
    # rather than leaving the owner to find out from the photos that stopped
    "drive_switched_off": {"cs": "Google Drive se vypnul", "en": "Google Drive switched off"},
}


def t(key: str, language: str = LANGUAGE, **params: object) -> str:
    """The user-facing string for ``key`` in ``language``.

    Falls back to English, then to the key itself, so a missing translation can
    never crash the page. ``**params`` fill ``{...}`` placeholders (e.g. the
    interval value in ``interval_set``).
    """
    entry = _STRINGS.get(key, {})
    text = entry.get(language) or entry.get("en") or key
    return text.format(**params) if params else text


def bundle(language: str = LANGUAGE) -> dict[str, str]:
    """Every string in ``language``, with :func:`t`'s fallbacks.

    The page template reads its static strings from this dict and the page's
    JavaScript receives the whole thing as its ``I18N`` object, so a new
    translated string needs no second registration anywhere. Placeholders
    (``{count}`` and friends) arrive raw: the template leaves them for the
    server's ``t()`` or the page's own substitution.
    """
    return {key: entry.get(language) or entry.get("en") or key for key, entry in _STRINGS.items()}


def format_interval(seconds: int, language: str = LANGUAGE) -> str:
    """A slide interval the way the UI shows it: ``30 s``, ``5 min``, ``1 h``.

    Matches the statusbar wording of the original frames (which used ``hod``);
    the UI uses the shorter ``h`` to fit a phone screen.
    """
    if seconds < 60:
        return f"{seconds} {t('seconds', language)}"
    if seconds < 3600:
        return f"{seconds // 60} {t('minutes', language)}"
    return f"{seconds // 3600} {t('hours', language)}"
