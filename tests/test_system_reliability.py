"""Run the important API, Worker, and rendered-media paths against an isolated store."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from test_media_flow import ffmpeg, make_source


# Pause at a real stage boundary so the parent can interrupt a job deterministically.
# The unpaused process runs the actual Worker entry point.
PAUSING_WORKER = """
import sys
from studio import worker

pause_at = sys.argv[1]
execute = worker.execute

def pause_during_job(job, report):
    def wrapped_report(percent, stage):
        report(percent, stage)
        if stage.startswith(pause_at):
            print("paused", flush=True)
            worker.threading.Event().wait()
    return execute(job, wrapped_report)

worker.execute = pause_during_job
worker.main()
"""


class UnavailableModel(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(503)
        self.end_headers()

    def log_message(self, *_):
        pass


class SystemReliability(unittest.TestCase):
    def setUp(self):
        from studio import api, edit, indexer, planner, providers, render, store, worker

        self.stack = self.enterContext(ExitStack())
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="framecut-test-")))
        media = self.root / "media"
        media.mkdir()
        isolation = {
            "STUDIO_DATA": str(self.root), "DATABASE_URL": "", "S3_BUCKET": "",
            "STUDIO_ACCESS_TOKEN": "", "STUDIO_EXTERNAL_WORKER": "1", "STUDIO_OCR": "0",
            "CHAT_MODEL": "", "VISION_MODEL": "", "ASR_MODEL": "", "LOCAL_ASR_MODEL": "",
            "MODEL_API_KEY": "", "MODEL_BASE_URL": "http://127.0.0.1:1", "MODEL_TRUST_ENV": "0",
        }
        self.env = {**os.environ, **isolation}
        self.stack.enter_context(patch.dict(os.environ, isolation))
        for mod in (api, indexer, render, store):
            self.stack.enter_context(patch.object(mod, "DATA", self.root))
        for mod, key, value in (
            (api, "TOKEN", ""), (store, "DB_URL", ""), (store, "MEDIA", media),
            (planner, "CHAT_MODEL", ""), (edit, "CHAT_MODEL", ""), (indexer, "VISION_MODEL", ""),
            (indexer, "ASR_MODEL", ""), (indexer, "LOCAL_ASR", ""),
        ):
            self.stack.enter_context(patch.object(mod, key, value))
        self.client = self.stack.enter_context(TestClient(api.app))
        self.planner, self.providers, self.store, self.worker = planner, providers, store, worker
        project = self.client.post("/api/projects", json={"name": "验收测试"}).raise_for_status().json()
        self.pid = project["id"]
        self.base = f"/api/projects/{self.pid}"

    def upload(self, name, color, frequency):
        path = self.root / (name + ".mp4")
        make_source(path, color, frequency, 4)
        with path.open("rb") as file:
            response = self.client.post(self.base + "/assets", files={"file": (path.name, file, "video/mp4")},
                                        data={"note": name})
        return response.raise_for_status().json()

    def plan(self, goal, seconds=3):
        response = self.client.post(self.base + "/plan", json={
            "seconds": seconds, "goal": goal, "aspect": "16:9", "music": "none", "captions": False,
        })
        return response.raise_for_status().json()["job"]

    def run_inline(self, jid):
        job = self.worker.claim("inline-test")
        self.assertEqual(job["id"], jid)
        self.worker.run_job(job, "inline-test")
        row = self.job(jid)
        self.assertEqual(row["status"], "done", row["error"])
        return row["result"]

    def job(self, jid):
        with self.store.session() as db:
            return db.one("SELECT * FROM jobs WHERE id=?", (jid,))

    def wait_for(self, condition, message, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(.05)
        self.fail(message)

    def start_worker(self, name, pause_at=None):
        log = self.root / (name + ".log")
        cmd = [sys.executable, "-X", "utf8"]
        cmd += ["-c", PAUSING_WORKER, pause_at] if pause_at else ["-m", "studio.worker"]
        with log.open("wb") as stream:
            process = subprocess.Popen(cmd, cwd=Path(__file__).resolve().parents[1], env=self.env,
                                       stdout=stream, stderr=subprocess.STDOUT)
        self.stack.callback(self.stop_worker, process)
        if pause_at:
            self.wait_for(lambda: "paused" in log.read_text(encoding="utf8", errors="replace"),
                          f"Worker did not reach {pause_at}")
        return process

    @staticmethod
    def stop_worker(process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    def fail_over(self, jid, stage):
        original = self.start_worker("before-" + jid, stage)
        before = self.job(jid)
        self.assertEqual(before["status"], "running")
        self.assertTrue(before["stage"].startswith(stage))
        standby = self.start_worker("after-" + jid)
        # A probe job proves the standby has polled without taking the fresh lease.
        with self.store.session(True) as db:
            probe = self.store.enqueue(db, self.pid, "test-probe", {})
        self.wait_for(lambda: self.job(probe)["status"] == "failed", "Standby did not poll")
        self.assertEqual(self.job(jid)["owner"], before["owner"])
        self.stop_worker(original)
        # Simulate 90 seconds elapsing without adding 90 seconds to the suite.
        with self.store.session(True) as db:
            db.sql("UPDATE jobs SET heartbeat=? WHERE id=?", (time.time() - 91, jid))
        self.wait_for(lambda: self.job(jid)["status"] in ("done", "failed"), "Job was not recovered")
        recovered = self.job(jid)
        self.assertEqual(recovered["status"], "done", recovered["error"])
        self.assertEqual(recovered["owner"], self.job(probe)["owner"])
        self.assertNotEqual(recovered["owner"], before["owner"])
        self.stop_worker(standby)
        return recovered["result"]

    def test_worker_recovers_crashed_index_and_preview_render(self):
        upload = self.upload("开场", "red", 330)
        indexed = self.fail_over(upload["job"], "提取关键画面")
        self.assertEqual(indexed["asset"], upload["asset"])
        detail = self.client.get(self.base).raise_for_status().json()
        self.assertEqual(detail["assets"][0]["status"], "ready")
        self.assertGreater(detail["assets"][0]["samples"], 0)

        jid = self.plan("0–3秒开场")
        result = self.fail_over(jid, "封装 MP4")
        detail = self.client.get(self.base).raise_for_status().json()
        self.assertEqual([version["id"] for version in detail["versions"]], [jid])
        self.assertEqual(result["version"], jid)
        preview = self.client.get(result["media"]["url"]).raise_for_status()
        output = self.root / "recovered.mp4"
        output.write_bytes(preview.content)
        from studio.media import probe
        self.assertEqual(probe(output)["frames"], 75)
        self.assertEqual(result["media"]["reused"], result["media"]["segments"])

    def test_fractional_cuts_survive_real_model_http_failure_and_mp4_render(self):
        sources = [("红色开场", "red", 330), ("蓝色演示", "blue", 440), ("绿色结尾", "lime", 550)]
        ids = []
        for name, color, frequency in sources:
            upload = self.upload(name, color, frequency)
            self.run_inline(upload["job"])
            ids.append(upload["asset"])

        with ThreadingHTTPServer(("127.0.0.1", 0), UnavailableModel) as model:
            model.requests = []
            thread = threading.Thread(target=model.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(self.planner, "CHAT_MODEL", "fixture"), \
                     patch.object(self.providers, "CHAT_MODEL", "fixture"), \
                     patch.object(self.providers, "API_KEY", ""), \
                     patch.object(self.providers, "BASE_URL", f"http://127.0.0.1:{model.server_port}"):
                    result = self.run_inline(self.plan("0–1.36秒红色开场，1.36–2.48秒蓝色演示，2.48–4秒绿色结尾", 4))
            finally:
                model.shutdown()
                thread.join(timeout=5)
        self.assertEqual(len(model.requests), 1)
        version = self.client.get(self.base + "/versions/" + result["version"]).raise_for_status().json()
        timeline = version["timeline"]
        self.assertEqual([clip["video"] for clip in timeline["clips"]], ids)
        self.assertEqual([clip["frames"] for clip in timeline["clips"]], [34, 28, 38])
        self.assertTrue(any("已使用本地规划" in text for text in timeline["warnings"]))
        output = self.root / "preview.mp4"
        output.write_bytes(self.client.get(result["media"]["url"]).raise_for_status().content)
        raw = ffmpeg("-i", output, "-map", "0:v:0", "-vf", "crop=2:2:(iw-2)/2:(ih-2)/2",
                     "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
        pixels = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 4, 3).mean(axis=1)
        self.assertEqual(len(pixels), 100)
        # The center pixel is red through frame 33, blue through 61, then green.
        self.assertEqual(pixels.argmax(axis=1).tolist(), [0] * 34 + [2] * 28 + [1] * 38)

    def test_only_one_of_two_concurrent_drafts_can_be_accepted(self):
        upload = self.upload("开场", "red", 330)
        self.run_inline(upload["job"])
        drafts = [self.run_inline(self.plan("0–3秒开场"))["version"] for _ in range(2)]
        barrier = threading.Barrier(2, timeout=5)

        def accept(version):
            barrier.wait()
            return self.client.post(self.base + "/accept", json={"version": version, "revision": 0})

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(accept, drafts))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        winner = next(response.json()["head"] for response in responses if response.is_success)
        details = self.client.get(self.base).raise_for_status().json()
        self.assertEqual(details["project"]["revision"], 1)
        self.assertEqual(details["project"]["head"], winner)
        self.assertEqual([v["id"] for v in details["versions"] if v["accepted"]], [winner])

    def test_unmatched_plan_waits_for_confirmation_before_rendering(self):
        upload = self.upload("红色开场", "red", 330)
        self.run_inline(upload["job"])
        confirm = lambda jid: self.client.post(self.base + f"/plan/{jid}/confirm")
        jid = self.plan("0–1秒红色开场，1–3秒北极熊潜水")
        self.assertEqual(confirm(jid).status_code, 409)
        with patch.object(self.worker, "render", side_effect=AssertionError("Rendered before confirmation")):
            self.run_inline(jid)
            untimed = self.plan("展示北极熊潜水")
            self.run_inline(untimed)
        pending = self.client.get(self.base + "/jobs/" + jid).raise_for_status().json()
        self.assertEqual(pending["stage"], "等待确认素材")
        self.assertEqual(pending["result"], {"needs_plan_confirmation": True, "unmatched": [
            {"start": 25, "end": 75, "query": "北极熊潜水", "sources": ["红色开场.mp4"]},
        ]})
        self.assertTrue(self.job(untimed)["result"]["needs_plan_confirmation"])
        details = self.client.get(self.base).raise_for_status().json()
        self.assertEqual(details["versions"], [])
        self.assertEqual(list((self.root / "media" / "renders").rglob("*.mp4")), [])
        proposal = self.job(jid)["result"]["proposal"]
        for _ in range(2):
            self.assertEqual(confirm(jid).raise_for_status().json()["job"], jid)
        with patch.object(self.worker, "plan", side_effect=AssertionError("Replanned the approved timeline")):
            result = self.run_inline(jid)
        self.assertEqual(result["version"], jid)
        self.assertEqual(result["media"]["frames"], 75)
        self.assertTrue(self.client.get(result["media"]["url"]).is_success)
        version = self.client.get(self.base + "/versions/" + jid).raise_for_status().json()
        self.assertEqual(version["timeline"], proposal)
        self.assertEqual(confirm(jid).raise_for_status().json()["job"], jid)
        self.assertEqual(self.job(jid)["status"], "done")

    def test_retried_plan_and_export_reuse_queued_and_completed_jobs(self):
        upload = self.upload("开场", "red", 330)
        self.run_inline(upload["job"])

        def request(route, body, key=None):
            headers = {"Idempotency-Key": key} if key else {}
            return self.client.post(self.base + route, json=body, headers=headers)

        def concurrent_replay(route, body, key):
            barrier = threading.Barrier(2, timeout=5)

            def send():
                barrier.wait()
                return request(route, body, key).raise_for_status().json()["job"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                first, second = [future.result() for future in (pool.submit(send), pool.submit(send))]
            self.assertEqual(first, second)
            return first

        body = {"seconds": 2, "goal": "0–2秒开场", "music": "none", "aspect": "16:9"}
        draft = concurrent_replay("/plan", body, "plan-key")
        self.run_inline(draft)
        self.client.post(self.base + "/accept", json={"version": draft, "revision": 0}).raise_for_status()
        self.assertEqual(request("/plan", body, "plan-key").raise_for_status().json()["job"], draft)
        changed = request("/plan", {**body, "seconds": 3}, "plan-key")
        self.assertEqual(changed.status_code, 409)

        export = {"version": draft, "profile": "export"}
        # Reuse the same key on a different endpoint to verify per-operation scoping.
        export_id = concurrent_replay("/render", export, "plan-key")
        self.assertNotEqual(draft, export_id)
        self.run_inline(export_id)
        self.assertEqual(request("/render", export, "plan-key").raise_for_status().json()["job"], export_id)
        self.assertEqual(request("/render", {**export, "profile": "preview"}, "plan-key").status_code, 409)
        download = self.client.get(self.base + f"/jobs/{export_id}/download").raise_for_status()
        self.assertIn("attachment", download.headers["content-disposition"])
        detail = self.client.get(self.base).raise_for_status().json()
        self.assertEqual({job["id"] for job in detail["jobs"] if job["kind"] in ("plan", "render")},
                         {draft, export_id})
        fresh = request("/plan", body, "another-plan-key").raise_for_status().json()["job"]
        self.assertNotEqual(fresh, draft)
