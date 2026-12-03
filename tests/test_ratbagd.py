import json
import os
import tempfile
import unittest
from unittest import mock

from fakes import MOUSE_DESC, FakeSysfs

from mousectrl import fingerprint
from mousectrl.api import Api
from mousectrl.errors import InvalidValue, NoResponse, ProtocolFailure
from mousectrl.families import ratbagd
from mousectrl.families.base import validate_value
from mousectrl.families.ratbagd import SPECIAL, Ratbagd
from mousectrl.ratbag import Ratbag, RatbagError

SERVICE = "org.freedesktop.ratbag1"
ROOT = "/org/freedesktop/ratbag1"
PROFILE = ROOT + "/profile/hidraw0/p0"
RES = ROOT + "/resolution/hidraw0/p0/r"
BTN = ROOT + "/button/hidraw0/p0/b"
DPI_VALUES = list(range(100, 25601, 50))


def v(t, data):
    return {"type": t, "data": data}


class FakeDaemon:
    """ratbagd API 2 over `busctl --json=short`: get-property, set-property
    and call, with libratbag's dirty flag (set by any change, cleared by a
    successful Commit)."""

    def __init__(self, device="hidraw0"):
        self.device = f"{ROOT}/device/{device}"
        self.props = {
            (ROOT, "Manager"): {"APIVersion": v("i", 2), "Devices": v("ao", [self.device])},
            (self.device, "Device"): {"Name": v("s", "Logitech G403"), "FirmwareVersion": v("s", "99.2"),
                                      "Profiles": v("ao", [PROFILE])},
            (PROFILE, "Profile"): {
                "IsActive": v("b", True), "Disabled": v("b", False), "IsDirty": v("b", False),
                "ReportRate": v("u", 1000), "ReportRates": v("au", [125, 250, 500, 1000]),
                "AngleSnapping": v("i", 0), "Debounce": v("i", 8), "Debounces": v("au", [4, 8, 12]),
                "Resolutions": v("ao", [RES + "0", RES + "1", RES + "2"]),
                "Buttons": v("ao", [BTN + str(i) for i in range(6)]),
            },
        }
        for i, (dpi, active, disabled) in enumerate([(800, True, False), (1600, False, False),
                                                     (3200, False, True)]):
            self.props[(RES + str(i), "Resolution")] = {
                "IsActive": v("b", active), "IsDisabled": v("b", disabled),
                "Resolution": v("v", v("u", dpi)), "Resolutions": v("au", DPI_VALUES)}
        mappings = [(1, 1), (1, 2), (1, 3), (1, 4), (2, SPECIAL + 7), (4, None)]
        for i, (kind, value) in enumerate(mappings):
            inner = v("u", value) if value is not None else v("a(uu)", [[1, 30], [0, 30]])
            self.props[(BTN + str(i), "Button")] = {
                "Index": v("u", i), "Mapping": v("(uv)", [kind, inner]),
                "ActionTypes": v("au", [0, 1, 2, 3, 4])}
        self.calls = []
        self.commit_fails = False

    def _dirty(self, value):
        self.props[(PROFILE, "Profile")]["IsDirty"] = v("b", value)

    def __call__(self, args):
        self.calls.append(args)
        op, service, path, iface = args[0], args[1], args[2], args[3].rsplit(".", 1)[-1]
        assert service == SERVICE
        if (path, iface) not in self.props:
            raise RatbagError("Unknown object")
        props = self.props[(path, iface)]
        if op == "get-property":
            return "".join(json.dumps(props[n]) + "\n" for n in args[4:])
        if op == "set-property":
            name, sig, values = args[4], args[5], args[6:]
            if sig == "v":
                inner = values[0]
                nums = [int(x) for x in values[1:]]
                props[name] = v("v", v(inner, nums[0] if inner == "u" else nums))
            elif sig == "(uv)":
                props[name] = v("(uv)", [int(values[0]), v(values[1], int(values[2]))])
            else:
                props[name] = v(sig, int(values[0]))
            self._dirty(True)
            return ""
        if op == "call":
            method = args[4]
            if method == "Commit":
                if not self.commit_fails:
                    self._dirty(False)
            elif method == "SetActive":
                for i in range(3):
                    self.props[(RES + str(i), "Resolution")]["IsActive"] = v("b", RES + str(i) == path)
                self._dirty(True)
            return json.dumps(v("u", [0])) + "\n"
        raise AssertionError(args)

    def writes(self):
        return [a[2:] for a in self.calls if a[0] in ("set-property", "call")]


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        service = os.path.join(self._tmp.name, "ratbag.service")
        open(service, "w").close()
        self.daemon = FakeDaemon()
        bus = Ratbag(self.daemon, service)
        patcher = mock.patch.object(ratbagd, "client", bus)
        patcher.start()
        self.addCleanup(patcher.stop)
        ratbagd.forget()
        self.addCleanup(ratbagd.forget)
        self.sysfs = FakeSysfs(self._tmp.name)
        self.sysfs.add(vid=0x046D, pid=0xC083, name="Logitech G403", phys="usb-1/input0",
                       desc=MOUSE_DESC, boot_protocol=2)
        self.fp = fingerprint.mice(self.sysfs.sysfs, self.sysfs.dev)[0]
        self.driver = Ratbagd(self.fp)
        self.caps = {c.id: c for c in self.driver.capabilities()}

    def write(self, cap_id, value):
        return self.driver.write(cap_id, validate_value(self.caps[cap_id], value))


class RatbagdTest(_Base):
    def test_claims_a_mouse_ratbagd_manages_without_a_node_grant(self):
        self.assertTrue(Ratbagd.matches(self.fp))
        self.assertTrue(Ratbagd.reachable(self.fp))
        self.assertIsNone(Ratbagd.config_node(self.fp))
        self.daemon.props[(ROOT, "Manager")]["Devices"] = v("ao", [])
        ratbagd.forget()
        self.assertFalse(Ratbagd.matches(self.fp))

    def test_capabilities(self):
        self.assertEqual(list(self.caps), ["firmware", "dpiStages", "pollingRate", "angleSnap",
                                           "debounce", "button1", "button2", "button3", "button4",
                                           "button5", "button6"])
        stages = self.caps["dpiStages"]
        self.assertEqual((stages.minimum, stages.maximum, stages.step, stages.max_stages),
                         (100, 25600, 50, 2))
        self.assertEqual(self.caps["pollingRate"].options, (125, 250, 500, 1000))
        self.assertEqual(self.caps["debounce"].options, (4, 8, 12))
        # The primary click and a macro button stay with Piper.
        self.assertTrue(self.caps["button1"].read_only)
        self.assertTrue(self.caps["button6"].read_only)
        self.assertFalse(self.caps["button4"].read_only)
        self.assertEqual(self.caps["button4"].label, "Back")
        self.assertIn("DPI cycle up", self.caps["button4"].options)
        self.assertIn("Disabled", self.caps["button4"].options)

    def test_reads(self):
        read = self.driver.read
        self.assertEqual(read("dpiStages"), {"active": 0, "stages": [{"dpi": 800, "color": None},
                                                                     {"dpi": 1600, "color": None}]})
        self.assertEqual(read("pollingRate"), 1000)
        self.assertFalse(read("angleSnap"))
        self.assertEqual(read("debounce"), 8)
        self.assertEqual(read("button4"), "Back")
        self.assertEqual(read("button5"), "DPI cycle up")
        self.assertEqual(read("button6"), "Custom")
        self.assertEqual(read("firmware"), "99.2")

    def test_polling_write_sets_commits_and_waits_for_the_dirty_flag(self):
        self.assertEqual(self.write("pollingRate", 500), 500)
        self.assertEqual(self.daemon.writes(), [
            [PROFILE, "org.freedesktop.ratbag1.Profile", "ReportRate", "u", "500"],
            [self.daemon.device, "org.freedesktop.ratbag1.Device", "Commit"],
        ])

    def test_toggle_and_debounce(self):
        self.assertTrue(self.write("angleSnap", True))
        self.assertEqual(self.write("debounce", 12), 12)
        sets = [w[2:] for w in self.daemon.writes() if w[2] != "Commit"]
        self.assertEqual(sets, [["AngleSnapping", "i", "1"], ["Debounce", "i", "12"]])

    def test_stage_write_changes_only_what_differs(self):
        new = {"active": 1, "stages": [{"dpi": 800, "color": None}, {"dpi": 1650, "color": None}]}
        self.assertEqual(self.write("dpiStages", new), new)
        self.assertEqual(self.daemon.writes(), [
            [RES + "1", "org.freedesktop.ratbag1.Resolution", "Resolution", "v", "u", "1650"],
            [RES + "1", "org.freedesktop.ratbag1.Resolution", "SetActive"],
            [self.daemon.device, "org.freedesktop.ratbag1.Device", "Commit"],
        ])

    def test_paired_axes_keep_their_type(self):
        self.daemon.props[(RES + "0", "Resolution")]["Resolution"] = v("v", v("(uu)", [800, 800]))
        new = {"active": 0, "stages": [{"dpi": 900, "color": None}, {"dpi": 1600, "color": None}]}
        self.write("dpiStages", new)
        self.assertEqual(self.daemon.writes()[0][2:], ["Resolution", "v", "(uu)", "900", "900"])

    def test_separate_axes_are_read_only(self):
        self.daemon.props[(RES + "0", "Resolution")]["Resolution"] = v("v", v("(uu)", [800, 400]))
        driver = Ratbagd(self.fp)
        cap = {c.id: c for c in driver.capabilities()}["dpiStages"]
        self.assertTrue(cap.read_only)

    def test_a_dpi_outside_the_list_is_refused_and_nothing_is_left_dirty(self):
        self.daemon.props[(RES + "1", "Resolution")]["Resolutions"] = v("au", [400, 800, 1600])
        driver = Ratbagd(self.fp)
        new = {"active": 0, "stages": [{"dpi": 850, "color": None}, {"dpi": 1650, "color": None}]}
        with self.assertRaisesRegex(InvalidValue, "1650 DPI"):
            driver.write("dpiStages", new)
        # Stage 0 was set before stage 1 failed; it was put back and committed.
        self.assertEqual(driver.read("dpiStages")["stages"][0]["dpi"], 800)
        self.assertFalse(self.daemon.props[(PROFILE, "Profile")]["IsDirty"]["data"])

    def test_button_write(self):
        self.assertEqual(self.write("button4", "Forward"), "Forward")
        self.assertEqual(self.daemon.writes()[0][2:], ["Mapping", "(uv)", "1", "u", "5"])
        self.assertEqual(self.write("button4", "Disabled"), "Disabled")
        self.assertEqual(self.write("button4", "Wheel up"), "Wheel up")
        self.assertEqual(self.daemon.writes()[-2][2:], ["Mapping", "(uv)", "2", "u", str(SPECIAL + 4)])

    def test_unsaved_changes_from_another_client_are_not_committed(self):
        self.daemon._dirty(True)
        with self.assertRaisesRegex(ProtocolFailure, "never saved"):
            self.write("pollingRate", 500)
        self.assertEqual(self.daemon.writes(), [])

    def test_a_commit_that_never_finishes_is_a_failure(self):
        self.daemon.commit_fails = True
        with mock.patch.object(ratbagd, "COMMIT_TIMEOUT", 0.2):
            with self.assertRaisesRegex(NoResponse, "did not finish"):
                self.write("pollingRate", 500)

    def test_daemon_errors_become_protocol_failures(self):
        del self.daemon.props[(PROFILE, "Profile")]
        with self.assertRaisesRegex(ProtocolFailure, "ratbagd"):
            self.driver.snapshot(fresh=True)


class RatbagdApiTest(_Base):
    def test_write_test_and_profile_through_the_api(self):
        profiles = os.path.join(self._tmp.name, "profiles")
        api = Api(families=(Ratbagd,), scan=lambda: [self.fp], profile_dir=profiles,
                  rule_file=os.path.join(self._tmp.name, "rule"))
        devices = api.devices()["devices"]
        self.assertTrue(devices[0]["accessible"])
        self.assertEqual(devices[0]["family"]["id"], "ratbagd")
        result = api.test_write(self.fp.key, "pollingRate")
        self.assertTrue(result["passed"])
        self.assertEqual(result["restored"], 1000)
        api.save_profile(self.fp.key, "G403", {"pollingRate": {"state": "tested"}})
        self.assertEqual(api.write(self.fp.key, "pollingRate", 250)["value"], 250)
        # ratbagd opens the mouse itself: the rule grants it only the pointer
        # read every set-up mouse gets for measuring, never the config interface.
        rule = api.udev_rule()["text"]
        self.assertIn('ATTRS{idProduct}=="c083", GOTO="mousectrl_pointer"', rule)
        self.assertNotIn('"c083", GOTO="mousectrl_config"', rule)


if __name__ == "__main__":
    unittest.main()
