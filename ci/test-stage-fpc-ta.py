import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('stage', Path(__file__).with_name('stage-fpc-ta.py'))
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)


class Staging(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = self.root / 'verified'
        self.src.write_bytes(b'approved')
        self.pin = dict(signed_sha256=hashlib.sha256(b'approved').hexdigest())
        self.tree = self.root / 'lapis-fpc-tee'

    def test_repeat_and_disable(self):
        for _ in range(2):
            stage.stage(self.root, self.pin, self.src)
            self.assertEqual(list(self.tree.iterdir()), [self.tree / stage.TA])
            self.assertEqual((self.tree / stage.TA).read_bytes(), b'approved')
        stage.stage(self.root, None, None)
        self.assertFalse(self.tree.exists())

    def test_changed_source_cannot_reuse_old_file(self):
        stage.stage(self.root, self.pin, self.src)
        self.src.write_bytes(b'unapproved')
        with self.assertRaises(ValueError):
            stage.stage(self.root, self.pin, self.src)
        self.assertFalse(self.tree.exists())

    def test_unexpected_or_symlinked_directory(self):
        self.tree.symlink_to(self.root)
        with self.assertRaises(ValueError):
            stage.clean(self.root)
        self.tree.unlink()
        self.tree.mkdir()
        (self.tree / 'extra').touch()
        with self.assertRaises(OSError):
            stage.stage(self.root, self.pin, self.src)
        self.assertTrue((self.tree / 'extra').exists())


if __name__ == "__main__":
    unittest.main()
