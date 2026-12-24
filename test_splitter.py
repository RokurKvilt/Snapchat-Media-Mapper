"""Run with python -m unittest. All exports are synthetic and isolated."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile, ZipInfo


class ExportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.input = self.root / "input"
        self.input.mkdir()
        self.output = self.root / "output"

    def run_script(self, script="splitter.py", success=True):
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve().with_name(script))],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertFalse(list(self.root.glob(".snapback-*")))
        return result

    def test_split_export_and_report(self):
        name = "2025-01-01_media~example.jpg"
        overlay = "2025-01-01_overlay~caption.png"
        timestamp = (2025, 1, 1, 0, 0, 0)
        message = {"Created": "2025-01-01 00:00:00 UTC", "Created(microseconds)": 1735689600000}
        with ZipFile(self.input / "sample.zip", "w") as z:
            z.writestr("json/chat_history.json", json.dumps({"demo": [dict(message, **{"Media IDs": "x"})]}))
            z.writestr("json/snap_history.json", "{}")
            z.writestr("json/friends.json", b'{"Friends": []}')
            z.writestr(ZipInfo("chat_media/" + name, timestamp), b"photo")
            z.writestr("memories/index.html", b"first")
        with ZipFile(self.input / "sample-2.ZIP", "w") as z:
            z.writestr(ZipInfo("chat_media/nested/" + name, timestamp), b"photo")
            z.writestr(ZipInfo("chat_media/" + overlay, timestamp), b"layer")
            z.writestr(ZipInfo("chat_media/2025-01-01_b~late.jpg", (2025, 1, 1, 0, 1, 0)), b"late")
            z.writestr("chat_media/thumbnail.jpg", b"preview")
            z.writestr("memories/index.html", b"second")

        result = self.run_script()
        self.assertEqual(result.stderr, "")
        self.assertIn("Chat media (4 files)", result.stdout)
        self.assertIn("1 / 2 (50.0%)", result.stdout)
        for label in ("Unmatched media", "Thumbnails and other", "Duplicates skipped", "Renamed to keep both"):
            self.assertRegex(result.stdout, label + r" +1\n")
        self.assertRegex(result.stdout, r"Overlays used +1 / 1")
        self.assertEqual((self.output / "memories/index (2).html").read_bytes(), b"second")
        history = self.output / "json/chat_history.json"
        expected = dict(message, matched_media=[{"filename": name, "overlay": overlay}])
        self.assertEqual(json.loads(history.read_bytes()), {"demo": [expected]})
        self.assertIn("0 missing files", self.run_script("check_timestamps.py").stdout)

        saved = history.read_bytes()
        friends = self.output / "json/friends.json"
        friends.unlink()
        rerun = self.run_script()
        self.assertRegex(rerun.stdout, r"JSON files added +1")
        self.assertNotIn("Matched media", rerun.stdout)
        self.assertEqual(friends.read_bytes(), b'{"Friends": []}')
        self.assertEqual(history.read_bytes(), saved)

    def test_no_eligible_files(self):
        with ZipFile(self.input / "sample.zip", "w") as z:
            z.writestr("json/snap_history.json", "{}")
            z.writestr("chat_media/thumbnail.png", b"preview")
        result = self.run_script()
        self.assertIn("No eligible files", result.stdout)
        self.assertIn("No dated messages", result.stdout)
        self.assertIn("chat_history.json was not found", result.stderr)

    def test_invalid_archive_does_not_publish(self):
        (self.input / "broken.zip").write_bytes(b"invalid")
        result = self.run_script(success=False)
        self.assertIn("Export failed", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
