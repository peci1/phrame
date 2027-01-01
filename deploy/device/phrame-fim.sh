#!/bin/sh
#
# phrame-fim.sh -- run the resident fim display.
#
# fim is started once with the single shown photo and stays up. On a photo
# change the engine re-links that file (the pre-convert cache install) and
# sends fim a "reload" over its command socket -- the nc listener in the -c
# loop below -- so fim re-reads the new photo; no viewer is started per photo
# (engine patch 0020, the fim_display setting).
#
# The shown photo and the command port must match the engine's configuration:
# photo_convert_path/photo_convert_filename (here /var/lib/phrame/data/photo.jpg,
# the engine service's WorkingDirectory plus photo_convert_filename) and
# fim_port (here 9999). Kept as a script because fim's -c command (the listener
# loop) is awkward to quote inside a systemd unit.
#
# The engine links the shown photo on its first photo change. Until it does (a
# first boot, or a wiped data dir) show the welcome placeholder so the file
# exists and the panel is not blank; the engine replaces it on the first change.

# The display target. The engine re-links this file and sends fim a reload on
# every photo change (patch 0020); the update-display watcher runs this same
# script under a transient systemd unit with PHRAME_DISPLAY_PHOTO pointing at
# the update image while an update is in progress -- the override exists so
# there is one copy of fim's startup environment (below), not two.
PHOTO="${PHRAME_DISPLAY_PHOTO:-/var/lib/phrame/data/photo.jpg}"
WELCOME=/usr/local/share/phrame/welcome.jpg
if [ ! -e "$PHOTO" ] && [ -f "$WELCOME" ]; then
    cp "$WELCOME" "$PHOTO"
fi

# fim builds std::string objects from getenv() at startup without null checks,
# and a systemd service starts with an empty environment. Two variables matter:
#
#   HOME - CommandConsole-init.cpp reads getenv("HOME") into a std::string (to
#     locate the user's ~/.fimrc) with no null check. With HOME unset -- always,
#     in a service -- that constructs a std::string from a null pointer and fim
#     aborts with "basic_string: construction from null is not valid" (exit 42),
#     crash-looping the service. Point HOME at the service user's home.
#
#   TERM - fim records it as the terminal type; `linux` fits the console.
#
#   FBFONT - the console font fim renders its status bar / popup text with. The
#     default (first probed) font is a generic one whose byte->glyph map does not
#     cover Czech; the original frames pinned a Latin-2 font and paired it with the
#     lat2-console codec (plugins/phrame_common/console_codec.py), the only
#     combination that renders the Czech status popups (Přehrávání, Pauza,
#     Interval: ...) correctly. This fim build supports PSF1 console fonts only.
#
#     The font is the phrame-installed copy (setup.sh), NOT the RPi OS one: the
#     console-setup-linux package's Lat2-VGA14.psf.gz on Trixie has a corrupted
#     0xC9 glyph, so 'ř' renders as a fragment. The bundled font is the known-good
#     Latin-2 VGA14 (public domain, "all console fonts are public domain by
#     nature" per console-setup's copyright) that the original frames used; it is
#     verified to render 'ř' correctly. Fall back to the system font only if the
#     installed copy is missing. An FBFONT in the environment wins over both.
_PHFRAME_FONT=/usr/local/share/phrame/Lat2-VGA14.psf.gz
[ -f "${_PHFRAME_FONT}" ] || _PHFRAME_FONT=/usr/share/consolefonts/Lat2-VGA14.psf.gz
export HOME="${HOME:-/root}"
export TERM=linux
export FBFONT="${FBFONT:-${_PHFRAME_FONT}}"

# -q (quiet): start with fim's lower status line off (_display_status=0). Without
# it fim paints its default info line -- filename, zoom, dimensions, size and the
# "C-h Help" hint -- across the bottom of every photo, and a fim restart brings it
# back. The button-feedback popups are unaffected: they set _display_status=1
# while shown and back to 0 after (input/phrame_input/statusbar.py), so they work
# regardless of this initial state.
exec /usr/bin/fim \
    -q \
    -c 'while(1){popen "nc -l 127.0.0.1 9999";}' \
    -T 0 -d /dev/fb0 -o fb "$PHOTO"