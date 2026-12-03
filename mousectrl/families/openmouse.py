"""OpenMouse drivers (@openmouse/protocol, vendored) as a mousectrl family.

The drivers are JavaScript written for WebHID. host/host.mjs runs them in a
Node process that has no device access: Node's permission model limits it to
reading host/ and vendor/, with no writes, no network and no child
processes. This module owns that process and the hidraw descriptors. While
a request runs, the host asks for every report it needs (open, get and set
feature reports, output reports) and this side performs them on the nodes of
the one mouse the request is for, so the device lock, node checks and write
logging stay where they are for every other family.

What a mouse can do comes from the driver itself: its status (readStatus),
its UI hints, its option getters and the set* methods it has. `_build`
turns those into Capabilities. Every capability starts untested: most
OpenMouse products are recognized but not verified on hardware, so the
setup's write test decides what unlocks.
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import time
from dataclasses import dataclass
from math import gcd
from typing import Any, Callable, ClassVar

from ..errors import InvalidValue, NoResponse, ProtocolFailure, Unsupported
from .base import UNTESTED, Capability, Driver
from ..fingerprint import BOOT_PROTOCOL_MOUSE, Fingerprint, Node
from ..hidraw import HidrawDevice

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOST_DIR = os.path.join(ROOT, "host")
VENDOR_DIR = os.path.join(ROOT, "vendor")
HOST_SCRIPT = os.path.join(HOST_DIR, "host.mjs")
NODE = "/usr/bin/node"

BOOT_PROTOCOL_KEYBOARD = 1

FAMILY = "openmouse"
TITLE = "OpenMouse"

MAX_LINE = 1 << 20
MAX_REPORT = 4097
MAX_STDERR = 4096
MATCH_TIMEOUT = 10.0
CALL_TIMEOUT = 30.0
STATUS_TTL = 1.0
_START_TIMEOUT = 10.0


def available() -> bool:
    return os.access(NODE, os.X_OK) and os.path.isfile(HOST_SCRIPT)


def _node_name(node: Node) -> str:
    return os.path.basename(node.path)


def _node_info(fp: Fingerprint, node: Node) -> dict:
    return {
        "node": _node_name(node),
        "vendorId": fp.vendor_id,
        "productId": fp.product_id,
        "name": fp.name,
        "descriptor": node.raw_descriptor.hex(),
    }


class HostError(ProtocolFailure):
    """The host answered with an error (a driver exception, a bad request)."""


class Host:
    """One long-lived Node host process, spoken to one request at a time."""

    def __init__(self, command: list[str] | None = None):
        self._command = command or [
            NODE, "--permission",
            f"--allow-fs-read={HOST_DIR}", f"--allow-fs-read={VENDOR_DIR}",
            "--disallow-code-generation-from-strings",
            HOST_SCRIPT,
        ]
        self._proc: subprocess.Popen | None = None
        self._buffer = b""
        self._stderr = b""
        self._next_id = 1

    # --- process -----------------------------------------------------------

    def _start(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self.stop()
        self._proc = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"PATH": "/usr/bin", "NODE_OPTIONS": ""},
            cwd=HOST_DIR, start_new_session=True, close_fds=True,
        )
        self._buffer = b""
        self._stderr = b""
        return self._proc

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait(timeout=2)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                pipe.close()
            except OSError:
                pass

    def stderr_tail(self) -> str:
        return self._stderr.decode("utf-8", "replace")[-500:]

    # --- requests ----------------------------------------------------------

    def request(
        self,
        op: str,
        timeout: float,
        serve: Callable[[dict], dict] | None = None,
        inputs: Callable[[], dict[int, str]] | None = None,
        **fields: Any,
    ) -> dict:
        """Send one request and wait for its answer.

        `serve` answers the host's report requests while this one runs;
        `inputs` lists open hidraw descriptors (fd -> node name) whose input
        reports are forwarded as they arrive.
        """
        proc = self._start()
        rid = self._next_id
        self._next_id += 1
        self._send(proc, {"id": rid, "op": op, **fields})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.stop()
                raise NoResponse(f"the OpenMouse host did not answer {op} within {timeout:.0f}s")
            watched = inputs() if inputs else {}
            ready, _, _ = select.select([proc.stdout, proc.stderr, *watched], [], [], remaining)
            if proc.stderr in ready:
                chunk = os.read(proc.stderr.fileno(), 4096)
                self._stderr = (self._stderr + chunk)[-MAX_STDERR:]
            for fd in ready:
                if fd in watched:
                    try:
                        data = os.read(fd, MAX_REPORT)
                    except OSError:
                        continue
                    if data:
                        self._send(proc, {"ev": "input", "node": watched[fd], "data": data.hex()})
            if proc.stdout not in ready:
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                tail = self.stderr_tail()
                self.stop()
                raise ProtocolFailure(f"the OpenMouse host exited: {tail or 'no message'}")
            self._buffer += chunk
            if len(self._buffer) > MAX_LINE and b"\n" not in self._buffer:
                self.stop()
                raise ProtocolFailure("the OpenMouse host sent an oversized line")
            while b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                if len(line) > MAX_LINE:
                    self.stop()
                    raise ProtocolFailure("the OpenMouse host sent an oversized line")
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if isinstance(msg.get("hid"), int):
                    reply = _serve_safely(serve, msg)
                    self._send(proc, {"hid": msg["hid"], **reply})
                    continue
                if msg.get("id") != rid:
                    continue
                if "error" in msg:
                    raise HostError(str(msg["error"])[:300])
                return msg

    def _send(self, proc: subprocess.Popen, obj: dict) -> None:
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        if len(data) > MAX_LINE:
            raise InvalidValue("request too large for the OpenMouse host")
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            tail = self.stderr_tail()
            self.stop()
            raise ProtocolFailure(f"the OpenMouse host is not running: {tail or exc}") from exc


def _serve_safely(serve: Callable[[dict], dict] | None, msg: dict) -> dict:
    if serve is None:
        return {"error": "no device access while matching"}
    try:
        return serve(msg)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


_host: Host | None = None


def host() -> Host:
    global _host
    if _host is None:
        _host = Host()
    return _host


def shutdown() -> None:
    if _host is not None:
        _host.stop()


# --- matching -------------------------------------------------------------

@dataclass(frozen=True)
class Match:
    node: str
    driver: str
    brand: str = ""


_matches: dict[tuple, Match | None] = {}


def match(fp: Fingerprint) -> Match | None:
    """The node and driver OpenMouse picks for this mouse; touches no device."""
    if not available():
        return None
    key = (fp.key, fp.vendor_id, fp.product_id, tuple((n.path, n.raw_descriptor) for n in fp.nodes))
    if key not in _matches:
        try:
            reply = host().request(
                "match", MATCH_TIMEOUT, nodes=[_node_info(fp, n) for n in fp.nodes])
        except (ProtocolFailure, NoResponse, InvalidValue, OSError):
            return None
        found = reply.get("match")
        _matches[key] = (
            Match(str(found["node"]), str(found["driver"])[:64], str(found.get("brand") or "")[:32])
            if isinstance(found, dict) and isinstance(found.get("node"), str) else None
        )
        if len(_matches) > 64:
            _matches.pop(next(iter(_matches)))
    return _matches[key]


# --- capabilities ---------------------------------------------------------

@dataclass
class _Entry:
    cap: Capability
    read: Callable[[dict], Any]
    write: Callable[["OpenMouse", Any, Any], None] | None = None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _ints(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    return sorted({int(v) for v in values if _number(v) and v == int(v)})


def _regular(values: list[int]) -> int | None:
    """The step of an evenly spaced list, or None."""
    if len(values) < 2:
        return None
    steps = {b - a for a, b in zip(values, values[1:])}
    return steps.pop() if len(steps) == 1 else None


_TOGGLES = (
    # status field, capability id, label, setter, hint that hides it, group
    ("motionSync", "motionSync", "Motion sync", "setMotionSync", "hideMotionSync", "sensor"),
    ("angleSnapping", "angleSnap", "Angle snapping", "setAngleSnapping", "hideAngleSnapping", "sensor"),
    ("rippleControl", "rippleControl", "Ripple control", "setRippleControl", "hideRippleControl", "sensor"),
    ("turboMode", "turboMode", "Turbo mode", "setTurboMode", None, "sensor"),
    ("performanceMode", "performanceMode", "Performance mode", "setPerformanceMode", None, "performance"),
)

_MAX_ENUM_OPTIONS = 8


def _choice(cap_id: str, label: str, values: list[int], unit: str, group: str,
            read_only: bool) -> Capability | None:
    """A short list becomes an enum, an evenly spaced long one a duration."""
    if not values:
        return None
    step = _regular(values)
    if len(values) > _MAX_ENUM_OPTIONS and step:
        return Capability(cap_id, "duration", label, UNTESTED, read_only=read_only,
                          minimum=values[0], maximum=values[-1], step=step, unit=unit, group=group)
    if len(values) > 64:
        return None
    return Capability(cap_id, "enum", label, UNTESTED, read_only=read_only,
                      options=tuple(values), unit=unit, group=group)


def _build(status: dict, methods: set[str], options: dict) -> list[_Entry]:
    ui = status.get("ui") if isinstance(status.get("ui"), dict) else {}
    out: list[_Entry] = []

    def can(name: str) -> bool:
        return name in methods

    if _number(status.get("batteryPercent")):
        def battery(s: dict) -> dict:
            state = s.get("batteryState")
            charging = None if state in (None, "Unknown") else str(state).startswith("Charging")
            return {"percent": max(0, min(100, int(s.get("batteryPercent") or 0))), "charging": charging}
        out.append(_Entry(Capability("battery", "battery", "Battery", UNTESTED), battery))

    firmware = status.get("firmware")
    if isinstance(firmware, (str, list)) and firmware:
        def firmware_text(s: dict) -> str:
            value = s.get("firmware")
            parts = value if isinstance(value, list) else [value]
            return "; ".join(str(p) for p in parts if p)[:120]
        out.append(_Entry(Capability("firmware", "info", "Firmware", UNTESTED), firmware_text))

    if isinstance(status.get("connectionType"), str):
        out.append(_Entry(Capability("connection", "info", "Connection", UNTESTED),
                          lambda s: str(s.get("connectionType", "")).lower()[:32]))

    # DPI: the stage table when the driver has one, else one stage for setDpi.
    editor = ui.get("dpiStageEditor") if isinstance(ui.get("dpiStageEditor"), dict) else {}
    dpi_values = _ints(editor.get("dpiValues")) or _ints(options.get("dpi"))
    low = int(editor.get("minDpi") or (dpi_values[0] if dpi_values else 0))
    high = int(editor.get("maxDpi") or (dpi_values[-1] if dpi_values else 0))
    step = int(editor.get("stepDpi") or _common_step(dpi_values) or 1)
    if isinstance(status.get("dpiStages"), list) and can("setDpiStageValue") and low and high:
        count = len(status["dpiStages"])
        colors = isinstance(status.get("dpiStageColors"), list) and can("setDpiStageColor")
        max_stages = int(editor.get("maxStages") or count) if can("setDpiStageCount") else count
        cap = Capability("dpiStages", "dpiStages", "DPI stages", UNTESTED, minimum=low, maximum=high,
                         step=step, max_stages=max(1, min(max_stages, 16)), has_colors=colors,
                         switchable=can("setActiveDpiStage"))
        out.append(_Entry(cap, _read_stages, _write_stages))
    elif _number(status.get("dpi")) and can("setDpi") and low and high:
        cap = Capability("dpiStages", "dpiStages", "DPI", UNTESTED, minimum=low, maximum=high,
                         step=step, max_stages=1, switchable=False)
        out.append(_Entry(
            cap,
            lambda s: {"active": 0, "stages": [{"dpi": int(s.get("dpi") or 0), "color": None}]},
            lambda drv, old, new: drv.call("setDpi", new["stages"][0]["dpi"]),
        ))

    if _number(status.get("pollingRateHz")) and can("setPollingRate"):
        rates = _ints(status.get("supportedPollingRates")) or _ints(options.get("polling"))
        if rates:
            cap = Capability("pollingRate", "enum", "Polling rate", UNTESTED,
                             read_only=bool(ui.get("pollingReadOnly")),
                             options=tuple(rates), unit="Hz", group="performance")
            out.append(_Entry(cap, lambda s: int(s.get("pollingRateHz") or 0),
                              lambda drv, old, new: drv.call("setPollingRate", new)))

    lods = status.get("supportedLiftOffDistances")
    if status.get("liftOffDistance") is not None and can("setLiftOffDistance") and isinstance(lods, list):
        choices = [v for v in lods if isinstance(v, (str, int, float)) and not isinstance(v, bool)]
        if ui.get("hideLodLow"):
            choices = [v for v in choices if v != "Low"]
        if choices and len(choices) <= 16 and len({type(v) for v in choices}) == 1:
            cap = Capability("liftOff", "enum", "Lift-off distance", UNTESTED, options=tuple(choices),
                             unit="mm" if _number(choices[0]) else "", group="performance")
            out.append(_Entry(cap, lambda s: s.get("liftOffDistance"),
                              lambda drv, old, new: drv.call("setLiftOffDistance", new)))

    hide_processing = bool(ui.get("hideProcessingCard"))
    for field_name, cap_id, label, setter, hint, group in _TOGGLES:
        if not isinstance(status.get(field_name), bool) or not can(setter):
            continue
        if (hint and ui.get(hint)) or (hide_processing and group == "sensor"):
            continue
        out.append(_Entry(
            Capability(cap_id, "toggle", label, UNTESTED, group=group),
            lambda s, f=field_name: bool(s.get(f)),
            lambda drv, old, new, m=setter: drv.call(m, new),
        ))

    # sleepTimeout's unit is the driver's own (seconds for G-Wolves, tens of
    # seconds for Pulsar), so it is shown only when the driver lists its
    # choices, which are then taken to be seconds.
    sleep_values = _ints(options.get("sleep"))
    if _number(status.get("sleepTimeout")) and sleep_values and not ui.get("hideSleepCard"):
        out.append(_numeric("sleepSeconds", "Sleep after", "sleepTimeout", "setSleepTimeout",
                            sleep_values, "s", "power", can))

    if _number(status.get("debounceMs")):
        values = _ints(options.get("debounce"))
        if not values and _number(options.get("debounceMax")):
            values = list(range(0, int(options["debounceMax"]) + 1))
        out.append(_numeric("debounce", "Debounce", "debounceMs", "setDebounceTime",
                            values, "ms", "performance", can))
    out.extend(_buttons(status, can))
    return out


_MAX_BUTTONS = 16
_MAX_OPTION_TEXT = 32
# The primary click is never remapped from here: a mapping that takes it away
# would leave no way to click the panel to undo it.
_PRIMARY = "Left"


def _buttons(status: dict, can: Callable[[str], bool]) -> list[_Entry]:
    """One choice per button, from the driver's own button and action names."""
    mappings, choices = status.get("buttonMappings"), status.get("buttonOptions")
    if not isinstance(mappings, dict) or not isinstance(choices, list):
        return []
    options = tuple(dict.fromkeys(
        c for c in choices if isinstance(c, str) and 0 < len(c) <= _MAX_OPTION_TEXT))
    if not options or len(options) > 32:
        return []
    fixed = {b for b in status.get("fixedButtons") or [] if isinstance(b, str)}
    out: list[_Entry] = []
    seen: set[str] = set()
    for name in list(mappings)[:_MAX_BUTTONS]:
        if not isinstance(name, str) or not isinstance(mappings[name], str):
            continue
        cap_id = "button" + "".join(ch for ch in name if ch.isascii() and ch.isalnum())[:24]
        if cap_id == "button" or cap_id in seen:
            continue
        seen.add(cap_id)
        read_only = name == _PRIMARY or name in fixed or not can("setButtonMapping")
        cap = Capability(cap_id, "enum", name[:_MAX_OPTION_TEXT], UNTESTED, read_only=read_only,
                         options=options, group="buttons")
        out.append(_Entry(
            cap,
            lambda s, n=name: str((s.get("buttonMappings") or {}).get(n, "")),
            None if read_only else (lambda drv, old, new, n=name: drv.call("setButtonMapping", n, new)),
        ))
    return out


def _numeric(cap_id: str, label: str, field_name: str, setter: str, values: list[int],
             unit: str, group: str, can: Callable[[str], bool]) -> _Entry:
    """A setting with a number: writable when the driver has a setter and
    says which values it takes, else shown read-only with its unit."""
    read = lambda s: int(s.get(field_name) or 0)  # noqa: E731
    cap = _choice(cap_id, label, values, unit, group, False) if can(setter) else None
    if cap is None:
        return _Entry(Capability(cap_id, "info", label, UNTESTED, group=group),
                      lambda s: f"{read(s)} {unit}")
    return _Entry(cap, read, lambda drv, old, new: drv.call(setter, new))


def _common_step(values: list[int]) -> int | None:
    if len(values) < 2:
        return None
    step = 0
    for a, b in zip(values, values[1:]):
        step = gcd(step, b - a)
    return step or None


def _read_stages(s: dict) -> dict:
    stages = s.get("dpiStages") or []
    colors = s.get("dpiStageColors") if isinstance(s.get("dpiStageColors"), list) else None
    active = s.get("activeDpiStage")
    active = int(active) if _number(active) and 0 <= active < len(stages) else 0
    return {
        "active": active,
        "stages": [
            {"dpi": int(dpi),
             "color": (str(colors[i]).lower() if colors and i < len(colors) and colors[i] else None)}
            for i, dpi in enumerate(stages)
        ],
    }


def _write_stages(drv: "OpenMouse", old: dict, new: dict) -> None:
    """Write only what changed: count, then values and colors, then the active stage."""
    before, after = old["stages"], new["stages"]
    if len(after) != len(before):
        if "setDpiStageCount" not in drv.methods:
            raise InvalidValue("this mouse's stage count cannot be changed")
        drv.call("setDpiStageCount", len(after))
    for i, stage in enumerate(after):
        prior = before[i] if i < len(before) else {"dpi": None, "color": None}
        if stage["dpi"] != prior["dpi"]:
            drv.call("setDpiStageValue", i, stage["dpi"])
        if stage["color"] is not None and stage["color"] != prior["color"]:
            drv.call("setDpiStageColor", i, stage["color"])
    if new["active"] != old["active"]:
        if "setActiveDpiStage" not in drv.methods:
            raise InvalidValue("this mouse's active stage cannot be switched from here")
        drv.call("setActiveDpiStage", new["active"])


# --- driver ---------------------------------------------------------------

class OpenMouse(Driver):
    family: ClassVar[str] = FAMILY
    title: ClassVar[str] = TITLE
    vendor_ids: ClassVar[dict[int, str]] = {}
    product_ids: ClassVar[frozenset[int]] = frozenset()

    def __init__(self, fingerprint: Fingerprint, host_: Host | None = None):
        super().__init__(fingerprint)
        found = match(fingerprint)
        if found is None:
            raise Unsupported(f"{fingerprint.name} has no OpenMouse driver")
        self.driver_name = found.driver
        self._host = host_ or host()
        self._nodes = {_node_name(n): n for n in fingerprint.nodes}
        self._open: dict[str, HidrawDevice] = {}
        self._session: int | None = None
        self._chosen = found.node
        self._status: dict | None = None
        self._status_at = 0.0
        self.methods: set[str] = set()
        self._options: dict = {}
        self._entries: dict[str, _Entry] | None = None

    @classmethod
    def matches(cls, fingerprint: Fingerprint) -> bool:
        return cls.config_node(fingerprint) is not None

    @classmethod
    def config_node(cls, fingerprint: Fingerprint) -> Node | None:
        """The node OpenMouse's driver talks to, unless it is a boot keyboard:
        read access there would expose keystrokes, so such a mouse stays
        read-only rather than get that grant."""
        found = match(fingerprint)
        if found is None:
            return None
        node = next((n for n in fingerprint.nodes if _node_name(n) == found.node), None)
        if node is None or node.boot_protocol == BOOT_PROTOCOL_KEYBOARD:
            return None
        return node

    @classmethod
    def access_target(cls, fingerprint: Fingerprint) -> str | None:
        """Which udev grant this mouse needs: "config" for a settings
        interface, "pointer" when the driver talks over the boot-mouse one."""
        node = cls.config_node(fingerprint)
        if node is None:
            return None
        return "pointer" if node.boot_protocol == BOOT_PROTOCOL_MOUSE else "config"

    @classmethod
    def display_title(cls, fingerprint: Fingerprint) -> str:
        found = match(fingerprint)
        return f"OpenMouse ({found.brand})" if found and found.brand else TITLE

    # --- host plumbing ------------------------------------------------------

    def _serve(self, msg: dict) -> dict:
        name = msg.get("node")
        node = self._nodes.get(name) if isinstance(name, str) else None
        if node is None:
            return {"error": "not a node of this mouse"}
        op = msg.get("op")
        if op == "open":
            if name not in self._open:
                device = HidrawDevice(node.path)
                device.open()
                self._open[name] = device
            return {"ok": True}
        device = self._open.get(name)
        if device is None:
            return {"error": "node not open"}
        if op == "get":
            rid, length = msg.get("rid"), msg.get("len")
            if not (isinstance(rid, int) and 0 <= rid <= 255 and isinstance(length, int)
                    and 2 <= length <= MAX_REPORT):
                return {"error": "bad feature report request"}
            return {"ok": True, "data": device.get_feature(rid, length).hex()}
        data = msg.get("data")
        if not isinstance(data, str) or len(data) > 2 * MAX_REPORT:
            return {"error": "bad report"}
        payload = bytes.fromhex(data)
        if not payload:
            return {"error": "empty report"}
        if op == "set":
            device.set_feature(payload)
            return {"ok": True}
        if op == "write":
            device.write_output(payload)
            return {"ok": True}
        return {"error": "unknown op"}

    def _inputs(self) -> dict[int, str]:
        return {d.fd: name for name, d in self._open.items()}

    def _request(self, op: str, timeout: float = CALL_TIMEOUT, **fields: Any) -> dict:
        return self._host.request(op, timeout, serve=self._serve, inputs=self._inputs, **fields)

    def _ensure_session(self) -> int:
        if self._session is None:
            nodes = [_node_info(self.fingerprint, n) for n in self.fingerprint.nodes]
            reply = self._request("open", nodes=nodes, node=self._chosen)
            self._session = int(reply["session"])
        return self._session

    def call(self, method: str, *args: Any) -> Any:
        if method not in self.methods:
            raise InvalidValue(f"{self.driver_name} has no {method}")
        reply = self._request("call", session=self._ensure_session(), method=method, args=list(args))
        self._status = None
        return reply.get("result")

    def describe(self, fresh: bool = False) -> dict:
        now = time.monotonic()
        if fresh or self._status is None or now - self._status_at > STATUS_TTL:
            reply = self._request("describe", session=self._ensure_session())
            status = reply.get("status")
            if not isinstance(status, dict):
                raise ProtocolFailure(f"{self.driver_name} returned no status")
            self._status, self._status_at = status, time.monotonic()
            self.methods = {m for m in reply.get("methods", []) if isinstance(m, str)}
            self._options = reply.get("options") if isinstance(reply.get("options"), dict) else {}
        return self._status

    # --- Driver -------------------------------------------------------------

    def _table(self) -> dict[str, _Entry]:
        if self._entries is None:
            status = self.describe()
            self._entries = {e.cap.id: e for e in _build(status, self.methods, self._options)}
        return self._entries

    def capabilities(self) -> list[Capability]:
        return [e.cap for e in self._table().values()]

    def read(self, capability_id: str) -> Any:
        entry = self._table().get(capability_id)
        if entry is None:
            raise InvalidValue(f"no capability {capability_id!r}")
        return entry.read(self.describe())

    def write(self, capability_id: str, value: Any) -> Any:
        entry = self._table().get(capability_id)
        if entry is None or entry.write is None:
            raise InvalidValue(f"{capability_id} cannot be written")
        old = entry.read(self.describe(fresh=True))
        entry.write(self, old, value)
        return entry.read(self.describe(fresh=True))

    def close(self) -> None:
        if self._session is not None:
            try:
                self._request("close", timeout=5.0, session=self._session)
            except (ProtocolFailure, NoResponse, InvalidValue, OSError):
                pass
            self._session = None
        for device in self._open.values():
            device.close()
        self._open.clear()

    @property
    def raw_status(self) -> dict:
        """The driver's whole status, for Copy report and diagnostics."""
        return self.describe()
