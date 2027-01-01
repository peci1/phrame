# Architecture

The engine owns the photo pipeline and the control plane; the product layer
owns everything that is about *this device* (power, buttons, provisioning,
deployment) plus the plugins that express phrame policy. The two meet at three
seams: **plugin hooks** (source, pre/post-processing, ordering, web page), the
**localhost REST API** (control and status), and **systemd** (supervision,
ordering, watchdog). See ADR 0002 for why the tracks are split this way.

```mermaid
graph TD
  subgraph SRC[Sources]
    GD[Drive shared folders]
    SMB[NAS SMB/CIFS mount]
  end
  subgraph ENG[ePiframe fork - engine]
    SYNC[Incremental sync]
    IDX[(SQLite library index)]
    PRE[Preprocess ImageMagick]
    CACHE[(Panel-resolution cache + quota)]
    ORD[Ordering policy]
    VIEW[fbi / FIM display]
    WEB[Web UI + REST + QR]
    UPD[Updater with rollback]
  end
  subgraph PROD[phrame repo - product layer]
    PCAP[plugin captions]
    PORD[plugin ordering]
    PSMB[plugin smb]
    PROV[provision AP + portal]
    BTN[input daemon]
    PWR[power + watchdog]
    DEP[ansible playbook: OS + release + fleet]
  end
  GD --> SYNC
  SMB --> PSMB --> SYNC
  SYNC --> IDX
  IDX --> PRE --> CACHE --> VIEW
  IDX --> ORD --> VIEW
  PCAP --> PRE
  PORD --> ORD
  BTN --> WEB
  BTN --> VIEW
  PROV --> WEB
  PWR --> VIEW
  UPD --> VIEW
  DEP --> UPD
```

A Drive folder or an SMB share is indexed into SQLite in the background; the
indexer queues photos; one render worker turns each into a panel-resolution
JPEG with a burned-in caption inside the cache quota; the ordering policy
draws event batches from the index and keeps a recent window in a RAM file
(`/dev/shm`); the viewer blits ready renders through fbi; the web UI and REST
API expose status and control; the input daemon translates physical buttons
into REST calls; provisioning and power are independent services that only
ever talk to the engine through REST and systemd.

## Plugin versus core change

Everything expressible through the ePiframe plugin API (sources,
pre/post-processing, API endpoints, web pages, tiles, background threads)
lives in `plugins/` and is installed into the engine at build time. Everything
that needs a core change is a commit on the engine fork's `phrame` branch
(`vendor/epiframe`, a submodule; ADR 0020) — what began as a patch series now
lives in the fork's history:

- an ordering hook that lets a policy replace the default selection;
- a compositing hook so captions burn during the existing render pass rather
  than as a second pass;
- a cache quota / LRU setting.

## Key invariants

- **One control plane.** The legacy XML-RPC and direct `fim_client` control
  paths are retired for production; the engine's REST API with API keys is the
  only control plane (`fim_client.py` is kept under `test/manual/` as a probe).
- **State lives in SQLite, not files.** Index, sync state, render state,
  shown-history, event cursors and settings live in one WAL-mode database owned
  by the unprivileged service user.
- **Renders are content-addressed and atomic.** Cache key =
  `blake2b(source_id, remote_id, content_hash, panel_w, panel_h,
  caption_style)`. Writes go to a temp file, `fsync`, then `rename`, then the
  index row flips to `ready`; a boot-time sweep deletes orphans and re-queues
  rows stuck in `rendering`.

## Data model

SQLite schema (engine tables extended by phrame plugins):

```sql
CREATE TABLE sources   (id INTEGER PRIMARY KEY, kind TEXT,      -- drive|smb|local
                        label TEXT, config JSON, enabled INT DEFAULT 1,
                        last_sync TEXT, last_error TEXT);
CREATE TABLE photos    (id INTEGER PRIMARY KEY, source_id INT REFERENCES sources(id),
                        remote_id TEXT, path TEXT, content_hash TEXT,
                        taken_at TEXT, tz TEXT, lat REAL, lon REAL, place TEXT,
                        event TEXT,                       -- from folder structure
                        width INT, height INT,
                        state TEXT,                       -- queued|rendering|ready|broken
                        render_path TEXT, bytes INT, added_at TEXT,
                        UNIQUE(source_id, remote_id));
CREATE TABLE shown     (photo_id INT PRIMARY KEY, shown_at TEXT, seq INT);
CREATE TABLE event_cursors (event_id TEXT PRIMARY KEY, position INT,
                            last_shown_batch TEXT);        -- ADR 0013
CREATE TABLE settings  (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX photos_state ON photos(state);
CREATE INDEX photos_taken ON photos(taken_at);
```

## Contracts

Ordering policy (`plugins/phrame_ordering`, ADR 0013):

```python
class EventBatchPolicy:
    """Default selection mode: event-batched runs, chronological inside a run."""

    batch_min: int = 5
    batch_max: int = 10
    window: int = 64  # prev/next ring, kept in a RAM file (ADR 0018)

    def pick_batch(self, ctx) -> list[Photo]: ...  # weighted event draw + run
    def next(self, ctx) -> Photo: ...  # within run; new batch when done
    def previous(self, ctx) -> Photo | None: ...
    def record(self, photo, at) -> None: ...  # advance cursor; keep window
```

Event weight: `w(e) = recency_factor(latest taken_at in e) *
novelty_penalty(e)` — recency half-life ~120 days, an event is suppressed for
the last ~3 batches after it was shown; all constants configurable. A photo
taken within the fresh window (~7 days) earns the draw with `fresh_share`
(~0.5) probability, anchored at the photo itself, so newly added photos show
up promptly; the anchored run moves the event's cursor like any run.
Run start: random offset within the event, never before the event's cursor. The window
lives in `/dev/shm` (tmpfs): it crosses the per-photo-change `prepare`
subprocess boundary and survives service restarts, but never touches the SD
card and resets at reboot (ADR 0018).

Captions (`plugins/phrame_captions`):

- Date precedence: EXIF `DateTimeOriginal` → EXIF `DateTime` → Drive
  `createdTime`/`modifiedTime` → file mtime.
- Place: EXIF GPS → optional reverse geocode (off by default).
- Event: the configured subfolder segment(s) of the source path, with a
  per-source override map. **The same rules define "event" for ordering** —
  caption and batch always agree.

Device profile (`input/profile.yaml`, selected per device at deploy time):

```yaml
display: {width: 1024, height: 600, rotate: 0, dpi: null}   # the frame's panel
input: tphat | touch          # replaces touchphat-control.py / touchscreen-control.py
buttons:
  short: {A: next, B: prev}
  long:  {A: {hold_ms: 1500, action: qr}, B: {hold_ms: 3000, action: poweroff}}
power: {gpio: 17, active: low, debounce_ms: 50, hold_ms: 1500}
quota_mb: 6144
ordering:
  mode: event_batch          # default; pure recency-random kept as an option
  batch_min: 5
  batch_max: 10
  recency_half_life_days: 120
  event_novelty_batches: 3
  fresh_window_days: 7       # photos taken within this show up promptly
  fresh_share: 0.5           # probability a draw anchors at a fresh photo
```

systemd units (all committed; unprivileged except where noted):
`phrame-provision.service` (root oneshot, only while provisioning; ordered
before the engine and self-disabling), `phrame-engine.service` (service user),
`phrame-preconvert.service` (service user, the cache watcher),
`phrame-input.service`, `phrame-power.service`, hardware `bcm2835-wdt`
watchdog, `phrame-update.service` + `.timer` (root, jittered -- the playbook's
only invoker, ADR 0023; the `ansible-pull-phrame` pair is retired).

## Repository layout

```
phrame/
  README.md  LICENSE  pyproject.toml  uv.lock  .gitignore
  .github/workflows/ci.yml
  docs/{requirements.md,architecture.md,build-image.md,deploy.md,operations.md,
        device-survey.md,hardware-checklist.md}
  docs/adr/                               # decision records (docs/adr/README.md)
  docs/hardware/                          # original partition layout, power circuit
  deploy/
    image/{prepare.sh,prepare_rootfs.sh,prepare_boot.sh,prepare_boot.py,
           partitions.txt,README.md}
    ansible/{site.yml,README.md,inventory/,group_vars/,tasks/,
             roles/{base,network,users,watchdog,tweaks,boot,trim,updates,phrame,
                    release,fleet}/}
    signing/{minisign.pub,make-manifest.py,verify.sh}
    device/                               # setup.sh, units, sudoers, helpers
    fleet/                                # per-device sources/hostname/wifi
    vendor/                               # vendored touchphat / cap1xxx libs
  provision/phrame_provision/{...}        # first-boot AP + captive portal
  provision/templates/{portal.html,status.html}
  power/{phrame_power/...,phrame-power.service}
  input/{phrame_input/...,profile.example.yaml,phrame-input.service}
  webui/phrame_webui/{...}                # the phone web UI, page source in
                                          # templates/ (Jinja2 + assets)
  smb/phrame_smb/{...}                    # SMB/NAS share installer
  plugins/{phrame_common/,phrame_captions/,phrame_ordering/,phrame_preconvert/}
  vendor/epiframe/                        # the engine: git submodule of the
                                          # fork's `phrame` branch (pinned commit)
  test/{unit/,contract/,hit/,manual/,fixtures/}
  box/                                    # unchanged enclosure
```

The phone web UI's page source lives in `webui/phrame_webui/templates/`:
`index.html` is a Jinja2 template (autoescaping on) whose `{{ S.<key> }}`
expressions are the per-language strings of `i18n.py`, and `style.css` /
`app.js` are plain assets read as text and inlined, so the served artifact
stays one self-contained HTML file. The JavaScript's `I18N` object is the
whole translation table, injected as JSON — a new translated string needs no
second registration. The templates ride inside the package directory, so the
`.pth` source-tree launch and the A/B release slot carry them with no
packaging change.

## Risks

- **Upstream drift** — pin the fork's submodule commit; taking an upstream tag
  is a merge into the fork's `phrame` branch (ADR 0020), then a pointer bump.
- **GPL-3 compatibility** — the whole repo is GPL-3.0-or-later (ADR 0009).
- **ARMv6 render cost** — one worker, explicit `-limit`/`-define jpeg:size=`,
  quality fallback instead of dropping photos.
- **Zero W Wi-Fi on Trixie** — firmware pin (Trixie is the chosen base,
  ADR 0003); verified on real hardware in stage 2.
- **Drive API quotas** — service account, backoff, clear "re-share" UI.
- **SMB fragility** — `nofail` mount unit, `0600` credentials file, reconnect
  with backoff, degraded mode = cached renders.
- **Power cuts** — atomic writes, WAL SQLite, boot sweep.
- **Ordering fairness** — configurable half-life + coverage tests.
- **Fleet update storms** — jittered timers (public repos, no credentials).
- **Single-maintainer upstreams** — pin the fork's submodule and own the
  commits on its `phrame` branch.