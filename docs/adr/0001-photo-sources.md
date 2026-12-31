# 0001 — Photo sources: Google Drive shared folders + SMB/CIFS

- Status: Accepted (2026-12-25)

## Context

The original requirement list named Google Photos as a source. Google removed
the `photoslibrary*` read scopes on 31 March 2025: an app may now read only
content it created itself, the replacement Picker API is client-side and
per-photo, and shared albums were removed. Two independent frame projects
dropped Google Photos for this reason. What still works for "family shares
photos" without operating a server: Drive shared folders (official Drive API
v3, already prototyped in the legacy code) and NAS SMB/CIFS shares (already a
requirement).

## Decision

Support exactly these photo sources:

1. **Google Drive shared folders** — any number, merged into one pool.
2. **NAS SMB/CIFS shares** — any number, merged into the same pool.

Photos from all enabled sources are shown together; there is no profile
switching. Duplicate content across sources is deduplicated by hash.

## Consequences

- The source interface stays generic so a self-hosted hub (Immich /
  nextCloud Photos) or a shared-album scraper can be added later without
  rework; neither is committed to.
- No Google OAuth app verification is needed for the service-account model
  (see ADR 0011).
- miniDLNA/UPnP browsing is out of scope — the SMB share covers the NAS case.