import os
import sys
import unittest

import fakes  # noqa: F401  (puts the repo on sys.path)

from mousectrl.errors import InvalidValue, NoResponse, ProtocolFailure
from mousectrl.families import openmouse
from mousectrl.families.base import validate_value

HERE = os.path.dirname(os.path.abspath(__file__))

# GWolvesXviHidClient on the owner's HSK Pro 4K, 2026-12-03 (readStatus).
HSK_STATUS = {
    "brand": "G-Wolves", "name": "G-Wolves HSK Pro", "batteryPercent": 88,
    "batteryState": "Discharging", "dpi": 400, "pollingRateHz": 1000,
    "supportedPollingRates": [125, 250, 500, 1000, 2000, 4000], "activeProfile": None,
    "connectionType": "Wireless", "connectionDetail": "2.4 GHz receiver · XVI protocol",
    "motionSync": False, "debounceMs": 3, "sleepTimeout": 30, "angleSnapping": False,
    "rippleControl": None, "performanceMode": None, "liftOffDistance": "Low",
    "supportedLiftOffDistances": ["Low", "High"], "firmware": ["Mouse 1.0.7.0"],
    "ui": {"family": "gwolves-xvi", "hideUnsupportedPollingRates": True, "hideRippleControl": True},
}
HSK_METHODS = {"setDpi", "setPollingRate", "setLiftOffDistance", "setSleepTimeout",
               "setDebounceTime", "setMotionSync", "setAngleSnapping", "setButtonMapping"}
HSK_OPTIONS = {"dpi": list(range(50, 26001, 50)), "sleep": [30, 60, 120, 180, 300, 600]}

STAGE_STATUS = {
    "batteryPercent": 50, "batteryState": "Charging", "dpi": 800, "pollingRateHz": 1000,
    "dpiStages": [400, 800, 1600], "dpiStageColors": ["#FF0000", "#00ff00", "#0000ff"],
    "activeDpiStage": 1, "rippleControl": True,
    "ui": {"dpiStageEditor": {"maxStages": 6, "minDpi": 100, "maxDpi": 26000, "stepDpi": 50}},
}
STAGE_METHODS = {"setDpiStageValue", "setDpiStageColor", "setActiveDpiStage", "setDpiStageCount",
                 "setRippleControl"}


def build(status, methods, options=None):
    return {e.cap.id: e for e in openmouse._build(status, set(methods), options or {})}


class BuildTest(unittest.TestCase):
    def test_hsk_status_maps_to_the_same_ids_as_our_family(self):
        table = build(HSK_STATUS, HSK_METHODS, HSK_OPTIONS)
        self.assertEqual(list(table), ["battery", "firmware", "connection", "dpiStages", "pollingRate",
                                       "liftOff", "motionSync", "angleSnap", "sleepSeconds", "debounce"])
        self.assertTrue(all(e.cap.verification == "untested" for e in table.values()))
        values = {k: e.read(HSK_STATUS) for k, e in table.items()}
        self.assertEqual(values["battery"], {"percent": 88, "charging": False})
        self.assertEqual(values["firmware"], "Mouse 1.0.7.0")
        self.assertEqual(values["dpiStages"], {"active": 0, "stages": [{"dpi": 400, "color": None}]})
        self.assertEqual(table["dpiStages"].cap.max_stages, 1)
        self.assertEqual(table["pollingRate"].cap.options, (125, 250, 500, 1000, 2000, 4000))
        self.assertEqual(table["liftOff"].cap.options, ("Low", "High"))
        self.assertEqual(table["sleepSeconds"].cap.kind, "enum")

    def test_hidden_or_null_settings_are_left_out(self):
        table = build(HSK_STATUS, HSK_METHODS | {"setRippleControl", "setPerformanceMode"}, HSK_OPTIONS)
        self.assertNotIn("rippleControl", table)   # ui.hideRippleControl and null
        self.assertNotIn("performanceMode", table)  # null in status

    def test_a_number_without_options_is_read_only(self):
        table = build(HSK_STATUS, HSK_METHODS, HSK_OPTIONS)
        self.assertEqual(table["debounce"].cap.kind, "info")
        self.assertEqual(table["debounce"].read(HSK_STATUS), "3 ms")
        self.assertFalse(table["debounce"].cap.writable_by_driver)

    def test_a_missing_setter_leaves_the_setting_out_or_read_only(self):
        table = build(HSK_STATUS, set(), HSK_OPTIONS)
        self.assertNotIn("pollingRate", table)
        self.assertNotIn("dpiStages", table)
        self.assertEqual(table["sleepSeconds"].cap.kind, "info")

    def test_sleep_without_a_list_of_choices_is_left_out(self):
        # Pulsar's driver keeps sleepTimeout in tens of seconds and lists no choices.
        table = build(dict(HSK_STATUS, sleepTimeout=3), HSK_METHODS, {"dpi": HSK_OPTIONS["dpi"]})
        self.assertNotIn("sleepSeconds", table)

    def test_long_even_option_lists_become_a_duration(self):
        options = dict(HSK_OPTIONS, sleep=list(range(30, 601, 30)))
        cap = build(HSK_STATUS, HSK_METHODS, options)["sleepSeconds"].cap
        self.assertEqual((cap.kind, cap.minimum, cap.maximum, cap.step), ("duration", 30, 600, 30))

    def test_buttons_are_choices_and_the_primary_click_stays_put(self):
        status = dict(HSK_STATUS, buttonMappings={
            "Left": "Left Click", "Right": "Right Click", "Middle": "Middle Click",
            "Back": "Backward", "Forward": "Forward", "DPI": "DPI Loop"},
            buttonOptions=["Left Click", "Right Click", "Middle Click", "Backward", "Forward",
                           "DPI Loop", "DPI+", "DPI-", "Disable"], fixedButtons=["DPI"])
        table = build(status, HSK_METHODS, HSK_OPTIONS)
        buttons = [k for k, e in table.items() if e.cap.group == "buttons"]
        self.assertEqual(buttons, ["buttonLeft", "buttonRight", "buttonMiddle", "buttonBack",
                                   "buttonForward", "buttonDPI"])
        self.assertFalse(table["buttonLeft"].cap.writable_by_driver)
        self.assertFalse(table["buttonDPI"].cap.writable_by_driver)  # fixedButtons
        self.assertTrue(table["buttonBack"].cap.writable_by_driver)
        self.assertEqual(table["buttonBack"].read(status), "Backward")
        drv = FakeDrv({"setButtonMapping"})
        table["buttonBack"].write(drv, "Backward", "Disable")
        self.assertEqual(drv.calls, [("setButtonMapping", "Back", "Disable")])

    def test_buttons_need_a_mapping_and_options(self):
        table = build(dict(HSK_STATUS, buttonMappings={"Left": "Left Click"}), HSK_METHODS, HSK_OPTIONS)
        self.assertFalse(any(e.cap.group == "buttons" for e in table.values()))

    def test_stage_table_with_colors(self):
        table = build(STAGE_STATUS, STAGE_METHODS)
        cap = table["dpiStages"].cap
        self.assertEqual((cap.max_stages, cap.has_colors, cap.switchable), (6, True, True))
        self.assertEqual(table["dpiStages"].read(STAGE_STATUS), {
            "active": 1,
            "stages": [{"dpi": 400, "color": "#ff0000"}, {"dpi": 800, "color": "#00ff00"},
                       {"dpi": 1600, "color": "#0000ff"}],
        })
        self.assertEqual(table["battery"].read(STAGE_STATUS)["charging"], True)
        self.assertIn("rippleControl", table)

    def test_stage_count_is_fixed_without_a_count_setter(self):
        cap = build(STAGE_STATUS, STAGE_METHODS - {"setDpiStageCount"})["dpiStages"].cap
        self.assertEqual(cap.max_stages, 3)


class ConfigNodeTest(unittest.TestCase):
    def fingerprint(self, boot_protocol):
        from mousectrl.fingerprint import Fingerprint, Node, parse_descriptor
        desc = bytes.fromhex("06ffff0900a10109001500250175089540b102c0")
        node = Node("/dev/hidraw9", 1, boot_protocol, parse_descriptor(desc), desc)
        return Fingerprint(3, 0x33E4, 0x5807, "Mouse", "usb-1", "", (node,))

    def setUp(self):
        self._match = openmouse.match
        openmouse.match = lambda fp: openmouse.Match("hidraw9", "FakeClient", "Fake")

    def tearDown(self):
        openmouse.match = self._match

    def test_targets_follow_the_interface(self):
        self.assertEqual(openmouse.OpenMouse.access_target(self.fingerprint(0)), "config")
        self.assertEqual(openmouse.OpenMouse.access_target(self.fingerprint(2)), "pointer")
        self.assertEqual(openmouse.OpenMouse.display_title(self.fingerprint(0)), "OpenMouse (Fake)")

    def test_a_keyboard_interface_is_never_claimed(self):
        fp = self.fingerprint(1)
        self.assertIsNone(openmouse.OpenMouse.config_node(fp))
        self.assertFalse(openmouse.OpenMouse.matches(fp))


class FakeDrv:
    def __init__(self, methods):
        self.methods = set(methods)
        self.calls = []

    def call(self, method, *args):
        self.calls.append((method, *args))


class WriteStagesTest(unittest.TestCase):
    def setUp(self):
        self.old = openmouse._read_stages(STAGE_STATUS)
        self.cap = build(STAGE_STATUS, STAGE_METHODS)["dpiStages"].cap

    def test_only_changes_are_written_in_order(self):
        new = {"active": 2, "stages": [dict(s) for s in self.old["stages"]]}
        new["stages"][0]["dpi"] = 450
        new["stages"][2]["color"] = "#ffffff"
        new = validate_value(self.cap, new)
        drv = FakeDrv(STAGE_METHODS)
        openmouse._write_stages(drv, self.old, new)
        self.assertEqual(drv.calls, [("setDpiStageValue", 0, 450), ("setDpiStageColor", 2, "#ffffff"),
                                     ("setActiveDpiStage", 2)])

    def test_count_change_needs_the_count_setter(self):
        new = {"active": 0, "stages": self.old["stages"][:2]}
        with self.assertRaisesRegex(InvalidValue, "stage count"):
            openmouse._write_stages(FakeDrv(STAGE_METHODS - {"setDpiStageCount"}), self.old, new)
        drv = FakeDrv(STAGE_METHODS)
        openmouse._write_stages(drv, self.old, new)
        self.assertEqual(drv.calls, [("setDpiStageCount", 2), ("setActiveDpiStage", 0)])


class HostTest(unittest.TestCase):
    def setUp(self):
        self.host = openmouse.Host([sys.executable, "-I", os.path.join(HERE, "fake_host.py")])
        self.served = []

    def tearDown(self):
        self.host.stop()

    def serve(self, msg):
        self.served.append(msg)
        return {"ok": True, "data": "2a" + "00" * 64}

    def test_report_requests_are_served_while_a_request_runs(self):
        reply = self.host.request("describe", 5, serve=self.serve, session=1)
        self.assertEqual(reply["status"]["batteryPercent"], 0x2A)
        self.assertEqual(self.served[0]["op"], "get")
        self.assertEqual(self.served[0]["node"], "hidraw2")

    def test_report_requests_fail_while_matching(self):
        with self.assertRaisesRegex(ProtocolFailure, "no device access"):
            self.host.request("describe", 5, session=1)

    def test_host_errors_raise(self):
        with self.assertRaisesRegex(ProtocolFailure, "driver exploded"):
            self.host.request("boom", 5)
        # The process survives a driver error.
        self.assertEqual(self.host.request("call", 5, args=[1])["result"], [1])

    def test_deadline_stops_the_host(self):
        with self.assertRaises(NoResponse):
            self.host.request("slow", 0.3)
        self.assertIsNone(self.host._proc)

    def test_oversized_output_stops_the_host(self):
        with self.assertRaisesRegex(ProtocolFailure, "oversized"):
            self.host.request("big", 5)
        self.assertIsNone(self.host._proc)

    def test_exit_reports_stderr(self):
        with self.assertRaisesRegex(ProtocolFailure, "fatal: gone"):
            self.host.request("exit", 5)


class RealHostTest(unittest.TestCase):
    """The real host and vendored drivers under Node's permission model."""

    @unittest.skipUnless(openmouse.available(), "needs /usr/bin/node")
    def test_matches_the_hsk_receiver_without_device_access(self):
        # The HSK Pro 4K receiver's config interface (hidraw6 on the owner's machine).
        nodes = [{"node": "hidraw6", "vendorId": 0x33E4, "productId": 0x5807, "name": "HSK",
                  "descriptor": "06ffff0900a10109001500250175089540b102c0"}]
        host = openmouse.Host()
        try:
            reply = host.request("match", 15, nodes=nodes)
            self.assertEqual(reply["match"]["node"], "hidraw6")
            self.assertEqual(reply["match"]["driver"], "GWolvesXviHidClient")
            self.assertEqual(reply["match"]["brand"], "G-Wolves")
            with self.assertRaisesRegex(ProtocolFailure, "no session"):
                host.request("describe", 5, session=99)
            opened = host.request("open", 15, nodes=nodes, node="hidraw6")
            with self.assertRaisesRegex(ProtocolFailure, "no method setVerifiedByte"):
                host.request("call", 5, session=opened["session"], method="setVerifiedByte",
                             args=[0, 0, "x"])
        finally:
            host.stop()


if __name__ == "__main__":
    unittest.main()
