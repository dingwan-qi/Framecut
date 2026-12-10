import hashlib
import json
import os
import shutil
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
from .config import DATA, FPS, RATE
from .media import ff
from .planner import duration, span
from .store import materialize, publish, safe_path, uid

SAMPLES = RATE // FPS


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def clock(frame):
    c = round(frame * 100 / FPS)
    return f"{c//360000}:{c//6000%60:02}:{c//100%60:02}.{c%100:02}"


def subtitle_events(c, assets, timeline):
    if not timeline["captions"] or not c["audio"]:
        return []
    start = c["ain"]
    end = start + c["frames"]
    cues = timeline.get("subtitles", {}).get(c["audio"], assets[c["audio"]]["cues"])
    return [(max(0, x["start"] - start), min(end, x["end"]) - start, x["text"])
            for x in cues if x["start"] < end and x["end"] > start]


def ass_file(path, events, width, height):
    font = max(13, round(min(width, height) * .043))
    margin = round(height * .085)
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\n"
          "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
          "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
          f"Style: Main,Noto Sans CJK SC,{font},&H00FFFFFF,&H00FFFFFF,&H00141414,&H80141414,0,0,0,0,100,100,0,0,1,2,0,2,18,18,{margin},1\n"
          "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")
    lines = []
    for a, b, caption in events:
        clean = caption.translate(str.maketrans({"\\": "／", "{": "（", "}": "）", "\r": " ", "\n": " "}))
        lines.append(f"Dialogue: 0,{clock(a)},{clock(b)},Main,,0,0,0,,{clean}")
    path.write_text(head + "\n".join(lines), encoding="utf-8-sig")


def geometry(aspect, profile):
    side = 1080 if profile == "export" else 360
    long = 1920 if profile == "export" else 640
    return {"9:16": (side, long), "16:9": (long, side), "1:1": (side, side)}[aspect]


def video_piece(c, tl, assets, size, work):
    a = assets[c["video"]]
    w, h = size
    events = subtitle_events(c, assets, tl)
    key = fingerprint(["video-v2", a["digest"], c["vin"], c["frames"], c["fit"], size, FPS, events])
    target = safe_path(f"cache/video/{key}.mp4")
    if target.exists():
        return target, True
    filters = ["setpts=PTS-STARTPTS", f"fps={FPS}"]
    if c["fit"] == "cover":
        filters += [f"scale={w}:{h}:force_original_aspect_ratio=increase:force_divisible_by=2", f"crop={w}:{h}"]
    else:
        filters += [f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2",
                    f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x101319"]
    filters += ["setsar=1", "tpad=stop_mode=clone:stop_duration=0.12", f"trim=end_frame={c['frames']}", "setpts=PTS-STARTPTS"]
    if events:
        ass_file(work / "captions.ass", events, w, h)
        filters.append("ass=captions.ass")
    tmp = work / (uid() + ".mp4")
    ff(["-ss", f"{c['vin']/FPS:.6f}", "-threads", "2", "-i", materialize(a["blob"]), "-map", "0:v:0", "-an",
        "-vf", ",".join(filters), "-frames:v", str(c["frames"]), "-c:v", "libx264", "-threads", "2",
        "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-video_track_timescale", "25000",
        "-map_metadata", "-1", tmp], cwd=work)
    os.replace(tmp, target)
    return target, False


def audio_piece(c, assets):
    n = c["frames"] * SAMPLES
    if c["audio"] is None:
        return np.zeros((n, 2), np.float32)
    a = assets[c["audio"]]
    if not a["info"]["has_audio"]:
        return np.zeros((n, 2), np.float32)
    # Fixed source-aligned blocks give every version the same decoded/resampled samples,
    # including when an edit introduces a cut inside a 44.1 kHz AAC stream.
    block_size = 5 * FPS
    start, end = c["ain"], c["ain"] + c["frames"]
    chunks = []
    for first in range(start // block_size * block_size, end, block_size):
        count = min(block_size, a["info"]["frames"] - first)
        key = fingerprint(["pcm-block-v1", a["digest"], first, count, RATE])
        f = safe_path(f"cache/audio/{key}.pcm")
        if not f.exists():
            raw = ff(["-ss", f"{first/FPS:.6f}", "-i", materialize(a["blob"]), "-t", f"{count/FPS:.6f}",
                    "-map", "0:a:0", "-vn", "-ar", str(RATE), "-ac", "2", "-f", "s16le", "-"])
            tmp = f.with_name(uid() + ".part")
            size = count * SAMPLES * 4
            tmp.write_bytes(raw[:size].ljust(size, b"\0"))
            os.replace(tmp, f)
        lo, hi = max(start, first), min(end, first + count)
        with f.open("rb") as source:
            source.seek((lo - first) * SAMPLES * 4)
            chunks.append(source.read((hi - lo) * SAMPLES * 4))
    return np.frombuffer(b"".join(chunks), dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768


def music_loop(name):
    bpm = 120 if name == "pulse" else 96
    interval = 60 / bpm
    t = np.arange(round(RATE * interval * 16)) / RATE
    beat = t / interval
    phase = t % interval
    root = np.array([130.8128, 103.8262, 155.5635, 116.5409])[np.floor(beat / 4).astype(int).clip(0, 3)]
    phase_root = np.cumsum(root) / RATE
    pad = .14 * np.sin(2 * np.pi * phase_root) + .055 * np.sin(2 * np.pi * phase_root * 1.5)
    kick = .32 * np.sin(2 * np.pi * (47 * phase + 1.4 * (1 - np.exp(-phase * 22)))) * np.exp(-phase * 21)
    arps = np.array([1, 1.5, 2, 1.25])[np.floor(beat * 2).astype(int) % 4]
    aphase = np.cumsum(root * arps * 2) / RATE
    pulse = .16 * np.sin(2 * np.pi * aphase) * np.exp(-(t % (interval / 2)) * 13)
    s = (pad + kick + pulse).astype(np.float32)
    s[:240] *= np.linspace(0, 1, 240)
    s[-240:] *= np.linspace(1, 0, 240)
    return np.stack([s, s * .97], axis=1)


def soundtrack(tl, assets, full_pcm, offset=0):
    if tl["music"] == "none":
        return full_pcm
    if tl["music"] in ("pulse", "drift"):
        music = music_loop(tl["music"])
    else:
        asset = assets[tl["music"]]
        # Only decode the part of a long track that can enter this short film.
        raw = ff(["-i", materialize(asset["blob"]), "-t", "61", "-vn", "-ac", "2", "-ar", str(RATE), "-f", "s16le", "-"])
        music = np.frombuffer(raw, dtype="<i2").reshape(-1, 2).astype(np.float32) / 32768
    if len(music) == 0:
        return full_pcm
    n = len(full_pcm)
    window = RATE // 50
    padded = np.pad(np.abs(full_pcm).mean(axis=1), (0, (-n) % window))
    levels = np.sqrt(np.mean(padded.reshape(-1, window)**2, axis=1))
    floor = .22
    envelope = 1.
    points = []
    for rms in levels:
        target = 1 - (1 - floor) * np.clip((rms - .012) / .055, 0, 1)
        envelope += (target - envelope) * (.55 if target < envelope else .07)
        points.append(envelope)
    duck = np.interp(np.arange(n), np.arange(len(points)) * window, points).astype(np.float32)
    ids = (np.arange(n) + offset * SAMPLES) % len(music)
    local_gain = np.ones(n, dtype=np.float32)
    pos = 0
    for c in span(tl["clips"], offset, offset + n // SAMPLES):
        end = pos + c["frames"] * SAMPLES
        local_gain[pos:end] = c.get("music_level", 1.)
        pos = end
    bed = music[ids] * (duck * tl["gain"] * local_gain)[:, None]
    return np.clip(full_pcm + bed, -.999, .999)


def render(pid, tl, assets, profile, start, end, report):
    total = duration(tl)
    lo = max(0, min(total - 1, int(start)))
    hi = max(lo + 1, min(total, int(end)))
    segments = span(tl["clips"], lo, hi)
    wh = geometry(tl["aspect"], profile)
    hits = 0
    tic = time.perf_counter()
    # Segment cache keys exclude edit IDs so a version change can reuse identical footage.
    with tempfile.TemporaryDirectory(dir=DATA) as tmp:
        work = Path(tmp)
        video = []
        audio = []
        for i, c in enumerate(segments):
            report(12 + int(i / len(segments) * 70), f"合成镜头 {i+1}/{len(segments)}")
            p, hit = video_piece(c, tl, assets, wh, work)
            video.append(p)
            hits += int(hit)
            audio.append(audio_piece(c, assets))
        report(84, "混合现场声与配乐")
        if tl["music"] != "none" and (lo > 0 or hi < total):
            # Warm up the ducking envelope on the same sound as a full render. One frame
            # of lookahead also keeps envelope interpolation at the right edge consistent.
            prefix = [audio_piece(c, assets) for c in span(tl["clips"], 0, lo)]
            suffix = [audio_piece(c, assets) for c in span(tl["clips"], hi, min(hi + 1, total))]
            mixed = soundtrack(tl, assets, np.concatenate(prefix + audio + suffix))[lo * SAMPLES:hi * SAMPLES]
        else:
            mixed = soundtrack(tl, assets, np.concatenate(audio), lo)
        with wave.open(str(work / "mix.wav"), "wb") as f:
            f.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
            f.writeframes(np.round(mixed * 32767).astype("<i2").tobytes())
        concat = work / "cuts.txt"
        # Use safe generated names. Hard links avoid copying the encoded fragments when possible.
        lines = []
        for i, path in enumerate(video):
            dest = work / f"piece{i:03}.mp4"
            try:
                os.link(path, dest)
            except OSError:
                shutil.copyfile(path, dest)
            lines.append(f"file '{dest.name}'")
        concat.write_text("\n".join(lines) + "\n", encoding="utf-8")
        output = work / "output.mp4"
        report(92, "封装 MP4")
        ff(["-f", "concat", "-safe", "1", "-i", concat, "-i", work / "mix.wav", "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", str(RATE),
            "-t", f"{(hi-lo)/FPS:.6f}", "-movflags", "+faststart", output], cwd=work)
        identity = fingerprint([tl, profile, lo, hi])
        key = f"renders/{pid}/{identity}.mp4"
        publish(key, output)
    return {"key": key, "url": "/media/" + key, "range": [lo, hi], "frames": hi - lo, "size": list(wh),
            "elapsed": round(time.perf_counter() - tic, 3), "segments": len(segments), "reused": hits, "profile": profile}

