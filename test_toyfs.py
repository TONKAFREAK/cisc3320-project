import tempfile
import unittest
from pathlib import Path

from toyfs import DiskError, ToyFS


class ToyFSTests(unittest.TestCase):
    def verify_unchanged(self, fs, message, action):
        original = bytes(fs.disk)
        with self.assertRaisesRegex(DiskError, message):
            action()
        self.assertEqual(original, fs.disk)
        self.assertTrue(fs.check().startswith("OK"))

    def test_block_boundaries_and_restart(self):
        fs = ToyFS()
        fs.mkdir("/work")
        for size, blocks, indirect in ((256, 1, "no"), (257, 2, "no"),
                                       (2560, 10, "no"), (2561, 11, "yes"),
                                       (18944, 74, "yes")):
            with self.subTest(size=size):
                data = (bytes(range(256)) * 74)[:size]
                fs.write("/work/file", data)
                self.assertEqual(fs.cat("/work/file"), data)
                self.assertIn(f"size={size} data_blocks={blocks} indirect={indirect}", fs.stat("/work/file"))
                self.assertTrue(fs.check().startswith("OK"))
        self.verify_unchanged(fs, "file too large", lambda: fs.write("/work/file", bytes(18945)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "restart.img"
            fs.save(path)
            restarted = ToyFS.load(path)
        self.assertEqual(fs.disk, restarted.disk)
        self.assertEqual(restarted.ls("/work"), ["file"])
        self.assertEqual(restarted.cat("/work/file"), data)

    def test_fill_reuse_and_rollback(self):
        fs = ToyFS(blocks=12, inodes=8)
        fs.write("/one", b"a" * 256)
        start = fs._block_numbers(fs._inode(fs._lookup(["one"])))[0][0]
        fs.write("/two", b"b" * 1280)
        self.verify_unchanged(fs, "disk full", lambda: fs.write("/overflow", bytes(257)))
        self.verify_unchanged(fs, "disk full", lambda: fs.write("/two", bytes(1800)))
        fs.rm("/one")
        fs.write("/new", b"c" * 256)
        self.assertEqual(fs._block_numbers(fs._inode(fs._lookup(["new"])))[0][0], start)
        self.assertTrue(fs.check().startswith("OK"))

    def test_path_and_inode_errors(self):
        fs = ToyFS(inodes=3)
        fs.mkdir("/dir")
        fs.write("/dir/file", b"data")
        for message, action in (
            ("already exists", lambda: fs.mkdir("/dir")),
            ("directory not empty", lambda: fs.rm("/dir")),
            ("not found", lambda: fs.rm("/missing")),
            ("not a directory", lambda: fs.mkdir("/dir/file/next")),
            ("no free inodes", lambda: fs.mkdir("/another")),
        ):
            self.verify_unchanged(fs, message, action)

    def test_checker_rejects_invalid_image(self):
        fs = ToyFS()
        fs._bit(fs.layout.inode_bitmap, 1, True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.img"
            fs.save(path)
            with self.assertRaisesRegex(DiskError, "inode bitmap"):
                ToyFS.load(path)


if __name__ == "__main__":
    unittest.main()
