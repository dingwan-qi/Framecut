"""Start the single-user editor and its background media worker."""
import argparse
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path
from studio.toolchain import media_tool, portable_windows


def check_installation():
    # Loading the actual API also checks its native Python dependencies, including
    # NumPy, Pillow, pydantic-core, SQLite, and the multipart upload handler.
    from studio.api import app
    from studio.media import ff, probe
    from studio.render import ass_file

    with tempfile.TemporaryDirectory(prefix="framecut-check-") as folder:
        work = Path(folder)
        ass_file(work / "sample.ass", [(0, 6, "Framecut")], 96, 64)
        sample = work / "sample.mp4"
        ff(["-f", "lavfi", "-i", "color=c=black:size=96x64:rate=25:duration=0.24",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=0.24",
            "-vf", "ass=sample.ass", "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", sample], cwd=work, timeout=45)
        info = probe(sample)
        if info["frames"] != 6 or not info["has_audio"]:
            raise ValueError("测试视频的画面或声音不完整")
    print(f"{app.title} 环境检查通过 · 字幕、H.264 / AAC 编码和 ffprobe 均可用", flush=True)


def main():
    parser = argparse.ArgumentParser(description="帧序短视频剪辑工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="同时打开浏览器")
    parser.add_argument("--check", action="store_true", help="验证依赖和音视频编码后退出")
    args = parser.parse_args()
    for program in ("ffmpeg", "ffprobe"):
        if not media_tool(program):
            sys.exit(f"找不到 {program}。Windows 离线版请完整解压，源码版请检查 FFmpeg 安装。")
    try:
        import uvicorn
        if args.check or portable_windows():
            check_installation()
    except (ImportError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"启动检查失败：{exc}")
    if args.check:
        return
    url = f"http://127.0.0.1:{args.port}"
    print("帧序工作台  " + url, flush=True)
    if args.open:
        threading.Timer(1.4, lambda: webbrowser.open(url)).start()
    uvicorn.run("studio.api:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
