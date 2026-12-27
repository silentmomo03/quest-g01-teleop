import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from recording_data import export_episode, write_json


class DataPermissionsTests(unittest.TestCase):
    def test_archive_permissions_are_portable_and_payload_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "sample"
            (root / "quest").mkdir(parents=True)
            source = root / "quest/input.jsonl"
            source.write_bytes(b'{"seq":1}\n')
            source.chmod(0o600)
            archive = export_episode(root, Path(temp) / "sample.zip")
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(z.read("sample/quest/input.jsonl"), source.read_bytes())
                for info in z.infolist():
                    self.assertEqual(info.create_system, 3)
                    self.assertEqual(
                        stat.S_IMODE(info.external_attr >> 16), 0o755 if info.is_dir() else 0o644
                    )

    @unittest.skipUnless(os.name == "posix", "POSIX permission bits are verified on G01")
    def test_new_files_under_service_umask(self):
        old = os.umask(0o022)
        try:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "sample"
                (root / "quest").mkdir(parents=True)
                write_json(root / "quest/episode.json", dict(description="permissions"))
                (root / "quest/input.jsonl").touch()
                archive = export_episode(root, Path(temp) / "sample.zip")
                for p in [root, root / "quest"]:
                    self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o755)
                for p in [root / "quest/episode.json", root / "quest/input.jsonl", archive]:
                    self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o644)
        finally:
            os.umask(old)


if __name__ == "__main__":
    unittest.main()
