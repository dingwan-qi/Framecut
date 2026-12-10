import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import toolchain


class PortableMediaTools(unittest.TestCase):
    def test_both_tools_resolve_inside_a_relocated_bundle(self):
        with tempfile.TemporaryDirectory(prefix="Framecut 空格 ") as temp:
            runtime = Path(temp) / "runtime"
            programs = runtime / "ffmpeg" / "bin"
            programs.mkdir(parents=True)
            with patch.object(toolchain, "RUNTIME", runtime), patch.object(toolchain.sys, "platform", "win32"):
                with patch.object(toolchain.shutil, "which", side_effect=AssertionError("used system PATH")):
                    for name in ("ffmpeg", "ffprobe"):
                        self.assertIsNone(toolchain.media_tool(name))
                        exe = programs / (name + ".exe")
                        exe.touch()
                        self.assertEqual(toolchain.media_tool(name), str(exe))

