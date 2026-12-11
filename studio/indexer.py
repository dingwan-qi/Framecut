import asyncio
import math
import tempfile
from pathlib import Path
import numpy as np
from PIL import Image
from . import providers
from .config import ASR_MODEL, DATA, FPS, LOCAL_ASR, VISION_MODEL
from .media import ff, key_frame, mono, ocr_languages, ocr_text, parse_srt, stats_audio
from .store import materialize, publish


async def describe_batches(frames, report):
    """Run at most two vision calls per asset; keep good batches on partial failure."""
    limit = asyncio.Semaphore(2)
    batches = [frames[i:i + 4] for i in range(0, len(frames), 4)]
    completed = 0

    async def run(batch):
        nonlocal completed
        async with limit:
            try:
                tags = await asyncio.to_thread(providers.describe, batch)
                result = tags, None
            except Exception as error:
                result = {}, type(error).__name__
            completed += 1
            report(65 + 25 * completed // len(batches), "理解关键帧内容")
            return result

    return await asyncio.gather(*(run(batch) for batch in batches))


def analyze(asset, report):
    info = asset["info"]
    source = materialize(asset["blob"])
    frames = info["frames"]
    warnings = []
    methods = []
    cues = asset["cues"][:]
    with tempfile.TemporaryDirectory(dir=DATA) as temp:
        work = Path(temp)
        energy = {"energy": [], "beats": [], "bpm": None}
        if info["has_audio"]:
            report(10, "分析现场声与节拍")
            energy = stats_audio(mono(source))
            methods.append("音量与节奏")
        if asset["kind"] == "music":
            return {"samples": [], **energy, "methods": methods, "warnings": []}, []
        if not cues and info["subtitle"] is not None:
            try:
                cues = parse_srt(ff(["-i", source, "-map", f"0:{info['subtitle']}", "-f", "srt", "-"]).decode(errors="replace"))
                if cues:
                    methods.append("内嵌字幕")
            except ValueError:
                warnings.append("内嵌字幕暂不可读")
        if not cues and info["has_audio"] and (LOCAL_ASR or ASR_MODEL):
            report(22, "生成带时间的语音转写")
            try:
                cues = providers.transcribe(source, info["seconds"], work)
                methods.append("语音转写")
            except Exception as err:
                warnings.append(f"转写未完成（{type(err).__name__}），可导入 SRT")
        step = max(round(1.5 * FPS), math.ceil(frames / 48))
        img_dir = work / "frames"
        img_dir.mkdir()
        report(30, "提取关键画面")
        files, positions = [], []
        for pos in range(0, frames, step):
            path = img_dir / f"{pos:08}.jpg"
            key_frame(source, pos / FPS, path, 480)
            if path.exists():
                files.append(path)
                positions.append(pos)
        if not files:
            raise ValueError("无法从这份视频解码任何画面")
        samples = []
        prev = None
        langs = ocr_languages()
        # Sample several positions even for a long screen recording.
        ocr_ids = set(np.linspace(0, len(files) - 1, min(14, len(files)), dtype=int))
        for i, p in enumerate(files):
            pos = positions[i]
            with Image.open(p) as im:
                rgb = np.asarray(im.convert("RGB").resize((16, 12)), dtype=float) / 255
                grey = np.asarray(im.convert("L").resize((9, 8)))
            h = int.from_bytes(np.packbits(grey[:, 1:] > grey[:, :-1]).tobytes(), "big")
            motion = float(np.abs(rgb - prev).mean()) if prev is not None else .08
            prev = rgb
            text = ocr_text(p, langs) if i in ocr_ids else ""
            key = f"thumbs/{asset['id']}/{i}.jpg"
            publish(key, p)
            window = energy["energy"][int(pos / FPS * 10): int((pos + step) / FPS * 10)]
            samples.append({"at": pos, "thumb": key, "ocr": text, "description": "", "hash": f"{h:016x}",
                            "motion": round(motion, 4), "contrast": round(float(rgb.std()), 4),
                            "energy": round(float(np.mean(window)), 4) if window else 0})
        methods.append("关键帧与近似画面")
        if langs:
            methods.append("OCR " + langs)
        if VISION_MODEL and files:
            ids = list(np.linspace(0, len(files) - 1, min(12, len(files)), dtype=int))
            frames_to_describe = [(int(i), files[i]) for i in ids]
            report(65, "理解关键帧内容")
            for tags, error in asyncio.run(describe_batches(frames_to_describe, report)):
                if error:
                    warnings.append(f"部分关键帧视觉分析失败（{error}），该批采用本地索引")
                for i, descr in tags.items():
                    samples[i]["description"] = descr
            if any(s["description"] for s in samples):
                methods.append("视觉模型")
    return {"samples": samples, **energy, "methods": methods, "warnings": warnings}, cues

