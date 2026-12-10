"""Find the two FFmpeg programs used by the server and its media worker."""
from pathlib import Path
import shutil
import sys


RUNTIME = Path(__file__).resolve().parents[1] / "runtime"


def portable_windows():
    return sys.platform == "win32" and RUNTIME.is_dir()


def media_tool(name):
    if portable_windows():
        candidate = RUNTIME / "ffmpeg" / "bin" / (name + ".exe")
        return str(candidate) if candidate.is_file() else None
    return shutil.which(name)

