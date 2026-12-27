"""Test foreground relay leasing without an Android SDK or headset."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class RelayActivityTests(unittest.TestCase):
    def test_fragmented_websocket_and_renewable_idle_lease(self):
        javac = shutil.which("javac")
        if not javac and os.environ.get("JAVA_HOME"):
            javac = shutil.which("javac", path=str(Path(os.environ["JAVA_HOME"]) / "bin"))
        if not javac:
            self.skipTest("JDK is required for this Android relay test")
        root = Path(__file__).resolve().parents[1]
        java = shutil.which("java", path=str(Path(javac).parent))
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(
                [
                    javac,
                    "-encoding",
                    "UTF-8",
                    "-d",
                    tmp,
                    str(root / "android/RelayActivity.java"),
                    str(root / "tests/RelayActivityCheck.java"),
                ],
                check=True,
            )
            subprocess.run(
                [java, "-cp", tmp, "local.questg1.launcher.RelayActivityCheck"], check=True
            )
