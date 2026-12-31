# 0010 — App-level A/B only in phase 1

- Status: Accepted (2026-12-25)

## Context

True OS atomicity would need a dual-rootfs A/B scheme (RAUC or a custom
updater) with a bootloader `root=` switch. The current card layout is a 43 MB
fat32 boot partition plus one ext4 root; adding a second rootfs on a Zero W is
a large partitioning risk for marginal gain, and OS updates are rare.

## Decision

Phase 1 uses **application-level A/B only**: the engine + plugins + patch
series install into an inactive slot, switch, restart, and commit only after a
health heartbeat, with automatic rollback of version and settings on failure
(ADR 0004). The single ext4 root keeps a dedicated, quota-bound render cache.

## Consequences

- OS updates go through `unattended-upgrades` + a reboot window rather than an
  atomic image swap.
- Revisit dual-rootfs in phase 2 only if OS updates prove risky in the field.
- A move to 64-bit hardware would reopen this (atomic-distro ecosystem), but
  that is out of scope.