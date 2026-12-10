import hashlib
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
import numpy as np
from .config import FPS
from .toolchain import media_tool


def command(args, cwd=None, timeout=600):
    if args[0] in ("ffmpeg", "ffprobe"):
        executable = media_tool(args[0])
        if not executable:
            raise ValueError(f"找不到 {args[0]}。Windows 离线版请完整解压，源码版请检查 FFmpeg 安装。")
        args = [executable, *args[1:]]
    try:
        p = subprocess.run([str(v) for v in args], cwd=cwd, capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise ValueError(f"找不到 {args[0]}，请安装并加入 PATH") from exc
    if p.returncode:
        message = p.stderr.decode(errors="replace").strip()[-700:]
        raise ValueError(f"{Path(str(args[0])).name} 处理失败：{message}")
    return p.stdout


def ff(args, **kwargs):
    return command(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-filter_threads", "1", "-filter_complex_threads", "1", "-y", *args], **kwargs)


def probe(path, kind="video"):
    raw = command(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                   "-show_streams", "-show_format", "-of", "json", path], timeout=40)
    info = json.loads(raw)
    fmt = info.get("format", {})
    allowed = {"mov", "mp4", "m4a", "3gp", "3g2", "mj2", "matroska", "webm", "mp3", "wav", "ogg", "flac", "aac"}
    if not set(fmt.get("format_name", "").split(",")).intersection(allowed):
        raise ValueError("请选择可读取的 MP4、MOV、WebM 或音频文件")
    streams = info.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    stream = video if kind == "video" else audio
    if not stream:
        raise ValueError("文件缺少可用的视频或音频轨")
    duration = float(stream.get("duration") or fmt.get("duration") or 0)
    if not math.isfinite(duration) or duration < 1 / FPS or duration > 3600:
        raise ValueError("单份素材的时长需在一帧到 60 分钟之间")
    w, h = int(video.get("width", 0)), int(video.get("height", 0))
    rotation = next((s.get("rotation", 0) for s in video.get("side_data_list", []) if "rotation" in s), 0)
    if int(rotation) % 180:
        w, h = h, w
    return {"frames": max(1, math.floor(duration * FPS + 0.0001)), "seconds": duration,
            "width": w, "height": h, "has_audio": bool(audio),
            "subtitle": next((s["index"] for s in streams if s["codec_type"] == "subtitle" and
                              s["codec_name"] in ("mov_text", "subrip", "webvtt", "ass")), None)}


def digest_file(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def mono(path, duration=None, rate=8000):
    args = ["-protocol_whitelist", "file,pipe", "-i", path, "-vn", "-map", "0:a:0"]
    if duration:
        args += ["-t", str(duration)]
    return np.frombuffer(ff([*args, "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]), dtype="<i2").astype(np.float32) / 32768


def parse_srt(text):
    pattern = re.compile(r"(\d{1,2}):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d\d):(\d\d)[,.](\d{1,3})")
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        lines = block.splitlines()
        for i, line in enumerate(lines):
            m = pattern.search(line)
            if m:
                def stamp(parts):
                    h, minute, sec, ms = parts
                    return round((int(h) * 3600 + int(minute) * 60 + int(sec) + int(ms.ljust(3, "0")) / 1000) * FPS)
                a, b = stamp(m.groups()[:4]), stamp(m.groups()[4:])
                label = re.sub("<[^>]*>", "", " ".join(lines[i + 1:])).strip()
                if b > a and label:
                    cues.append({"start": a, "end": b, "text": label[:500]})
                break
    return sorted(cues, key=lambda c: c["start"])


def stats_audio(signal, rate=8000):
    hop = max(1, round(rate * .1))
    usable = len(signal) // hop * hop
    if not usable:
        return {"energy": [], "beats": [], "bpm": None}
    frames = signal[:usable].reshape(-1, hop)
    energy = np.sqrt(np.mean(frames * frames, axis=1))
    # A positive spectral change marks a possible percussion onset.
    flux = np.empty(len(frames), dtype=np.float32)
    taper = np.hanning(hop)
    previous = None
    for first in range(0, len(frames), 512):
        batch = frames[first:first + 512]
        spectra = np.abs(np.fft.rfft(batch * taper, axis=1))
        before = spectra[:1] if previous is None else previous
        flux[first:first + len(batch)] = np.maximum(np.diff(spectra, axis=0, prepend=before), 0).mean(axis=1)
        previous = spectra[-1:]
    threshold = np.median(flux) + .35 * np.std(flux)
    peaks = [i for i in range(1, len(flux) - 1)
             if flux[i] > max(threshold, .015) and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]]
    selected = []
    for i in peaks:
        if not selected or i - selected[-1] >= 3:
            selected.append(i)
        elif flux[i] > flux[selected[-1]]:
            selected[-1] = i
    intervals = np.diff(selected) * .1
    musical = intervals[(intervals >= .3) & (intervals <= 1.2)]
    bpm = round(60 / float(np.median(musical))) if len(musical) else None
    return {"energy": [round(float(x), 4) for x in energy],
            "beats": [round(i * .1 * FPS) for i in selected], "bpm": bpm}


def key_frame(path, seconds, dest, width=384):
    ff(["-ss", f"{max(0, seconds):.4f}", "-protocol_whitelist", "file,pipe", "-i", path,
        "-an", "-frames:v", "1", "-vf", f"scale='min({width},iw)':-2", "-q:v", "4", dest], timeout=45)


def ocr_text(path, languages):
    if not languages or not shutil.which("tesseract"):
        return ""
    try:
        data = command(["tesseract", path, "stdout", "-l", languages, "--psm", "11"], timeout=10)
        return " ".join(data.decode(errors="replace").split())[:320]
    except (ValueError, subprocess.TimeoutExpired):
        return ""


def ocr_languages():
    if not shutil.which("tesseract") or os.getenv("STUDIO_OCR", "1") == "0":
        return ""
    available = set(command(["tesseract", "--list-langs"]).decode().splitlines()[1:])
    return "+".join(n for n in ("chi_sim", "eng") if n in available)

