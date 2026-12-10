"""Opt-in visual planning evaluation using configured model endpoints and local media."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import statistics
import tempfile
import threading
from time import perf_counter
from unittest.mock import patch

from studio import indexer, planner, providers, store
from studio.config import FPS
from studio.media import digest_file, ff, probe

HERE = Path(__file__).resolve().parent
COFFEE = "f7019bf46c1c415aa0a7880b6a0b0171"
SCREEN = "5a5c6a698c174b3e9c2e39cb6166adb9"


def inputs(work, coffee_only=False):
    with store.session() as db:
        coffee = db.rows("SELECT * FROM assets WHERE pid=? AND kind='video' ORDER BY name", (COFFEE,))
        screen = db.rows("SELECT * FROM assets WHERE pid=? AND kind='video' ORDER BY name", (SCREEN,))
    groups = {"coffee": {}} if coffee_only else {"coffee": {}, "screen": {}}
    sources = {}
    selected = [*zip(["coffee"] * 3, ("beans", "pour", "cup"), coffee)]
    if not coffee_only:
        selected.extend(zip(["screen"] * 2, ("home", "settings"), screen[1:3]))
    for pool, name, row in selected:
        source = store.MEDIA / row["blob"]
        if pool == "screen":
            cropped = work / f"{name}.mp4"
            lead_in = ["-ss", "1.52"] if name == "home" else []
            trim = ["-t", "11.52"] if name == "settings" else []
            # Remove desktop, chat history, window chrome, and the final account page.
            crop = "crop=trunc(iw*0.44/2)*2:trunc(ih*0.58/2)*2:trunc(iw*0.33/2)*2:trunc(ih*0.23/2)*2,setsar=1"
            ff([*lead_in, "-i", source, *trim, "-map", "0:v:0", "-an", "-map_metadata", "-1",
                "-vf", crop, "-c:v", "libx264", "-threads", "2", "-pix_fmt", "yuv420p", cropped])
            source = cropped
        sources[name] = source
        groups[pool][name] = {**row, "id": name, "blob": name, "name": f"{len(sources):02}.mp4",
                              "note": "", "cues": [], "info": probe(source)}
    if [len(group) for group in groups.values()] != ([3] if coffee_only else [3, 2]):
        raise RuntimeError("Expected three coffee clips and, when enabled, two screen recordings")
    return groups, sources


def timed_index(groups, sources, work, model, workers):
    groups = deepcopy(groups)
    assets = [a for pool in groups.values() for a in pool.values()]

    def analyze(asset):
        start = perf_counter()
        analysis, cues = indexer.analyze(asset, lambda *_: None)
        asset.update(analysis=analysis, cues=cues)
        descriptions = sum(bool(sample["description"]) for sample in analysis["samples"])
        result = {"source": asset["id"], "seconds": perf_counter() - start, "descriptions": descriptions,
                  "methods": analysis["methods"], "warnings": analysis["warnings"]}
        print("index", "vision" if model else "local", result, flush=True)
        return result

    with patch.multiple(indexer, DATA=work, VISION_MODEL=model, ASR_MODEL="", LOCAL_ASR="",
                        materialize=sources.__getitem__, publish=lambda *_: None):
        start = perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(analyze, assets))
        wall = perf_counter() - start
    return groups, {"wall_seconds": wall, "seconds_per_asset": statistics.median(r["seconds"] for r in rows),
                    "rows": rows}


def reuse_vision(local, original):
    groups = deepcopy(local)
    rows = []
    for pool, assets in groups.items():
        for name, asset in assets.items():
            descriptions = {s["at"]: s["description"] for s in original[pool][name]["analysis"]["samples"]
                            if s.get("description")}
            hits = 0
            for sample in asset["analysis"]["samples"]:
                if sample["at"] in descriptions:
                    sample["description"] = descriptions[sample["at"]]
                    hits += 1
            if not hits or hits != len(descriptions):
                raise RuntimeError(f"Missing or misaligned visual index for {name}")
            rows.append({"source": name, "descriptions": hits})
    return groups, {"source": "historical Framecut visual descriptions", "wall_seconds": None, "rows": rows}


def run_cases(cases, groups, model, workers, mode):
    counter = threading.Lock()
    calls = {"ok": 0, "failed": 0}
    original = providers.order_timed_windows

    def track(*args):
        try:
            data = original(*args)
        except Exception:
            with counter:
                calls["failed"] += 1
            raise
        with counter:
            calls["ok"] += 1
        return data

    def evaluate(case):
        seconds = case.get("seconds", 2)
        target = round(seconds * FPS)
        goal = f"0–{seconds:g}秒：{case['query']}"
        options = planner.settings({"seconds": seconds, "goal": goal, "music": "none", "captions": False})
        assets = groups[case["pool"]]
        start = perf_counter()
        timeline = planner.plan(assets, options)
        elapsed = perf_counter() - start
        planner.validate(timeline, assets)
        assert planner.duration(timeline) == target
        ranges = [(key, round(a * FPS), round(b * FPS)) for key, a, b in case["accept"]]
        hit_frames = 0
        for clip in timeline["clips"]:
            for pos in range(clip["vin"], clip["vin"] + clip["frames"]):
                hit_frames += any(key == clip["video"] and lo <= pos < hi for key, lo, hi in ranges)
        row = {"id": case["id"], "pool": case["pool"], "present": bool(ranges),
               "hit": hit_frames >= 0.75 * target, "match_fraction": hit_frames / target,
               "held": bool(timeline["unmatched"]), "milliseconds": elapsed * 1000,
               "clips": [{k: c[k] for k in ("video", "vin", "frames")} for c in timeline["clips"]],
               "warnings": timeline["warnings"]}
        print(mode, row["id"], f"{row['milliseconds']:.1f}ms", "hold" if row["held"] else "pass",
              "match" if row["hit"] else "miss", flush=True)
        return row

    with patch.object(planner, "CHAT_MODEL", model), patch.object(providers, "order_timed_windows", track):
        start = perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            rows = list(pool.map(evaluate, cases))
        wall = perf_counter() - start
    return {"rows": rows, "summary": summarize(rows), "wall_seconds": wall, "model_calls": calls}


def summarize(rows):
    present = [r for r in rows if r["present"]]
    absent = [r for r in rows if not r["present"]]
    latencies = sorted(r["milliseconds"] for r in rows)
    return {"positive_cases": len(present), "negative_cases": len(absent),
            "matches_before_review": sum(r["hit"] for r in present),
            "correct_released": sum(r["hit"] and not r["held"] for r in present),
            "missing_detected": sum(r["held"] for r in absent),
            "positive_held": sum(r["held"] for r in present),
            "median_ms": statistics.median(latencies), "p95_ms": statistics.quantiles(latencies, n=100, method="inclusive")[94]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--local-only", action="store_true", help="Run only the model-free baseline")
    parser.add_argument("--cached-vision", action="store_true",
                        help="Compare only coffee clips, reusing their previously generated visual descriptions")
    parser.add_argument("--chat-model", default=providers.CHAT_MODEL,
                        help="Override the configured ranking model for this run only")
    parser.add_argument("--output", type=Path, default=HERE / "output" / "results.json")
    args = parser.parse_args()
    if not args.local_only and not (args.chat_model and (args.cached_vision or indexer.VISION_MODEL)):
        parser.error("Configure VISION_MODEL and CHAT_MODEL for the full evaluation")
    case_path = HERE / "cases.json"
    cases_bytes = case_path.read_bytes()
    cases = json.loads(cases_bytes)
    if args.cached_vision:
        cases = [case for case in cases if case["pool"] == "coffee"]
    output = {"cases_sha256": hashlib.sha256(cases_bytes).hexdigest(), "fps": FPS,
              "workers": args.workers, "modes": {}, "indexing": {}, "chat_model": args.chat_model,
              "case_ids": [case["id"] for case in cases]}
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf8")

    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        work = Path(temp)
        groups, sources = inputs(work, args.cached_vision)
        output["source_sha256"] = {name: digest_file(path) for name, path in sources.items()}
        # Score local modes serially for low-overhead per-request timing.
        local, output["indexing"]["local"] = timed_index(groups, sources, work, "", args.workers)
        output["modes"]["local"] = run_cases(cases, local, "", 1, "local")
        save()
        if not args.local_only:
            if args.cached_vision:
                vision, output["indexing"]["vision"] = reuse_vision(local, groups)
            else:
                vision, output["indexing"]["vision"] = timed_index(groups, sources, work, indexer.VISION_MODEL, args.workers)
            save()
            if any(not r["descriptions"] or r.get("warnings") for r in output["indexing"]["vision"]["rows"]):
                raise RuntimeError("Incomplete vision index. See per-file observations in output.")
            output["modes"]["vision"] = run_cases(cases, vision, "", 1, "vision")
            save()
            with patch.object(providers, "CHAT_MODEL", args.chat_model):
                output["modes"]["rerank"] = run_cases(cases, vision, args.chat_model, args.workers, "rerank")
            save()
            if output["modes"]["rerank"]["model_calls"] != {"ok": len(cases), "failed": 0}:
                raise RuntimeError("Some reranking calls fell back. See per-case warnings in output.")
    for mode, result in output["modes"].items():
        print(mode, result["summary"])


if __name__ == "__main__":
    main()
