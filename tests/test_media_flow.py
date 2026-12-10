"""End-to-end regression for a change of picture that must preserve the original sound."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import numpy as np
from fastapi.testclient import TestClient


def ffmpeg(*args):
    return subprocess.check_output(["ffmpeg", "-v", "error", "-filter_threads", "1",
                                    "-filter_complex_threads", "1", "-y", *map(str, args)])


def make_source(path, color, frequency, length=7):
    ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=192x108:r=25:d={length}",
           "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate=48000:duration={length}",
           "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", path)


def audio(path):
    return ffmpeg("-i", path, "-map", "0:a:0", "-f", "s16le", "-")


def pixel(path, second):
    data = ffmpeg("-ss", second, "-i", path, "-frames:v", "1", "-vf", "crop=2:2:(iw-2)/2:(ih-2)/2",
                  "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    return np.frombuffer(data, np.uint8).astype(int)


class EditingFlow(unittest.TestCase):
    def test_local_picture_replacement(self):
        # Run the actual persisted jobs synchronously for a deterministic, isolated test.
        # The standalone server uses the same claim/run_job functions in its worker process.
        with tempfile.TemporaryDirectory() as tmp:
            from unittest.mock import patch
            import studio.store as store
            import studio.api as server
            import studio.indexer as indexer
            import studio.render as renderer
            import studio.worker as worker
            from contextlib import ExitStack
            work = Path(tmp)
            media = work / "media"
            media.mkdir()
            with ExitStack() as stack:
                for mod in (server, store, renderer, indexer):
                    stack.enter_context(patch.object(mod, "DATA", work))
                stack.enter_context(patch.object(store, "MEDIA", media))
                stack.enter_context(patch.object(store, "DB_URL", ""))
                stack.enter_context(patch.object(server, "TOKEN", ""))
                stack.enter_context(patch.dict(os.environ, {"STUDIO_EXTERNAL_WORKER": "1", "STUDIO_OCR": "0", "S3_BUCKET": ""}))
                import studio.planner as planner
                import studio.edit as editing
                for mod, key in [(planner, "CHAT_MODEL"), (editing, "CHAT_MODEL"), (indexer, "VISION_MODEL"),
                                 (indexer, "ASR_MODEL"), (indexer, "LOCAL_ASR")]:
                    stack.enter_context(patch.object(mod, key, ""))
                client = stack.enter_context(TestClient(server.app))
                pid = client.post("/api/projects", json={"name": "视听回归"}).json()["id"]
                base = "/api/projects/" + pid

                def post(endpoint, body):
                    response = client.post(base + endpoint, json=body)
                    response.raise_for_status()
                    return response.json()

                def finish(ticket):
                    job = worker.claim("test-worker")
                    self.assertEqual(job["id"], ticket["job"])
                    worker.run_job(job, "test-worker")
                    result = client.get(base + "/jobs/" + ticket["job"]).json()
                    self.assertEqual(result["status"], "done", result["error"])
                    return result["result"]

                def version(vid):
                    return client.get(base + "/versions/" + vid).json()

                def output(location, response):
                    remote = client.get(response["media"]["url"])
                    remote.raise_for_status()
                    location.write_bytes(remote.content)
                    return location

                aids = []
                for name, color, freq in [("开场", "red", 330), ("结果页", "blue", 570)]:
                    f = work / (name + ".mp4")
                    make_source(f, color, freq)
                    with f.open("rb") as src:
                        res = client.post(base + "/assets", files={"file": (f.name, src, "video/mp4")}, data={"note": name})
                    res.raise_for_status()
                    ticket = res.json()
                    aids.append(ticket["asset"])
                    finish(ticket)
                bad = client.post(base + "/assets", files={"file": ("a.mp4", b"broken")})
                self.assertEqual(bad.status_code, 422)
                srt = "1\n00:00:01,000 --> 00:00:04,000\nFirst statement.\n"
                self.assertEqual(client.patch(base + "/assets/" + aids[0], json={"note": "开场", "srt": srt}).status_code, 200)
                opts = {"seconds": 12, "scene": "demo", "aspect": "9:16", "music": "none", "captions": True}
                first = finish(post("/plan", opts))
                orig = output(work / "before.mp4", first)
                base_id = first["version"]
                plan = version(base_id)["timeline"]
                self.assertEqual(sum(c["frames"] for c in plan["clips"]), 300)
                self.assertEqual(len(plan["clips"]), 2)
                self.assertEqual(client.post(base + "/render", json={"version": base_id, "profile": "export"}).status_code, 409)
                self.assertEqual(post("/accept", {"version": base_id, "revision": 0})["revision"], 1)

                edit = {"version": base_id, "instruction": "把第 2 到 6 秒换成结果页，原来的解说留着",
                        "candidate": {"asset": aids[1], "start": 0}}
                after = finish(post("/edit", edit))
                vid = after["version"]
                self.assertEqual(after["media"]["range"], [0, 200])
                self.assertEqual(version(vid)["timeline"]["subtitles"][aids[0]], plan["subtitles"][aids[0]])
                newer = output(work / "after.mp4", finish(post("/render", {"version": vid, "profile": "preview"})))
                self.assertEqual(audio(orig), audio(newer), "The AAC decode must preserve every PCM sample")
                for t in (1, 7, 10):
                    self.assertLess(np.max(np.abs(pixel(orig, t) - pixel(newer, t))), 5)
                self.assertGreater(np.max(np.abs(pixel(orig, 3) - pixel(newer, 3))), 90)
                self.assertEqual(post("/accept", {"version": vid, "revision": 1})["revision"], 2)
                export = post("/render", {"version": vid, "profile": "export"})
                final = finish(export)
                dest = output(work / "final.mp4", final)
                streams = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(dest)]))["streams"]
                self.assertEqual((streams[0]["width"], streams[0]["height"], streams[0]["nb_frames"]), (1080, 1920, "300"))
                self.assertEqual(streams[1]["codec_name"], "aac")
                download = client.get(base + "/jobs/" + export["job"] + "/download")
                self.assertIn("attachment", download.headers["content-disposition"])
                again = finish(post("/render", {"version": vid, "profile": "export"}))["media"]
                self.assertEqual(again["reused"], again["segments"])
                self.assertEqual(client.post(base + "/restore", json={"version": base_id, "revision": 1}).status_code, 409)
                self.assertEqual(post("/restore", {"version": base_id, "revision": 2})["head"], base_id)

                # Cross an existing cut and resolve an explicitly short replacement.
                cut = {"version": base_id, "instruction": "第 4 到 9 秒换成结果页，保留解说",
                       "candidate": {"asset": aids[1], "start": 150}}
                prompt = finish(post("/edit", cut))
                self.assertTrue(prompt["needs_length"])
                self.assertEqual((prompt["available"], prompt["needed"]), (1, 5))
                kept = finish(post("/edit", {**cut, "short_policy": "keep_tail"}))
                kept_full = output(work / "kept.mp4", finish(post("/render", {"version": kept["version"], "profile": "preview"})))
                self.assertEqual(audio(orig), audio(kept_full))
                shortened = finish(post("/edit", {**cut, "short_policy": "shorten"}))
                self.assertEqual(sum(c["frames"] for c in version(shortened["version"])["timeline"]["clips"]), 200)
                lacking = finish(post("/edit", {"version": base_id, "instruction": "把第 1 到 3 秒换成北极熊潜水"}))
                self.assertTrue(lacking["needs_choice"])
                self.assertGreater(len(lacking["choices"]), 0)
                self.assertEqual(version(base_id)["timeline"], plan)


if __name__ == "__main__":
    unittest.main()
