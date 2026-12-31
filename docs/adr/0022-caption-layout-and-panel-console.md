# 0022 — Caption layout, and keeping the console off the panel

- **Status:** Accepted
- **Date:** 2026-12-28

## The caption layout follows the photo

A landscape photo gets a **translucent dark stripe across the top** carrying the
caption — the event on the left, the date on the right of one line — over the
**full-size** photo: nothing is reserved, so the picture is not shrunk to make
room for the words, and the stripe keeps the caption readable over a bright sky.
The stripe's opacity is `stripe_alpha` (102, i.e. 40 % black; 0 turns it off).

> **Superseded 2026-12-29.** The first revision reserved a black bar at the top
> and scaled the photo down below it, so the caption never covered the picture.
> That cost a fifth of the photo's height on every landscape photo. The stripe
> over the full-size photo keeps the caption readable for far less of the
> picture; `RENDER_FORMAT` 6 reconverges the cache once for the change.

A
portrait photo keeps the whole panel and has the event's **hierarchical levels
written one per line** from the top left, with the date on the first line at
the top right, so the date stays in the same corner in both layouts.

Which of the two a photo gets is decided from the photo, not from its name:
the engine's conversion fits the photo into the panel and fills the rest with a
flat colour, so the rectangle of pixels differing from that colour *is* the
photo, and whether it is taller than it is wide decides the layout
(`phrame_captions.layout.content_bounds`). The `layout` setting
(`auto`/`stripe`/`overlay`) overrides it for a frame that wants one look; the
earlier name `top_bar` still means `stripe`.

The layout is part of the rendered bytes, so it goes through the pre-convert
fingerprint like every other caption setting: changing it reconverges the cache
(`RENDER_FORMAT`), and a plain app update does not.

## The console must stay on tty1 (amended 2026-12-28)

> **Amended after a bench incident.** The original advice here -- *drop*
> `console=tty1` -- made the frame **fail to boot**. With only the serial
> console, this Zero W stalls early in the kernel, below systemd: the journal
> stays empty, the network never comes up, and the panel freezes on the
> firmware logo. RPi OS ships `console=tty1` in its stock cmdline for a reason
> and the frame needs it. `panel_console` in `deploy/image/customise.sh` now
> *ensures* the token is present rather than stripping it, so a frame whose
> cmdline lost it is healed instead of left hanging.

The panel still belongs to `fim`, and the original concern was real -- the
kernel console and fim's own status line both draw over the photo. It is now
addressed without touching the cmdline:

- **getty** stays masked (`getty@tty1.service`, `console-getty.service` in
  `TRIM_MASK`), so no login prompt or getty cursor appears.
- **fim runs with `-q`** (`deploy/device/phrame-fim.sh`), starting it with its
  lower status line off (`_display_status=0`). Without that, fim paints its
  default info line -- filename, zoom, dimensions, size, "C-h Help" -- across
  the bottom of every photo, and a fim restart brings it back. The button
  feedback popups are unaffected: they set `_display_status=1` while shown and
  back to `0` after (`input/phrame_input/statusbar.py`).
- Boot messages still scroll during startup (`console=tty1`), then fim takes
  the panel over and the console is idle.

A consequence worth knowing: the framebuffer capture does **not** show the
cursor, because a DRM cursor is composited by the display hardware on top of
the framebuffer. Debugging it by reading `/dev/fb0` therefore shows a clean
photo while the panel still has a cursor on it.