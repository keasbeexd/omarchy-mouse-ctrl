"""Protocol family drivers. Each family is one module; register it here."""

from __future__ import annotations

from .base import Driver
from .gwolves_hts import GWolvesHts
from .pulsar_nordic import PulsarNordic

from .openmouse import OpenMouse
from .ratbagd import Ratbagd

# First match wins. Our own families stay first until OpenMouse covers
# everything they do for a mouse (docs/v5-plan.md, phase 6); ratbagd takes
# the mice OpenMouse has no driver for.
FAMILIES: tuple[type[Driver], ...] = (GWolvesHts, PulsarNordic, OpenMouse, Ratbagd)
OPENMOUSE_FIRST: tuple[type[Driver], ...] = (OpenMouse, GWolvesHts, PulsarNordic, Ratbagd)
