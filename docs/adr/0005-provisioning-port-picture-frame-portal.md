# 0005 — Provisioning: port picture-frame's AP + captive portal

- Status: Accepted (2026-12-25)

## Context

The product must provision Wi-Fi with **no keyboard and no monitor beyond the
panel**: with no network configured it raises an access point, shows a QR code
of a captive-portal URL on the panel, lets the owner submit credentials from a
phone, and falls back to AP mode on failure. ePiframe has no such flow;
**picture-frame** (MateEke/picture-frame, Apache-2.0) ships exactly this and
it is verified on a Zero W.

## Decision

Port picture-frame's access-point and captive-portal logic into
`provision/phrame_provision/`, adapted to **NetworkManager** (`nmcli`) and
wired to the phrame button/QR bindings. It runs as its own service that
disables itself once provisioning completes; afterwards Wi-Fi changes go
through the engine's web UI/REST API, so there is no second long-lived root
service.

## Consequences

- picture-frame is Apache-2.0: the ported files keep their license header and
  a NOTICE/attribution entry; the phrame repo as a whole stays GPL-3.0
  (compatible — Apache-2.0 is a GPL-3.0-compatible one-way license).
- Rejected: a from-scratch provisioning service and patching ePiframe's
  installer (both more work for the same result).
- The QR helper idea from `legacy/connection_info.py` is reused, not imported.

## Implementation note (2026-12-27)

Implemented as original modules (`provision/phrame_provision/`: `nmcli.py`,
`portal.py`, `panel.py`, `ops.py`, `__main__.py`) following picture-frame's
*pattern* -- self-hosted AP, captive portal, QR on the panel, fallback to the
AP on failure -- rather than translating its Go code, so there are no ported
files and no attribution headers apply (the Apache-2.0 clause above stays on
file should any code ever be taken from it). Two deviations from the letter of
the decision, both deliberate:

- The panel QR carries a **WiFi setup code** (`WIFI:S:...;;`), not a bare
  portal URL: the owner's phone must join the AP before it can reach the
  portal, and scanning a setup code joins it (the SSID/password are also drawn
  as text under the code, so the AP can be joined by hand). The portal itself
  is a stdlib `http.server` app on the AP (NM shared mode), answering every
  unknown path with a redirect to the form so iOS/Android captive-portal
  checks open it.
- A failed connect attempt drops the AP (NetworkManager switches the radio
  away from AP mode), so the implementation re-raises it with the same
  credentials before returning to the portal for the retry -- the state
  machine's "AP stays up across retries" contract holds in reality because of
  this, not because the hardware keeps it up.

Verified on the frame (happy path: network ready -> immediate handover, no AP,
self-disable); the live AP/portal flow is tested by the owner in a later
session (`--force-ap` raises the AP on a provisioned frame for that test).

## Implementation note (2026-12-28): the AP advertises plain WPA2 (PMF disabled)

The owner's first live AP test failed: their laptop (NetworkManager 1.22)
classified the `phrame-setup` beacon as **"WPA2 WPA3"**, built a **WPA3-SAE**
profile, and the SAE authentication was never answered (NM retried until
"association took too long"). The AP is WPA2-only (`key-mgmt wpa-psk`), but
with PMF at NetworkManager's default, wpa_supplicant's AP mode makes clients
classify the beacon as WPA3-capable -- and the AP never answers the SAE those
clients then attempt, so it looks broken to exactly the devices provisioning
the frame.

Cycling `wifi-sec.pmf` on the frame while the laptop scanned: `0` (default),
`2` (optional) and `3` (required) all read "WPA2 WPA3"; **`1` (disable) reads
plain "WPA2"**, and the laptop then joins with a WPA2/PSK profile (association
-> DHCP -> portal verified end to end). `raise_ap` now disables PMF and
re-activates the hotspot so the beacon never advertises WPA3. Trade-off: the
setup AP gives up PMF (802.11w) -- acceptable for a short-lived,
owner-present AP, and the one configuration every client joins reliably.

## Amendment (2026-12-29): provisioning ships in the image, on the system python

**The problem.** Provisioning ran on the production venv
(`/opt/phrame/venv/bin/python`), installed by `deploy/device/setup.sh` -- but
that script only runs *after* the application is installed, and installing it
needs a network. On a factory-fresh frame with no Wi-Fi configured the
bootstrap's `Wants=phrame-provision.service` resolved to **nothing** (the unit
did not exist yet), so the access point came up on the **second** boot at the
earliest. A frame nobody had configured was dark until someone powered it twice.

**The decision.** The image installs the provisioning tree, its unit and the
wrapper `deploy/device/phrame-provision.sh`, and enables the unit under
`phrame.target` before the bootstrap. The unit's `ExecStart` is the wrapper,
which picks the interpreter: the venv when it exists, the **system python**
when it does not. That is the one documented exception to "the venv everywhere":
the venv cannot exist before the application is installed, and provisioning is
what makes installing possible -- so the choice has to be explicit rather than
a path baked into a unit file.

**Why the system python is safe here, and what would break it.** The
provisioning code imports nothing beyond the standard library, `segno` and
Pillow, so `deploy/image/customise.sh` installs `python3-segno`, `python3-pil`
and `fonts-dejavu-core` with apt (the panel QR falls back to Pillow's bitmap
font if the fonts are absent, so a missing font degrades rather than fails).
`test/unit/test_provision_first_boot.py` walks the package's imports and fails
if a third-party module appears that the image does not install -- otherwise the
first person to add, say, a `requests` call to the portal would break first boot
on every frame, and break it on a machine with no network, which is the one
moment that cannot be fixed remotely.

**Ordering.** The unit is `Before=phrame-engine.service phrame-bootstrap.service`
and the bootstrap keeps its `Wants=`/`After=` pair: the order holds whichever
unit systemd pulls in first. Both are wanted by `phrame.target`, so a frame
booted into `multi-user.target` (the maintenance mode) still does not provision.

**What this does not change.** Once the application is installed the wrapper
uses the venv like every other phrame process, the unit disables itself after a
successful handover, and Wi-Fi changes afterwards go through the engine's web
UI. The live AP test still needs the owner at the frame -- it is the first item
on the hardware checklist, and `sudo phrame-ap` remains the manual entry point.

## Implementation note (2026-12-31): the AP serves its own DHCP + DNS (captive-portal detection)

**The problem.** The owner's live AP test never reached the portal: the phone
joined `phrame-setup`, got an address, but its captive-portal check
(`captive.apple.com`, `connectivitycheck.gstatic.com`) failed, so the phone
declared the Wi-Fi "no internet", fell back to mobile data, and would not open
`10.42.0.1` over it. The cause is NetworkManager's shared-mode dnsmasq: it is a
pure forwarder, and in AP mode there is no upstream, so it REFUSES every query.
It cannot be made to hijack DNS -- it ignores `/etc/dnsmasq.conf` (a valid
`address=` there had no effect, verified on the frame) and NM exposes no hook to
add one.

**The decision.** Stop using shared mode. The AP comes up as a manual-IP profile
(`ipv4.method manual`, `10.42.0.1/24`, PMF off) and `nmcli.py` runs its own
dnsmasq for the AP's DHCP and DNS with `address=/#/10.42.0.1` -- every name
resolves to the portal, so the phone's probe reaches it, the portal redirects,
and the phone detects the captive portal and opens the form. `bind-interfaces`
keeps that dnsmasq on the AP address only, so it never collides with a resolver
already on the frame. Teardown stops it (`pkill -f` on the config path) and
deletes the profile; the cancel helper (`phrame-ap-cancel`, run by a press of
the Wifi key -- short or long -- while the AP is up) does the same, so the owner
can always leave AP mode from the buttons.

The hijack syntax and the manual-IP AP profile were verified on the frame
(`dnsmasq --test`; `nmcli connection add ... mode ap ipv4.method manual`), and
the unit tests pin the argv and the generated config. The live captive-portal
detection still needs the owner's phone at the frame.