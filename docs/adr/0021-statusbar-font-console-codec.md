# 0021. Statusbar font and the lat2-console codec

- **Status:** Accepted
- **Date:** 2026-12-28

## Context

The frame shows transient status messages (playback state, slide interval, the
web-UI address) as popups in fim's status bar -- as the original frames did.
fim renders that text with a Linux *console* font, byte by byte: each byte is an
index into the font's glyph table. Two things decide whether Czech renders:

1. **The font** (`FBFONT`), whose byte→glyph map must contain the glyphs.
2. **The text encoding** -- the bytes sent for each character must match that
   font's map. The original frames paired a Latin-2 console font with a custom
   charmap they shipped as the `lat2-console` codec
   (`legacy/util/lat2_console_codec.py`). That charmap is **not** ISO-8859-2 and
   **not** UTF-8; it is a custom table.

This matters because the statusbar popups are being (re)introduced: without the
matching font+codec pair the Czech messages render as garbage.

## Decision

**Port the codec, bundle a known-good font.**

- **Codec:** `input/phrame_input/console_codec.py` is a faithful port of the
  original `lat2_console_codec` charmap (the 256-entry table is generated
  verbatim from the legacy module; `encode` maps each character to its font byte,
  unknown characters fall back to `?` so a popup can never fail over one glyph).
  It lives with the input daemon because the statusbar popups are the daemon's
  (the engine sends fim only `reload`, never popup text).
- **Font:** `deploy/device/phrame-fim.sh` sets `FBFONT` to the phrame-installed
  Latin-2 VGA14 font (`/usr/local/share/phrame/Lat2-VGA14.psf.gz`, installed by
  `deploy/device/setup.sh`), falling back to the system font only if it is
  missing. This fim build supports **PSF1** console fonts only (it rejects PSF2).

### Why a bundled font instead of the RPi OS one

The `Lat2-VGA14.psf.gz` shipped by Raspberry Pi OS (Trixie, `console-setup-linux`
1.221-1) has a **corrupted glyph at byte 0xC9** (`ř`): it renders as a two-pixel
fragment instead of the letter. Verified by extracting that font's 0xC9 glyph
directly -- it is a fragment, while every other Latin-2 glyph (á, é, í, ý, ů,
ň, ť, ď, ě, š, č, ž, ...) is intact. The bundled font is the known-good Latin-2
VGA14 (public domain -- console fonts are public domain by nature, per
`console-setup`'s own copyright) that the original frames used; with it, `ř`
renders correctly (verified on the frame's framebuffer: the 0xC9 glyph is the
full `ř`).

The font is a bitmap console font, so it is small (2.4 kB) and cheap to bundle;
bundling it also makes the frames' statusbar rendering independent of whatever
`console-setup-linux` version a given OS image ships.

## Consequences

- The statusbar popups render Czech correctly on every frame, regardless of the
  OS's `console-setup-linux` version.
- `FBFONT` in the environment overrides the bundled/system font (for tuning).
- The codec table lacks a few capitalised Czech letters (Č, Ň, Ó, Ř, Ů, Ý) --
  exactly as the original table did. The statusbar messages are sentence-case and
  fully covered; an uncovered character would render as `?`.
- This covers the font+encoding layer only. *When* the statusbar popups are
  shown (the trigger mechanism) is a separate decision.