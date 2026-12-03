"""Mice that libratbag's daemon (ratbagd) manages, as a mousectrl family.

ratbagd runs as root and talks to the mouse itself, so Mouse CTRL needs no
device access for these: it reads and writes over D-Bus (mousectrl/ratbag.py).
Settings are those of the active profile: polling rate, DPI stages, angle
snapping, debounce, and button mappings to another button or one of
libratbag's special functions. Every capability starts untested; the setup's
write test decides what unlocks, as for OpenMouse.

Writing follows ratbagd's own three steps (doc/dbus.rst): set properties,
call Device.Commit(), and let the daemon write in the background. Commit
always answers success; libratbag clears the profile's IsDirty only when the
driver's write succeeded (src/libratbag.c, ratbag_device_commit), so a write
counts as done when IsDirty clears, and one still dirty after the deadline
has failed. What reads back afterwards is ratbagd's copy of the setting, not
a fresh read from the mouse: libratbag reads a device when it is connected.

A profile with changes nobody has committed (Piper open with unsaved edits)
is refused rather than written: Commit would send those edits too.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from math import gcd
from typing import Any, Callable, ClassVar

from .. import ratbag
from ..errors import InvalidValue, NoResponse, ProtocolFailure, Unsupported
from ..fingerprint import Fingerprint, Node
from .base import UNTESTED, Capability, Driver

FAMILY = "ratbagd"
TITLE = "libratbag (ratbagd)"

MATCH_TTL = 5.0
SNAPSHOT_TTL = 1.0
COMMIT_TIMEOUT = 10.0
COMMIT_POLL = 0.1

# Button action types and special functions (doc/dbus.rst, tools/ratbagd.py).
ACTION_NONE = 0
ACTION_BUTTON = 1
ACTION_SPECIAL = 2
SPECIAL = 1 << 30
# Labels for logical buttons 1-5, the table Piper uses; higher ones are numbered.
BUTTON_NAMES = {1: "Left click", 2: "Right click", 3: "Middle click", 4: "Back", 5: "Forward"}
# Physical buttons by index, as Piper labels them.
BUTTON_LABELS = ("Left", "Right", "Middle", "Back", "Forward")
SPECIAL_NAMES = {
    SPECIAL + 1: "Double click",
    SPECIAL + 2: "Wheel left",
    SPECIAL + 3: "Wheel right",
    SPECIAL + 4: "Wheel up",
    SPECIAL + 5: "Wheel down",
    SPECIAL + 7: "DPI cycle up",
    SPECIAL + 8: "DPI cycle down",
    SPECIAL + 9: "DPI up",
    SPECIAL + 10: "DPI down",
    SPECIAL + 11: "DPI shift",
    SPECIAL + 13: "Profile cycle",
}
DISABLED = "Disabled"
MAX_LOGICAL_BUTTONS = 10

client = ratbag.Ratbag()
_paths: dict[frozenset, tuple[float, str | None]] = {}


def _hidraw_names(fp: Fingerprint) -> frozenset:
    return frozenset(os.path.basename(n.path) for n in fp.nodes)


def device_path(fp: Fingerprint) -> str | None:
    """ratbagd's object for this mouse, or None; answers from a short cache
    because the device list asks for every mouse on every refresh."""
    names = _hidraw_names(fp)
    now = time.monotonic()
    cached = _paths.get(names)
    if cached and now - cached[0] < MATCH_TTL:
        return cached[1]
    try:
        path = client.device_path(set(names)) if client.available() else None
    except ratbag.RatbagError:
        path = None
    _paths[names] = (now, path)
    if len(_paths) > 64:
        _paths.pop(next(iter(_paths)))
    return path


def forget() -> None:
    _paths.clear()


# --- capabilities ---------------------------------------------------------

@dataclass
class _Entry:
    cap: Capability
    read: Callable[[dict], Any]
    write: Callable[["Ratbagd", dict, Any], None] | None = None


def _step(values: list[int]) -> int:
    step = 0
    for a, b in zip(values, values[1:]):
        step = gcd(step, b - a)
    return step or 1


def _stages(snap: dict) -> list[dict]:
    return [r for r in snap["resolutions"] if not r["disabled"]]


def _read_stages(snap: dict) -> dict:
    stages = _stages(snap)
    active = next((i for i, r in enumerate(stages) if r["active"]), 0)
    return {"active": active, "stages": [{"dpi": r["x"], "color": None} for r in stages]}


def _write_stages(drv: "Ratbagd", snap: dict, new: dict) -> None:
    stages = _stages(snap)
    if len(new["stages"]) != len(stages):
        raise InvalidValue(f"this mouse has {len(stages)} DPI stages; the count cannot change here")
    for res, stage in zip(stages, new["stages"]):
        if stage["dpi"] not in res["values"]:
            raise InvalidValue(f"{stage['dpi']} DPI is not one of this mouse's values")
        if stage["dpi"] != res["x"]:
            if res["pair"]:
                drv.set(res["path"], "Resolution", "Resolution", "v", "(uu)", stage["dpi"], stage["dpi"])
            else:
                drv.set(res["path"], "Resolution", "Resolution", "v", "u", stage["dpi"])
    if new["active"] != _read_stages(snap)["active"]:
        drv.call(stages[new["active"]]["path"], "Resolution", "SetActive")


def _button_choices(snap: dict, types: list[int]) -> dict[str, tuple[int, int]]:
    """Action name -> (type, value) for one button."""
    out: dict[str, tuple[int, int]] = {}
    if ACTION_BUTTON in types:
        count = min(max(len(snap["buttons"]), 5), MAX_LOGICAL_BUTTONS)
        for n in range(1, count + 1):
            out[BUTTON_NAMES.get(n, f"Button {n}")] = (ACTION_BUTTON, n)
    if ACTION_SPECIAL in types:
        for value, name in SPECIAL_NAMES.items():
            out[name] = (ACTION_SPECIAL, value)
    if ACTION_NONE in types:
        out[DISABLED] = (ACTION_NONE, 0)
    return out


def _mapping_name(button: dict, choices: dict[str, tuple[int, int]]) -> str | None:
    current = (button["type"], button["value"] if button["type"] != ACTION_NONE else 0)
    return next((name for name, pair in choices.items() if pair == current), None)


def _buttons(snap: dict) -> list[_Entry]:
    out = []
    for position, button in enumerate(snap["buttons"]):
        index = button["index"] if button["index"] is not None else position
        label = BUTTON_LABELS[index] if index < len(BUTTON_LABELS) else f"Button {index + 1}"
        choices = _button_choices(snap, button["types"])
        current = _mapping_name(button, choices)
        if not choices:
            continue
        # Index 0 is the primary click: never remapped from here, so a
        # mapping cannot take away the click needed to undo it. A key or
        # macro mapping has no choice here and is left to Piper.
        read_only = index == 0 or current is None

        def read(s: dict, i: int = position) -> str:
            found = s["buttons"][i] if i < len(s["buttons"]) else None
            if found is None:
                raise ProtocolFailure("the button list changed")
            return _mapping_name(found, _button_choices(s, found["types"])) or "Custom"

        def write(drv: "Ratbagd", s: dict, new: str, i: int = position) -> None:
            found = s["buttons"][i]
            kind, value = _button_choices(s, found["types"])[new]
            drv.set(found["path"], "Button", "Mapping", "(uv)", kind, "u", value)

        out.append(_Entry(
            Capability(f"button{index + 1}", "enum", label, UNTESTED, read_only=read_only,
                       options=tuple(choices), group="buttons"),
            read, None if read_only else write))
    return out


def _build(snap: dict) -> list[_Entry]:
    out: list[_Entry] = []
    if snap["firmware"]:
        out.append(_Entry(Capability("firmware", "info", "Firmware", UNTESTED),
                          lambda s: s["firmware"]))

    stages = _stages(snap)
    values = sorted(set.intersection(*(set(r["values"]) for r in stages))) if stages else []
    if stages and values:
        # Separate X and Y stay with Piper: one DPI per stage here would
        # flatten them.
        split = any(r["x"] != r["y"] for r in stages)
        cap = Capability("dpiStages", "dpiStages", "DPI stages", UNTESTED, read_only=split,
                         minimum=values[0], maximum=values[-1], step=_step(values),
                         max_stages=max(1, min(len(stages), 16)))
        out.append(_Entry(cap, _read_stages, None if split else _write_stages))

    if snap["reportRate"] is not None and snap["reportRates"]:
        cap = Capability("pollingRate", "enum", "Polling rate", UNTESTED,
                         options=tuple(snap["reportRates"]), unit="Hz", group="performance")
        out.append(_Entry(cap, lambda s: s["reportRate"],
                          lambda drv, s, new: drv.set(s["profile"], "Profile", "ReportRate", "u", new)))

    if snap["angleSnapping"] is not None:
        out.append(_Entry(
            Capability("angleSnap", "toggle", "Angle snapping", UNTESTED, group="sensor"),
            lambda s: s["angleSnapping"] == 1,
            lambda drv, s, new: drv.set(s["profile"], "Profile", "AngleSnapping", "i", int(new))))

    if snap["debounce"] is not None and snap["debounces"]:
        cap = Capability("debounce", "enum", "Debounce", UNTESTED,
                         options=tuple(snap["debounces"]), unit="ms", group="performance")
        out.append(_Entry(cap, lambda s: s["debounce"],
                          lambda drv, s, new: drv.set(s["profile"], "Profile", "Debounce", "i", new)))

    out.extend(_buttons(snap))
    return out


# --- driver ---------------------------------------------------------------

class Ratbagd(Driver):
    family: ClassVar[str] = FAMILY
    title: ClassVar[str] = TITLE
    vendor_ids: ClassVar[dict[int, str]] = {}
    product_ids: ClassVar[frozenset[int]] = frozenset()

    def __init__(self, fingerprint: Fingerprint, bus: ratbag.Ratbag | None = None):
        super().__init__(fingerprint)
        self._bus = bus or client
        path = device_path(fingerprint)
        if path is None:
            raise Unsupported(f"ratbagd does not manage {fingerprint.name}")
        self._path = path
        self._snap: dict | None = None
        self._snap_at = 0.0
        self._entries: dict[str, _Entry] | None = None

    @classmethod
    def matches(cls, fingerprint: Fingerprint) -> bool:
        return device_path(fingerprint) is not None

    @classmethod
    def config_node(cls, fingerprint: Fingerprint) -> Node | None:
        """None: ratbagd opens the mouse itself, so no node is granted."""
        return None

    @classmethod
    def reachable(cls, fingerprint: Fingerprint) -> bool:
        return device_path(fingerprint) is not None

    # --- D-Bus --------------------------------------------------------------

    def _guard(self, action: Callable[[], Any]) -> Any:
        try:
            return action()
        except ratbag.RatbagError as exc:
            self._snap = None
            raise ProtocolFailure(f"ratbagd: {exc}") from exc

    def snapshot(self, fresh: bool = False) -> dict:
        now = time.monotonic()
        if fresh or self._snap is None or now - self._snap_at > SNAPSHOT_TTL:
            self._snap = self._guard(lambda: self._bus.snapshot(self._path))
            self._snap_at = time.monotonic()
        return self._snap

    def set(self, path: str, iface: str, name: str, signature: str, *args: int | str) -> None:
        self._guard(lambda: self._bus.set_property(path, iface, name, signature, *args))

    def call(self, path: str, iface: str, method: str) -> None:
        self._guard(lambda: self._bus.call(path, iface, method))

    def _commit(self, profile: str) -> None:
        self.call(self._path, "Device", "Commit")
        deadline = time.monotonic() + COMMIT_TIMEOUT
        while self._guard(lambda: self._bus.dirty(profile)):
            if time.monotonic() >= deadline:
                raise NoResponse(
                    "ratbagd did not finish writing to the mouse; until ratbagd is "
                    "restarted its settings may not match the mouse")
            time.sleep(COMMIT_POLL)

    # --- Driver -------------------------------------------------------------

    def _table(self) -> dict[str, _Entry]:
        if self._entries is None:
            self._entries = {e.cap.id: e for e in _build(self.snapshot())}
        return self._entries

    def capabilities(self) -> list[Capability]:
        return [e.cap for e in self._table().values()]

    def read(self, capability_id: str) -> Any:
        entry = self._table().get(capability_id)
        if entry is None:
            raise InvalidValue(f"no capability {capability_id!r}")
        return entry.read(self.snapshot())

    def write(self, capability_id: str, value: Any) -> Any:
        entry = self._table().get(capability_id)
        if entry is None or entry.write is None:
            raise InvalidValue(f"{capability_id} cannot be written")
        snap = self.snapshot(fresh=True)
        if snap["dirty"]:
            raise ProtocolFailure(
                "ratbagd holds changes for this mouse that were never saved (is Piper open?); "
                "apply or discard them there first")
        old = entry.read(snap)
        try:
            try:
                entry.write(self, snap, value)
            except (ProtocolFailure, InvalidValue):
                self._undo(entry, old)
                raise
            self._commit(snap["profile"])
        finally:
            self._snap = None
        return entry.read(self.snapshot(fresh=True))

    def _undo(self, entry: _Entry, old: Any) -> None:
        """Put back what a half-done write changed, so nothing uncommitted
        is left for the next Commit (ours or Piper's) to send."""
        try:
            snap = self.snapshot(fresh=True)
            if snap["dirty"]:
                entry.write(self, snap, old)
                self._commit(snap["profile"])
        except (ProtocolFailure, InvalidValue, NoResponse):
            pass

    @property
    def raw_status(self) -> dict:
        return self.snapshot()
