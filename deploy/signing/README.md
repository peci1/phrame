# Release signing

Frames only apply configuration and updates that carry a valid signature
(ADR 0004). This directory holds the tooling and the **public** half of the
fleet key; the secret half lives only with the release engineer and is never
committed.

## One-time key setup (release engineer)

```sh
minisign-keygen -s phrame-fleet        # writes phrame-fleet.sec + phrame-fleet.pub
```

Commit `phrame-fleet.pub` here as `minisign.pub` (it is public). Anyone with
the secret key can push configuration to every frame, so it gets a home that
cannot leak through ordinary file operations.

### Where the secret key lives: the system keyring

The secret key (and its passphrase) belongs in the **system keyring**
(Secret Service -- GNOME Keyring, KWallet), looked up with `secret-tool` at
signing time. It cannot be `git add`ed, `rsync`ed into a backup or copied by
a stray `cp -r ~`, and it is encrypted at rest under the desktop login --
the same store that holds the fleet age identity (see the fleet-config
repository README):

```sh
# 1. the secret key file itself
secret-tool store --label='phrame fleet minisign secret key' \
    service phrame item fleet-minisign-sec < phrame-fleet.sec

# 2. its passphrase (typed at the prompt, never in shell history)
read -rs PASS && printf '%s' "$PASS" |
    secret-tool store --label='phrame fleet minisign password' \
        service phrame item fleet-minisign-pass && unset PASS
```

Then delete the loose file (`shred -u phrame-fleet.sec`) -- or keep the master
copy in your password manager next to the age identity, so a wiped laptop does
not mean a re-keyed fleet. Migrating a key stored anywhere else (e.g. a
downloads folder) is the same two `secret-tool store` commands.

`secret-tool lookup` needs an unlocked session keyring: on a desktop, the
login unlocks it automatically; over plain SSH or on a locked keyring it
fails. Headless/CI builds have no keyring -- point `PHRAME_MINISIGN_SEC` at
the key file and `PHRAME_MINISIGN_PASS` at its passphrase (see below).

## Cutting a release

```sh
# 1. Describe the release (engine pin is read from the vendor/epiframe
#    submodule: its pinned commit in this repository's index).
python3 deploy/signing/make-manifest.py --config-version v1.2.3

# 2. Sign it with the fleet secret key from the system keyring.
deploy/signing/sign-release.sh -x MANIFEST.minisig MANIFEST.json
#   The key is written to a tmpfs-backed temporary directory for the duration
#   of the run only (minisign needs a real file) and the signature is verified
#   against the fleet public key before the script exits 0. For a headless
#   build, prefix with PHRAME_MINISIGN_SEC=<key file> PHRAME_MINISIGN_PASS=...

# 3. Commit MANIFEST.json + MANIFEST.minisig, tag, push. Frames verify the
#    signature (deploy/signing/verify.sh) before the updater applies anything.
```

## Cutting a fleet-config release

The fleet-config repository (`phrame-fleet-config`, checked out gitignored at
`deploy/fleet/`) is a **signed release channel of its own**: `phrame-update.sh`
and `phrame-bootstrap.sh` pull its newest signed `v*` tag, verify it with this
same `verify.sh` (same pinned trust anchor) and apply it -- independently of
application releases. Same flow, with `--repo-dir` pointing the manifest tool
at the fleet checkout:

```sh
python3 deploy/signing/make-manifest.py --repo-dir deploy/fleet --config-version v1.0.1
deploy/signing/sign-release.sh -x deploy/fleet/MANIFEST.minisig deploy/fleet/MANIFEST.json
git -C deploy/fleet add MANIFEST.json MANIFEST.minisig <changed files> \
    && git -C deploy/fleet commit -m "config release v1.0.1" \
    && git -C deploy/fleet tag v1.0.1 && git -C deploy/fleet push --tags
```

The fleet manifest is minimal (version + revision; no engine pin, no plugin
set) -- `verify.sh` only requires `config_version` to match the tag.

## How a frame verifies

`phrame-update.sh` (and `phrame-bootstrap.sh` on first boot) check out the
pinned tag and run `verify.sh` before applying anything, which:

1. requires `minisign`, the fleet public key (`minisign.pub` or
   `$PHRAME_MINISIGN_PUB`), `MANIFEST.json` and `MANIFEST.minisig`;
2. checks the manifest's `config_version` matches the revision being applied;
3. verifies the manifest signature against the fleet public key.

Any failure exits non-zero, so an unverified or tampered config is never
applied -- the frame simply retries on its next timer tick.

> **Note:** the in-repo `minisign.pub` is the *upstream default*; the key a
> frame actually trusts is the one pinned at `/etc/phrame/minisign.pub` at
> imaging time (see "Release signing: the trust anchor" in `docs/deploy.md`).
> A fork signs with its own key and pins it in its fleet config -- it never
> edits this file. A missing key fails closed either way: an unsigned or
> unverified fleet must not configure itself.