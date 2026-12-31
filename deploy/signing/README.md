# Release signing

Frames only apply configuration and updates that carry a valid signature
(ADR 0004). This directory holds the tooling and the **public** half of the
fleet key; the secret half lives only with the release engineer and is never
committed.

## One-time key setup (release engineer)

```sh
minisign-keygen -s phrame-fleet        # writes phrame-fleet.sec + phrame-fleet.pub
```

Commit `phrame-fleet.pub` here as `minisign.pub` (it is public). Keep
`phrame-fleet.sec` offline / in a password manager -- anyone with it can push
configuration to every frame.

## Cutting a release

```sh
# 1. Describe the release (engine pin is read from the vendor/epiframe
#    submodule: its pinned commit in this repository's index).
python3 deploy/signing/make-manifest.py --config-version v1.2.3

# 2. Sign it with the fleet secret key.
minisign -Sm MANIFEST.json -x MANIFEST.minisig   # -> MANIFEST.minisig
#   (minisign's default signature name is <file>.minisig, i.e. MANIFEST.json.
#    minisig; -x overrides it to the MANIFEST.minisig that verify.sh reads.)

# 3. Commit MANIFEST.json + MANIFEST.minisig, tag, push. Frames verify the
#    signature (deploy/signing/verify.sh) before ansible-pull applies anything.
```

## How a frame verifies

`deploy/ansible/pull.sh` checks out the pinned config revision and runs
`verify.sh`, which:

1. requires `minisign`, the fleet public key (`minisign.pub` or
   `$PHRAME_MINISIGN_PUB`), `MANIFEST.json` and `MANIFEST.minisig`;
2. checks the manifest's `config_version` matches the revision being applied;
3. verifies the manifest signature against the fleet public key.

Any failure exits non-zero, so an unverified or tampered config is never
applied -- the frame simply retries on its next timer tick.

> **Note:** `minisign.pub` is a placeholder until the fleet key is generated.
> Until then `verify.sh` fails loudly by design: an unsigned fleet must not
> configure itself.