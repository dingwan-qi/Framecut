"""Rebuild the original motion-graphics demo. The app already ships the MP4s."""
import json
import math
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "studio" / "demo"
DEST.mkdir(exist_ok=True)
FPS = 25
W, H = 640, 360
FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
       "C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]
BOLDS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
       "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"]


def font(size, bold=False):
    path = next((p for p in (BOLDS if bold else FONTS) if Path(p).exists()), None)
    return ImageFont.truetype(path, size) if path else ImageFont.load_default(size=size)


F = {n: font(n, n in (36, 42, 54)) for n in (9, 11, 14, 20, 36, 42, 54)}
Y, X = np.mgrid[0:H, 0:W]
noise = np.random.default_rng(8).normal(0, 1.2, (H, W, 1))
inks = [(251, 130, 68), (148, 178, 239), (244, 165, 90)]


def scene(index, t):
    # A moving field of ocean-like contour lines, created from analytic functions.
    bg = np.array([16, 22, 30]) if index != 1 else np.array([19, 26, 37])
    shade = (X / W * .6 + (1 - Y / H) * .4)[..., None]
    arr = np.clip(bg + shade * np.array([12, 7, 6]) + noise, 0, 255).astype("uint8")
    im = Image.fromarray(arr)
    d = ImageDraw.Draw(im)
    cx = (376 if index == 0 else 329) + 18 * math.sin(t * .24)
    cy = (175 if index != 2 else 163) + 5 * math.cos(t * .45)
    for k in range(77):
        phi = k / 76 * math.pi
        s = math.sin(phi)**.78
        width = (200 if index != 1 else 152) * s
        y = cy + (k - 38) * (2.75 if index != 1 else 2.25)
        xx = np.linspace(-1, 1, 98)
        ridge = 19 * np.sin(xx * 4 + phi * 2 + t * .63) + 11 * np.sin(xx * 7.3 - phi + t * .28)
        zz = y + ridge * s + 12 * xx
        xs = cx + width * xx
        pos = np.column_stack([xs, zz]).astype(int)
        strength = .34 + .66 * (math.sin(phi)**.6)
        col = tuple(int(min(255, v * strength + (21 if z == 0 else 3))) for z, v in enumerate(inks[index]))
        d.line([tuple(t) for t in pos], fill=col, width=1 + (k % 9 == 0))
    cream = (244, 239, 225)
    d.text((25, 19), "FIELDWORK  /  MOTION NOTES", font=F[11], fill=cream)
    d.text((W - 81, 20), f"ACT  0{index+1}", font=F[11], fill=cream)
    if index == 1:
        d.rectangle((25, 54, 141, 290), fill=(24, 33, 45), outline=(64, 78, 91))
        d.text((35, 66), "CONTROL", font=F[14], fill=cream)
        for j, label in enumerate(("Amplitude", "Frequency", "Phase")):
            y = 119 + j * 55
            d.text((36, y - 15), label, font=F[9], fill=(181, 191, 203))
            d.line((36, y + 4, 125, y + 4), fill=(72, 84, 93), width=2)
            q = 79 + int(32 * math.sin(t * .8 + j))
            d.ellipse((q - 3, y + 1, q + 3, y + 7), fill=(238, 167, 108))
        d.text((155, 276), "Signal preview", font=F[20], fill=cream)
    else:
        d.text((24, 202 if index == 0 else 227), "TIDAL" if index == 0 else "AFTERGLOW", font=F[54 if index == 0 else 42], fill=cream)
        if index == 0:
            d.text((24, 253), "STUDIES", font=F[54], fill=cream)
    d.line((25, 323, 615, 323), fill=(96, 100, 101))
    d.text((25, 334), ("01   OPENING STUDY", "02   LIVE CONTROLS", "03   FINAL OUTPUT")[index], font=F[9], fill=cream)
    d.text((535, 334), f"00:{int(t):02}:{int(t*FPS)%FPS:02}", font=F[9], fill=cream)
    return im


def run(args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)], check=True)


def main():
    catalog = []
    example = [
        ("opening", "展览开场", "开场 海报 展览 舞台 片头 暖色波纹", "Welcome to the tidal studies exhibition.", 10),
        ("controls", "交互演示", "功能 操作 录屏 控制 台 调整参数 试用 屏幕 screen demo", "Change the amplitude to shape the moving signal.", 12),
        ("result", "最终结果", "结果 输出 完成 作品 动态海报 片尾 结果页 final output result", "This is the final result of our experiment.", 11)]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for i, (key, name, note, sentence, seconds) in enumerate(example):
            video = work / f"{key}.mp4"
            proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                                   "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264", "-threads", "2", "-crf", "23",
                                   "-preset", "veryfast", "-pix_fmt", "yuv420p", str(video)], stdin=subprocess.PIPE)
            for n in range(seconds * FPS):
                im = scene(i, n / FPS)
                proc.stdin.write(im.tobytes())
                if n == FPS:
                    im.save(DEST / f"{key}.jpg", quality=92)
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("video encoding failed")
            speech = work / "speech.wav"
            run(["-f", "lavfi", "-i", f"flite=text='{sentence}':voice=slt", "-ar", "48000", speech])
            secs = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(speech)]))
            run(["-i", video, "-i", speech, "-f", "lavfi", "-i", f"sine=frequency={115+i*65}:duration={seconds}",
                 "-filter_complex", "[1:a]adelay=1000,volume=0.90,apad[v];[2:a]volume=0.15[e];[v][e]amix=inputs=2:normalize=0[m]",
                 "-map", "0:v:0", "-map", "[m]", "-c:v", "copy", "-c:a", "aac", "-ac", "2", "-ar", "48000", "-t", str(seconds),
                 "-movflags", "+faststart", DEST / f"{key}.mp4"])
            catalog.append({"file": f"{key}.mp4", "name": name + ".mp4", "note": note,
                            "cues": [{"start": 25, "end": round((1 + secs) * FPS), "text": sentence}]})
    (DEST / "manifest.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()

