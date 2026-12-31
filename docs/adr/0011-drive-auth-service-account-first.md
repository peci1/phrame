# 0011 — Drive auth: service account first, verified app later

- Status: Accepted (2026-12-25) — supersedes the legacy installed-app OAuth flow

## Context

The legacy `datasources/gdrive.py` used the deprecated installed-app OAuth
flow (`oauth2client`, interactive `run_flow`, scope `drive.metadata.readonly`,
a **committed** `client_secret.json`). That cannot run headless, cannot
download content, and expires. Two sustainable models exist:

- **Service account:** the family shares folders with one service-account
  e-mail; a private key mints tokens forever, no user consent, no verification,
  no expiry. This is what ePiframe already implements.
- **Real OAuth app (device flow):** a one-time user consent, a refresh token
  per frame. Needs Google app verification: a *Testing* app expires refresh
  tokens after 7 days (unusable for a frame that is off most of the time);
  *Production, unverified* works without expiry but shows a one-off warning
  screen; *Production, verified* removes the warning after review.

## Decision

**Go with the service account first.** The Drive source authenticates with a
service-account key; the family shares each folder with the service-account
address. Keep the door open for the verified-app approach later by:

- putting authentication behind a small **token-provider abstraction** in the
  Drive source plugin, so a `ServiceAccountProvider` (now) and an
  `OAuthDeviceFlowProvider` (later) are interchangeable;
- designing the provisioning portal so a "Sign in with Google" step can be
  added as an optional first-boot step without restructuring;
- never requesting the full `drive` scope — `drive.readonly` is the maximum
  for either model (full `drive` needs a paid annual CASA assessment).

## Consequences

- The committed `client_secret.json` is removed from the index and **must be
  rotated** (it stays in git history, so treat it as compromised). For an
  installed app the client secret is public by design, but it is tied to a GCP
  project and should still be rotated.
- A leaked service-account key grants read access to all shared folders
  forever — keys live `0600` under the service user, never in the repo, never
  in backups.
- If the verified-app path is ever taken: go to **Production status with
  `drive.readonly` from day one**, accept the unverified warning initially,
  submit for verification later, and use the **device flow** for headless
  consent (QR + user code, shown during provisioning).
- Remaining risk either way: Google can change policy with little notice (the
  Photos API shutdown is the precedent).