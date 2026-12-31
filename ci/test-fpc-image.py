import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import fpc_image as image


class ImageInput(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sdk = Path(tmp.name)
        self.ci = self.sdk / "ci"
        self.ci.mkdir()
        self.enterContext(patch.object(image, "CI", self.ci))
        self.enterContext(patch.dict(os.environ, GH_TOKEN="fake", RUNNER_TEMP=tmp.name, GH_DEBUG="api"))
        self.root = self.sdk / ".repo/manifests"
        (self.root / "ci").mkdir(parents=True)
        self.ref = self.root / "ci" / image.PIN
        self.pin = dict(schema=1, enabled=True, infra_commit="a"*40, mkosi_commit="b"*40,
                        signed_sha256=hashlib.sha256(b"approved").hexdigest())
        (self.root / "rk3576-debian-ab.xml").write_text(
            '<manifest><project name="linux-rockchip-mkosi" path="mkosi" revision="'+"b"*40+'"/></manifest>')
        self.write(self.pin)

    def write(self, pin):
        for path in (self.ci / image.PIN, self.ref):
            path.write_text(json.dumps(pin))

    def test_default_and_historical(self):
        self.write(dict(schema=1, enabled=False))
        self.assertIsNone(image.selection(self.sdk))
        self.ref.unlink()
        self.assertIsNone(image.selection(self.sdk))

    def test_pin_is_closed_and_immutable(self):
        self.ref.write_text("{}")
        with self.assertRaises(ValueError):
            image.selection(self.sdk)
        for change in [dict(receipt="x"), dict(enabled=False), dict(infra_commit="latest"),
                       dict(mkosi_commit="a"*40), dict(signed_sha256="../other"), dict(enabled=1)]:
            self.write(self.pin | change)
            with self.assertRaises(ValueError):
                image.selection(self.sdk)

    def test_only_the_signed_file_is_requested(self):
        with patch.object(image.subprocess, "check_output", return_value=b"approved") as request:
            path = image.fetch(image.selection(self.sdk))
        self.assertEqual(path.read_bytes(), b"approved")
        self.assertEqual(list(path.parent.iterdir()), [path])
        args, kwargs = request.call_args
        self.assertIn("ci/ta-artifacts/"+self.pin["signed_sha256"]+".ta?ref="+"a"*40, args[0][4])
        self.assertNotIn("fake", " ".join(args[0]))
        self.assertNotIn("GH_DEBUG", kwargs["env"])

    def test_no_fallback(self):
        with patch.object(image.subprocess, "check_output", return_value=b"other"), self.assertRaises(ValueError):
            image.fetch(image.selection(self.sdk))
        self.assertFalse(list(self.sdk.glob("fpc-image-*")))


if __name__ == "__main__":
    unittest.main()
