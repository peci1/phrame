# 0003 — OS: Raspberry Pi OS Lite 32-bit

- Status: Accepted (2026-12-25); amended (2026-12-26): **Trixie** chosen,
  with the Cypress firmware pin.

## Context

The target hardware is a Raspberry Pi Zero W: **ARMv6, 512 MB RAM**, single
core ~1 GHz, microSD storage. That excludes most "atomic" options — Ubuntu
Core, Fedora IoT, openSUSE MicroOS and balenaOS target armv7/arm64. NixOS
supports the Zero W but publishes **no armv6 binary cache**, so every package
would be cross-built from a fast host.

## Decision

**Raspberry Pi OS Lite 32-bit, Trixie**, with the Zero W Wi-Fi firmware pin.
The engine targets it (ePiframe supports "Raspberry Pi OS Bookworm or
Trixie", Python 3.11+ with no upper bound); Trixie ships Python 3.13 and
piwheels serves `cp313` armv6 wheels for the C-extension dependencies
(verified 2026-12-26: e.g. Pillow `cp313-linux_armv6l` exists).

Choosing the newest supported base is what buys the "no major OS upgrades"
property: Debian 13 (Trixie) receives security updates into the 2030s (LTS
horizon ~2030), so a frame deployed today should never need a distro upgrade
within its working life. Point releases and security updates stay unattended
(ADR 0004); a *major* upgrade is a deliberate, tested event — re-image from
the recipe — never an automatic step (ADR 0004).

Known trap, now the chosen mitigation: a Zero W can lose Wi-Fi on Trixie
because `firmware-nonfree+rpt3` selects the wrong Cypress firmware. The image
recipe pins the working Cypress firmware and holds the offending package —
verified on real hardware before anything is built on top (stage 2).

The stage-2 ImageMagick gate **passed (2026-12-27, on the frame)**: RPi OS
Trixie's `apt install imagemagick` (ImageMagick 7.1.1, `armhf`) runs on this
ARMv6 Zero W — `convert -version` and a real conversion both succeed. The
armhf ImageMagick met on the old Stretch bench SIGILLed because that build was
ARMv7/Thumb-2, but RPi OS's armv6 baseline is fine. No source-build fallback is
needed, so the Stretch-era `build-im.sh`/`build-freetype.sh`/`build-toolchain.sh`
workarounds are removed (the frame's FreeType is modern too — the caption
burn-in works from apt Pillow).

## Rolling-release distros checked (2026-12-26)

"Could a rolling distro remove major upgrades entirely?" was investigated
against the live repositories:

- **Arch Linux ARM** — dropped ARMv6: its platform list carries only
  armv7/armv8 devices (Pi 2/3/4/Zero 2); the armv6 platform pages are gone.
- **Void Linux** — no `armv6l`/`armv6l-musl` repositories (the current repo
  index lists only aarch64, armv7l, i686, x86_64).
- **Alpine Linux** — still ships an armhf (ARMv6 hard-float) repository, the
  only one found that still builds for the Zero W's ISA — but its musl +
  OpenRC + busybox userspace is a different product: the systemd units,
  glibc-linked Python wheels (piwheels) and ansible roles would all need
  re-validation, and it is semi-rolling (6-month releases), not a rolling
  upgrade path.
- **Debian sid/unstable** — `armel` (soft-float ARMv5/ARMv6) is gone;
  `armhf` targets ARMv7 and SIGILLs on this CPU (seen on the bench).
- **Gentoo** — source-based; building Python, Pillow and ImageMagick on a
  512 MB single-core ARMv6 is not a deployment model.
- **NixOS** — no armv6 binary cache (everything cross-built from a fast
  host); atomic generations would solve upgrades elegantly, but the build
  burden outweighs it.

And rolling would not deliver the goal anyway: on ARMv6 "rolling" means
perpetual small upgrades with source builds for everything lacking a binary
— more upgrade risk than a stable base with a long support horizon.

## Consequences

- Rejected: NixOS armv6 (no cache), Ubuntu Core (snap-store distribution, no
  armv6), custom Yocto (effort), balena/Fedora/MicroOS (no armv6).
- OS-level atomicity is not available; update safety comes from the
  application-level A/B scheme (ADR 0004, ADR 0010) plus `unattended-upgrades`
  with a reboot window.
- If the hardware is ever swapped for a 64-bit Pi, the atomic-distro
  ecosystem (RAUC/Mender) reopens — out of scope for phase 1.