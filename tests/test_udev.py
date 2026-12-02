import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from fakes import FakeDriver

from mousectrl import udev
from mousectrl.families import FAMILIES
from mousectrl.profiles import Profile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

UNKNOWN = Profile("acme", "Acme", "generic", "1234", ("0001",))
COVERED = Profile("hsk", "HSK", "family:fake", "33e4", ("5807",))

# The rule file every release up to 4.0.3 wrote: one whole-vendor line each.
OLD_FORMAT = """\
# Mouse CTRL -- hidraw access for supported mice.
KERNEL=="hidraw*", ATTRS{idVendor}=="33e4", MODE="0660", TAG+="uaccess"
"""


def grant_lines(text):
    return [line for line in text.splitlines() if "uaccess" in line and not line.startswith("#")]


class RenderTest(unittest.TestCase):
    def test_family_products_get_their_config_interface_only(self):
        text = udev.render((FakeDriver,), [COVERED])
        self.assertIn(
            'SUBSYSTEMS=="usb", ATTRS{idVendor}=="33e4", ATTRS{idProduct}=="5807", GOTO="mousectrl_config"',
            text)
        self.assertNotIn('ATTRS{idProduct}=="5807", GOTO="mousectrl_pointer"', text)
        self.assertTrue(udev.shape_ok(text))

    def test_no_grant_names_a_vendor_without_an_interface(self):
        text = udev.render(FAMILIES, [UNKNOWN], ((0xABCD, 0x0002),))
        grants = grant_lines(text)
        self.assertEqual(grants, [
            'SUBSYSTEMS=="usb", ATTRS{bInterfaceProtocol}=="00", MODE="0660", TAG+="uaccess"',
            'SUBSYSTEMS=="usb", ATTRS{bInterfaceProtocol}=="02", MODE="0660", TAG+="uaccess"',
        ])
        self.assertNotIn("idVendor", "\n".join(grants))

    def test_every_supported_product_and_only_those(self):
        text = udev.render(FAMILIES, [])
        listed = set(re.findall(r'idVendor\}=="(\w{4})", ATTRS\{idProduct\}=="(\w{4})", GOTO="mousectrl_config"', text))
        want = {(f"{v:04x}", f"{p:04x}") for family in FAMILIES for v, p in family.supported_ids()}
        self.assertEqual(listed, want)
        self.assertIn(("33e4", "5807"), listed)
        self.assertIn(("3554", "f509"), listed)

    def test_unknown_mouse_gets_its_pointer_interface_only(self):
        text = udev.render((FakeDriver,), [UNKNOWN], ((0xABCD, 0x0002),))
        self.assertIn('ATTRS{idVendor}=="1234", ATTRS{idProduct}=="0001", GOTO="mousectrl_pointer"', text)
        self.assertIn('ATTRS{idVendor}=="abcd", ATTRS{idProduct}=="0002", GOTO="mousectrl_pointer"', text)
        self.assertTrue(udev.shape_ok(text))

    @unittest.skipUnless(shutil.which("udevadm"), "udevadm not installed")
    def test_udevadm_accepts_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "60-mousectrl.rules")
            with open(path, "w") as fh:
                fh.write(udev.render(FAMILIES, [UNKNOWN]))
            run = subprocess.run(["udevadm", "verify", "--no-style", path],
                                 capture_output=True, text=True)
            if "Unknown option" in run.stderr or "unrecognized option" in run.stderr:
                self.skipTest("udevadm has no verify --no-style")
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


GOOD = udev.render(FAMILIES, [UNKNOWN])
BAD = {
    "old whole-vendor format": OLD_FORMAT,
    "extra RUN line": GOOD.replace('LABEL="mousectrl_end"', 'RUN+="/bin/sh -c evil"\nLABEL="mousectrl_end"'),
    "grant line without an interface": GOOD.replace(
        'GOTO="mousectrl_end"\n\n# A supported',
        'KERNEL=="hidraw*", MODE="0666"\nGOTO="mousectrl_end"\n\n# A supported', 1),
    "keyboard interface granted": GOOD.replace('bInterfaceProtocol}=="00"', 'bInterfaceProtocol}=="01"'),
    "labels swapped": GOOD.replace('LABEL="mousectrl_config"', 'LABEL="mousectrl_tmp"')
                          .replace('LABEL="mousectrl_pointer"', 'LABEL="mousectrl_config"')
                          .replace('LABEL="mousectrl_tmp"', 'LABEL="mousectrl_pointer"'),
    "id line after the labels": GOOD.replace(
        'LABEL="mousectrl_end"',
        'SUBSYSTEMS=="usb", ATTRS{idVendor}=="1234", ATTRS{idProduct}=="0001", GOTO="mousectrl_config"\n'
        'LABEL="mousectrl_end"'),
    "uppercase id": GOOD.replace('"33e4"', '"33E4"'),
    "literal PAIR line": GOOD.replace('LABEL="mousectrl_end"', 'PAIR\nLABEL="mousectrl_end"'),
    "no id lines": re.sub(r'(?m)^SUBSYSTEMS=="usb", ATTRS\{idVendor\}.*\n', "", GOOD),
    "only comments": "# nothing\n",
    "empty": "",
}


class ShapeTest(unittest.TestCase):
    def test_render_output_is_valid(self):
        self.assertTrue(udev.shape_ok(GOOD))

    def test_bad_files_are_refused(self):
        for name, text in BAD.items():
            with self.subTest(name):
                self.assertFalse(udev.shape_ok(text))


class ValidatorsAgreeTest(unittest.TestCase):
    """The panel, install.sh and the root script all check the shape udev.py
    writes; each must accept GOOD and refuse every BAD text."""

    cases = [("good", GOOD, True)] + [(n, t, False) for n, t in BAD.items()]

    def test_install_sh(self):
        with open(os.path.join(ROOT, "install.sh")) as fh:
            source = fh.read()
        block = source[source.index("RULE_PAIR="):source.index("rule_file_text() {")]
        for name, text, want in self.cases:
            with self.subTest(name):
                run = subprocess.run(["bash", "-c", block + '\nvalidate_rule_text >/dev/null'],
                                     input=text, capture_output=True, text=True)
                self.assertEqual(run.returncode == 0, want, run.stderr)

    def test_root_script(self):
        with open(os.path.join(ROOT, "Backend.qml")) as fh:
            qml = fh.read()
        body = qml[qml.index("readonly property string ruleScript:"):qml.index("function installRule")]
        script = "".join(json.loads(s) for s in re.findall(r'"(?:[^"\\]|\\.)*"', body))
        self.assertIn("/usr/bin/install -o root", script)
        # Everything up to the install, then report success instead of installing.
        checked = script[:script.index("printf '%s\\n' \"$text\" | /usr/bin/install")] + "exit 0\n"
        for name, text, want in self.cases:
            with self.subTest(name):
                run = subprocess.run(["bash", "-c", checked, "mousectrl-rule", "/nonexistent"],
                                     input=text, capture_output=True, text=True)
                self.assertEqual(run.returncode == 0, want, run.stderr)
                if not want:
                    self.assertIn(run.returncode, (3, 4))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_model_js(self):
        program = (
            "const fs = require('fs'), vm = require('vm');"
            "const M = vm.createContext({});"
            "vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), M);"
            "const texts = JSON.parse(fs.readFileSync(0, 'utf8'));"
            "process.stdout.write(JSON.stringify(texts.map(t => M.isValidRuleText(t))));"
        )
        run = subprocess.run(["node", "-e", program, os.path.join(ROOT, "Model.js")],
                             input=json.dumps([t for _, t, _ in self.cases]),
                             capture_output=True, text=True, check=True)
        for (name, _, want), got in zip(self.cases, json.loads(run.stdout)):
            with self.subTest(name):
                self.assertEqual(got, want)


class InstalledStatusTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.rule_file = os.path.join(self._tmp.name, "60-mousectrl.rules")
        self.text = udev.render((FakeDriver,), [UNKNOWN])

    def tearDown(self):
        self._tmp.cleanup()

    def install(self, text):
        with open(self.rule_file, "w") as fh:
            fh.write(text)

    def status(self):
        return udev.installed_status(self.text, self.rule_file)

    def test_absent(self):
        self.assertEqual(self.status(), {"present": False, "upToDate": False})

    def test_current(self):
        self.install(self.text)
        self.assertEqual(self.status(), {"present": True, "upToDate": True})

    def test_comment_changes_do_not_make_it_stale(self):
        self.install(self.text.replace("# Mouse CTRL", "# An older header"))
        self.assertTrue(self.status()["upToDate"])

    def test_missing_line_is_stale(self):
        self.install(udev.render((FakeDriver,), []))
        self.assertEqual(self.status(), {"present": True, "upToDate": False})

    def test_extra_pair_is_left_alone(self):
        self.install(udev.render((FakeDriver,), [UNKNOWN], ((0xABCD, 0x0002),)))
        self.assertTrue(self.status()["upToDate"])

    def test_whole_vendor_file_from_before_is_stale(self):
        self.install(OLD_FORMAT + self.text)
        self.assertFalse(self.status()["upToDate"])
        self.install(OLD_FORMAT)
        self.assertFalse(self.status()["upToDate"])


if __name__ == "__main__":
    unittest.main()
