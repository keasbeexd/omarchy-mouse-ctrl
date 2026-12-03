"""The udev rule file that grants hidraw access, generated in one place.

Feature-report ioctls need the hidraw node opened read-write, and
/dev/hidraw* is root-only by default. `uaccess` grants read-write to whoever
is logged in at the seat, the same mechanism sound cards and webcams use.

A grant names a product and an interface, never a whole vendor:

- every vendor:product pair a family driver claims gets its settings
  interface only: the USB interface that is neither a boot keyboard nor a
  boot mouse (bInterfaceProtocol 0). A receiver's keyboard interface (the
  HSK's interface 1) and its pointer interface stay root-only;
- every vendor:product pair from a generic profile or an explicit request
  (a mouse no family speaks to) gets its pointer interface only
  (bInterfaceProtocol 2), which is all `measure` reads.

udev matches each ATTRS{} rule against one parent device, and the ids live on
the USB device while the protocol lives on the interface below it, so the
file is two steps: id lines jump to a label, and the label's single line
checks the interface. The shape is fixed; only the id lines vary. `SHAPE`
below is that shape, and install.sh, Model.js and the root script in
Backend.qml check it the same way: collapse the id lines, compare the rest.

Every id is formatted from an int, so no profile or device text can reach
the rule file.
"""

from __future__ import annotations

import re

from .families.base import Driver
from .profiles import Profile

RULE_FILE = "/etc/udev/rules.d/60-mousectrl.rules"

_MAX_RULE_FILE_BYTES = 65536

CONFIG = "config"
POINTER = "pointer"

_HEADER = """\
# Mouse CTRL -- hidraw access for supported mice.
#
# Configuring a mouse means sending HID feature reports, which needs the
# hidraw node opened read-write. uaccess grants that to whoever is logged in
# at this seat. Each grant names one vendor:product pair and one interface of
# it; no other interface and no other product is touched. Regenerate with
# `mousectrl udev-rule`.

ACTION=="remove", GOTO="mousectrl_end"
KERNEL!="hidraw*", GOTO="mousectrl_end"
"""

_TAIL = """
GOTO="mousectrl_end"

# A supported mouse: its settings interface only, the one that is neither a
# boot keyboard (1) nor a boot mouse (2).
LABEL="mousectrl_config"
SUBSYSTEMS=="usb", ATTRS{bInterfaceProtocol}=="00", MODE="0660", TAG+="uaccess"
GOTO="mousectrl_end"

# A mouse whose driver speaks over its pointer interface, or one set up
# without a driver: that interface only, which is also what measuring the
# polling rate reads.
LABEL="mousectrl_pointer"
SUBSYSTEMS=="usb", ATTRS{bInterfaceProtocol}=="02", MODE="0660", TAG+="uaccess"

LABEL="mousectrl_end"
"""

PAIR_RE = re.compile(
    r'^SUBSYSTEMS=="usb", ATTRS\{idVendor\}=="[0-9a-f]{4}", '
    r'ATTRS\{idProduct\}=="[0-9a-f]{4}", GOTO="mousectrl_(config|pointer)"$'
)

# The rule lines of a valid file with every run of id lines collapsed to PAIR.
SHAPE = (
    'ACTION=="remove", GOTO="mousectrl_end"',
    'KERNEL!="hidraw*", GOTO="mousectrl_end"',
    "PAIR",
    'GOTO="mousectrl_end"',
    'LABEL="mousectrl_config"',
    'SUBSYSTEMS=="usb", ATTRS{bInterfaceProtocol}=="00", MODE="0660", TAG+="uaccess"',
    'GOTO="mousectrl_end"',
    'LABEL="mousectrl_pointer"',
    'SUBSYSTEMS=="usb", ATTRS{bInterfaceProtocol}=="02", MODE="0660", TAG+="uaccess"',
    'LABEL="mousectrl_end"',
)


def _pair_line(vid: int, pid: int, target: str) -> str:
    return (
        f'SUBSYSTEMS=="usb", ATTRS{{idVendor}}=="{vid:04x}", '
        f'ATTRS{{idProduct}}=="{pid:04x}", GOTO="mousectrl_{target}"'
    )


def render(
    families: tuple[type[Driver], ...],
    profiles: list[Profile],
    extra_pairs: tuple[tuple, ...] = (),
) -> str:
    """`extra_pairs` holds (vid, pid) for a pointer grant, or (vid, pid,
    target) with target CONFIG or POINTER for a mouse being set up."""
    config: dict[tuple[int, int], str] = {}
    for family in families:
        for vid, pid in family.supported_ids():
            config.setdefault((vid, pid), f"{family.vendor_ids[vid]} ({family.title})")

    pointer: dict[tuple[int, int], str] = {}
    for profile in profiles:
        vid = int(profile.vendor_id, 16)
        for pid in profile.product_ids:
            if profile.access == CONFIG:
                config.setdefault((vid, int(pid, 16)), f"profile {profile.id}")
            else:
                pointer.setdefault((vid, int(pid, 16)), f"profile {profile.id}")
    for vid, pid, *rest in extra_pairs:
        if rest and rest[0] == CONFIG:
            config.setdefault((vid, pid), "being set up")
        else:
            pointer.setdefault((vid, pid), "requested")

    sections = [_HEADER]
    last = None
    for (vid, pid), label in sorted(config.items()):
        if label != last:
            sections.append(f"\n# {label}\n")
            last = label
        sections.append(_pair_line(vid, pid, CONFIG) + "\n")
    for (vid, pid), why in sorted(pointer.items()):
        if (vid, pid) not in config:
            sections.append(f"\n# {vid:04x}:{pid:04x} ({why}), pointer interface\n")
            sections.append(_pair_line(vid, pid, POINTER) + "\n")
    sections.append(_TAIL)
    return "".join(sections)


def _rule_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def shape_ok(text: str) -> bool:
    """True when `text` has exactly the fixed shape with at least one id line."""
    shape: list[str] = []
    for line in _rule_lines(text):
        if line == "PAIR":
            return False
        if PAIR_RE.match(line):
            if shape and shape[-1] == "PAIR":
                continue
            line = "PAIR"
        shape.append(line)
    return tuple(shape) == SHAPE


def installed_status(text: str, rule_file: str = RULE_FILE) -> dict:
    """Whether the installed file is in the current shape and grants every
    pair `text` would, to the same interface.

    A file from before 4.0.4 (whole-vendor lines) is not current, so the
    panel offers to replace it. Extra id lines in a current-shape file are
    left alone: a mouse whose profile was deleted is not worth a password
    prompt. Rule files are 0644, so this needs no privilege.
    """
    try:
        with open(rule_file, "r", encoding="utf-8", errors="replace") as fh:
            installed = fh.read(_MAX_RULE_FILE_BYTES)
    except FileNotFoundError:
        return {"present": False, "upToDate": False}
    wanted = {line for line in _rule_lines(text) if PAIR_RE.match(line)}
    have = {line for line in _rule_lines(installed) if PAIR_RE.match(line)}
    return {"present": True, "upToDate": shape_ok(installed) and wanted <= have}
