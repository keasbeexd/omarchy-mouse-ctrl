# Mouse CTRL v5: OpenMouse plan

Status: draft from the 2026-12-03 planning session. Nothing here is built
yet. v4's plan ([v4-plan.md](v4-plan.md)) stays as the record of how the
current panel, wizard and safety model came about.

## Goal

Mouse CTRL works with any mouse that has a known protocol, not only the two
we decoded ourselves. Plug a mouse in, set it up once in the panel, change
its settings from the bar.

## The change in one paragraph

Decoding mice one family at a time does not scale: v4 covers two families.
[OpenMouse](https://openmouse.app) maintains `@openmouse/protocol`
(AGPL-3.0-or-later, repo `OpenMouse-Project/mouse-protocol`): about 118 HID
drivers, a 764-mouse catalog, captures and protocol notes, with releases
almost daily. It is written for browsers (WebHID). v5 runs those drivers
on Linux over hidraw and keeps everything Mouse CTRL adds on top: the
Omarchy panel and bar, the guided setup, confirm-then-write-test before any
write, profiles, udev access, and write logging. Mouse CTRL moves to
AGPL-3.0-or-later so it can ship their code.

## Spike result (2026-12-03, read-only)

`@openmouse/protocol` 0.66.0 on the owner's G-Wolves HSK Pro 4K (dongle
`33e4:5807`):

- The registry (`createSupportedClient`) picked the right one of the
  dongle's three hidraw nodes by itself: usage page `0xffff`, one 64-byte
  feature report, id 0. Same channel as `gwolves_hts`.
- `GWolvesXviHidClient.readStatus()` returned battery, DPI, polling rate
  (and the 4K dongle's rate list), lift-off, motion sync, angle snapping,
  sleep, debounce, firmware and the button map. Every value matched
  `mousectrl read`.
- Missing compared with ours: the DPI stage table and per-stage LED colors
  (status carries the current DPI only). OpenMouse lists this product as
  recognition-grade, not verified on hardware.
- Writers on that client: `setDpi`, `setPollingRate`, `setLiftOffDistance`,
  `setSleepTimeout`, `setDebounceTime`, `setMotionSync`,
  `setAngleSnapping`, `setButtonMapping`.
- Needed shims: a WebHID-shaped device built from sysfs (`uevent` for
  ids and name, `report_descriptor` parsed into collections), and
  `globalThis.window = globalThis` (drivers call `window.setTimeout`).

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Driver source | `@openmouse/protocol` first, then ratbagd, then the generic read-only view | Coverage comes from OpenMouse; ratbagd still covers mice OpenMouse does not |
| Our own families | Kept only until OpenMouse matches them, then deleted | `gwolves_hts` and `pulsar_nordic` are verified on hardware and the HSK's stage table and colors are not in OpenMouse yet. We send our evidence upstream instead of maintaining a second copy |
| Backend language | Python stays the server; Node runs the drivers in a child process with no device access | HID feature reports need `ioctl`, which Node cannot do without a native addon, and the marketplace treats a compiled addon as a binary it cannot inspect. Python is needed either way, so the tested v4 server, profiles, udev, lock and safeio code stay |
| Device I/O | Only the Python server opens `/dev/hidraw*`; the Node host asks for every report over its pipe | One process owns descriptors, the device lock and the write log; the Node host cannot touch a file or device |
| Shipping their code | Vendored: the package's built `.js` files only, at a pinned version, with its LICENSE and an `UPSTREAM` record (npm version, tarball SHA-256, upstream commit) | The marketplace reviews the exact commit; downloading or `npm install` at run time is a supply-chain blocker. 287 files, 4.4 MB, none over 200 KB: inside the scanner's limits (1,000 files, 8 MiB, 512 KiB per file) |
| Updating it | `scripts/update-openmouse.sh <version>`: fetch the tarball, check its npm integrity hash, replace `vendor/`, rerun tests | One reviewed diff per update, no self-update |
| Node | `/usr/bin/node`, which Omarchy's base packages include (`nodejs`) | No manual-setup label |
| Write gate | Unchanged: confirm readings, then writes are unlocked per setting. Verified means our hardware evidence, or a product OpenMouse marks verified for that exact connection; everything else needs the write test | Most OpenMouse products are recognition-grade. The write test is what makes them safe to unlock |
| Access | The udev rule lists the mice that have been set up (vendor:product, config interface), not a fixed family list | 700+ products cannot be listed ahead of time; v4.0.4 already writes per-product, per-interface rules |
| License | AGPL-3.0-or-later for all of Mouse CTRL | Required to bundle their code, and the owner's preference |

## Architecture

```
Panel.qml / Wizard.qml / Backend.qml       unchanged protocol (serve JSON lines)
        │
mousectrl/ (Python, stdlib only)
  server.py, api.py, profiles.py, udev.py, lock.py, safeio.py, hidraw.py, fingerprint.py
  registry.py           order: openmouse → families (transitional) → ratbag → generic
  openmouse.py          Driver adapter: spawns the host, maps status ↔ capabilities,
                        serves the host's hid requests on the open hidraw descriptor
  families/             gwolves_hts, pulsar_nordic (removed in phase 6)
  families/ratbagd.py   ratbagd as a family, read and write (owner decision 2026-12-03)
  ratbag.py, generic.py the D-Bus client; the generic view unchanged
host/ (Node, ESM, no dependencies)
  host.mjs              loads vendor/, builds WebHID-shaped devices from the
                        fingerprint the server sends, runs createSupportedClient,
                        readStatus and set*; every report goes back over stdio
  descriptor.mjs        report descriptor -> WebHID collections
vendor/node_modules/@openmouse/protocol/   pinned dist/*.js, package.json, LICENSE, UPSTREAM
```

Host process: `/usr/bin/node --permission` with read access to `host/` and
`vendor/` only and `--disallow-code-generation-from-strings`, a cleared
environment and its own process group. Checked on Node 26: file reads
elsewhere, file writes, child processes and network connections all fail
with `ERR_ACCESS_DENIED`. Messages are size-capped JSON lines both ways; a
request that outlives its deadline or an oversized line stops the host.

### Capability mapping

The panel keeps drawing from capabilities; `openmouse.py` builds them from a
client's `MouseStatus`, its `ui` hints and the `set*` methods it has.

| MouseStatus | Capability | Writer |
|---|---|---|
| `batteryPercent`, `batteryState` | `battery` | none |
| `dpiStages` (when present) | `dpiStages` | the driver's stage setter |
| `dpi` with `ui.dpiStageEditor` or `getDpiOptions()` | `dpiStages` or a single-DPI kind | `setDpi` |
| `pollingRateHz`, `supportedPollingRates` | `enum` | `setPollingRate` |
| `liftOffDistance`, `supportedLiftOffDistances` | `enum` | `setLiftOffDistance` |
| `motionSync`, `angleSnapping`, `rippleControl` | `toggle` (null hides it) | `setMotionSync`, `setAngleSnapping`, … |
| `sleepTimeout`, `getSleepOptions()` | `duration` | `setSleepTimeout` |
| `debounceMs` | `enum` | `setDebounceTime` |
| `firmware`, `connectionType`, `connectionDetail` | `info` | none |
| `buttonMappings`, `buttonOptions` | one `enum` per button, `buttons` group | `setButtonMapping` |
| `lighting` | new kind `lighting` (later) | per driver |

Fields with no mapping are shown nowhere and listed in **Copy report**, so
gaps are visible. The `ui` hints decide what is hidden (`hideRippleControl`,
`hideUnsupportedPollingRates`, …).

## Phases

0. **Relicense.** LICENSE, manifest `license`, README: AGPL-3.0-or-later.
   Own PR, before any OpenMouse code lands.
1. **Host, read-only.** Vendor 0.66.0, `host/host.mjs`, `openmouse.py` with
   the mapping above, behind the families in the registry order so nothing
   changes for set-up mice. Check on the HSK that every OpenMouse reading
   matches `gwolves_hts`, and with the X2H through the 4K receiver.
2. **Writes.** The write test and writes through `set*`, read back through
   `readStatus`. Tested on both mice. Our families stay first in the
   registry order until phase 6: OpenMouse first would cost the HSK its
   stage table and colors.
3. **Setup and access.** Detect labels each mouse by its OpenMouse driver
   and verified state; the udev rule is built from set-up mice.
4. **Panel.** `buttons` kind and renderer; single-DPI fallback for drivers
   with no stage table; `lighting` if time allows.
5. **Upstream.** PRs to `mouse-protocol` with our evidence: HSK Pro
   (`0x5807`/`0x5808`) and X2H mini (report-8 family) verified on
   hardware, the HSK's stage table and stage colors. Their CONTRIBUTING
   asks for exact product id and connection path before `verified: true`.
6. **Retire families.** When a released `@openmouse/protocol` covers
   everything ours does for a mouse, delete our driver for it and its
   evidence moves to their repo. `docs/contributing-a-family.md` points
   contributors to OpenMouse.
7. **Release 5.0.0.** Plugin security checklist (the Node host and the
   vendored tree are new review surface), README with the new coverage
   and a removal section, local marketplace baseline scan, `[Verify]`.

## Open questions

- How a driver reports that a product or connection is hardware-verified
  in the package (the G-Wolves product table has `verified`; others may
  not). Until known, treat every OpenMouse product as untested.
- Drivers that use `navigator.hid` (requestDevice, connect events) need a
  stub; list which ones before phase 1 ends.
- Bluetooth mice: hidraw works, but report-id handling differs; untested.
- Whether to keep a mouse on `gwolves_hts` after phase 6 if the owner's
  stage colors still are not upstream.

## Progress

**Phase 0 (relicense): done** on the v5 branch; released with 5.0.0.

**Phase 1 (host, read-only): done.**

- Vendored 0.66.0 (288 files, 5.4 MB) with `scripts/update-openmouse.py`.
  The package imports itself by name (`@openmouse/protocol/...`), so it
  lives under `vendor/node_modules/` with its `package.json`.
- `mousectrl/families/openmouse.py` is a family like the others, last in
  `FAMILIES`; `mousectrl --prefer-openmouse ...` puts it first for testing.
- On the HSK (`--prefer-openmouse read 33e4:5807`, about 1.2 s cold): the
  same capability ids as `gwolves_hts`, every value matching. Debounce has
  a setter but no option list in this driver, so it shows read-only, as in
  ours. DPI is one stage, since the XVI driver has no stage table.
- Found and fixed on the way: a profile's unlocks applied to whatever
  driver claimed the mouse. They now count only for the driver the profile
  was saved with (`profileCurrent` in `capabilities`); another driver starts
  locked and its writes are refused until the setup runs again.

**Phase 2 (writes): done on both mice.** With `--prefer-openmouse
test-write` on the HSK (2026-12-03), every writable setting passed and was
restored: motion sync, angle snapping, lift-off (Low/High), sleep (30/60 s),
polling rate (1000/2000 Hz) and DPI (400/450). A read through `gwolves_hts`
afterwards showed all seven stages and colors unchanged. The HSK's 30 s
sleep timer means it must be moved during tests; OpenMouse's XVI driver
reports a sleeping mouse as "did not answer command 0x81" where ours says
the mouse is not linked (worth an upstream note).

X2H mini on the 4K receiver (`3554:f509`, `PulsarHidClient` on the vendor
interface, 2026-12-03): all eight writable settings passed and were
restored: motion sync, angle snapping, ripple, performance mode, lift-off
(Medium/High), debounce (3/4 ms), polling rate (1000/2000 Hz), DPI
(400/450). A read through `pulsar_nordic` afterwards showed its four
stages and colors unchanged. Differences from ours: one DPI value instead of
the stage table, lift-off as labels, performance mode instead of turbo, and
firmware "Mouse v2.18; Dongle v2.21" where ours reads 2.24 (open: which
field each reads).

Hardening from the X2H: the host now calls only the 14 setters the adapter
maps (the Pulsar client also has raw flash and link-control setters), and
the sleep timer shows only when a driver lists its choices, because
`sleepTimeout` is in the driver's own unit (tens of seconds for Pulsar).

**Phase 3 (setup and access): done.**

- Setup's device list names the driver: "supported: OpenMouse (G-Wolves)"
  (the host reports `deviceBrand`); our families keep their own titles.
- The access step always asks for a grant for the mouse being set up, and
  the server decides which: a family's own ids and an OpenMouse mouse whose
  driver talks over a vendor interface get the settings interface
  (`mousectrl_config`); one whose driver talks over the boot-mouse
  interface gets that one (`mousectrl_pointer`); anything else, the pointer
  interface for measuring, as before.
- A mouse whose OpenMouse driver would need its boot-keyboard interface is
  not claimed at all (read access there exposes keystrokes); it falls
  through to ratbagd or the read-only view.
- Profiles record that grant (`"access": "config" | "pointer"`, optional,
  so v4 profiles load unchanged), and the udev rule is built from them, so
  set-up mice keep access without a fixed product list. The rule's shape is
  unchanged, so `install.sh`, `Model.js` and the root script need nothing.
- Not exercised in the panel yet: no mouse here falls to OpenMouse without
  `--prefer-openmouse`, and the panel's backend has no such switch.

**Phase 4 (panel): buttons done; lighting not started.**

- Buttons need no new kind: each button is an `enum` capability
  (`buttonBack`, ...) in a new `buttons` group (panel section BUTTONS),
  written with `setButtonMapping`. The left button and the driver's
  `fixedButtons` are read-only, so a mapping can never take away the click
  needed to undo it.
- A choice with more than six options draws as one `‹ value ›` control
  (`Model.segmented`); the keyboard's h/l steps it as before. Option strings
  that `plain()` would change are dropped, because the shell's Button
  cannot be pinned to plain text.
- A driver with no stage table shows one DPI chip through the existing
  stage view; no separate single-DPI control was needed.
- Seen live (2026-12-03) with the installed plugin switched to this branch
  and OpenMouse first: header "OPENMOUSE (G-WOLVES)", one DPI chip, the
  BUTTONS section; with a temporary OpenMouse profile in which the Back
  button passed its write test (Backward -> Forward -> Backward), Back drew
  as `‹ Backward ›` and the rest stayed locked. The owner's profile and the
  installed plugin were restored afterwards.

**ratbagd: writable (2026-12-03, owner's decision).** v4 kept ratbagd
read-only because nothing here can test it on hardware; that is still true
(no ratbagd installed, no libratbag mouse at hand), so the per-mouse write
test is the safeguard, as for OpenMouse.

- `families/ratbagd.py` claims a mouse ratbagd manages and OpenMouse does
  not. It needs no udev grant: ratbagd opens the mouse itself, so the family
  reports itself reachable when ratbagd lists the mouse
  (`Driver.reachable`, new; other families keep the config-node check).
- Mapped, for the active profile, all untested: DPI stages (values from
  each resolution's own list; switching the active stage with SetActive;
  read-only when any stage has separate X and Y), polling rate, angle
  snapping, debounce, and per-button mappings to a logical button, one of
  libratbag's special functions, or Disabled. The first button and any
  button holding a key or macro mapping are read-only. LEDs, profiles,
  macros and stage count are not mapped.
- Writes follow ratbagd's own steps: set properties, `Commit()`, then wait
  for the profile's `IsDirty` to clear, which libratbag does only when the
  driver's write succeeded (`ratbag_device_commit`); still dirty after 10 s
  is a failure. A profile already dirty (Piper with unsaved edits) is
  refused, so our Commit never sends someone else's changes. A write that
  fails part-way puts back what it set and commits that.
- Read-back is ratbagd's copy, not a fresh read from the mouse.
- Verified against libratbag master 1aec93b (doc/dbus.rst, ratbagd/*.c,
  src/libratbag.c) and a fake daemon in tests/test_ratbagd.py; busctl's
  argument syntax from its man page.
