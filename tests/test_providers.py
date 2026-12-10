"""Exercise the provider wire format against a local HTTP fixture, using no API key or quota."""
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from studio import providers


class Fixture(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.calls.append((self.path, self.headers.get("Authorization"), raw))
        if self.path.endswith("/audio/transcriptions"):
            response = {"segments": [{"start": 1, "end": 3, "text": "local fixture"}]}
        else:
            messages = json.loads(raw)["messages"]
            if isinstance(messages[1]["content"], list):
                value = {"frames": [{"id": 0, "description": "展览海报"}, {"id": 28, "description": "无效帧"}]}
            elif "order" in messages[0]["content"]:
                value = {"order": [1, 1, 87, 0]}
            else:
                value = {"op": "replace", "query": "结果页", "range": [2, 4], "keep_audio": True}
            response = {"choices": [{"message": {"content": json.dumps(value)}}]}
        body = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ProviderProtocol(unittest.TestCase):
    def test_timed_candidates_are_scoped_to_the_requested_segment(self):
        segments = [{"start": 0, "end": 150, "query": "倒豆"},
                    {"start": 175, "end": 300, "query": "冲咖啡"}]
        candidate = {"video": "a", "name": "素材.mp4", "start": 100, "end": 250, "text": "动作"}
        response = {"segments": [{"id": 0, "order": [9, False, 0, 0]},
                                 {"id": 1, "order": [1, 0]}, {"id": 9, "order": [0]}]}
        with patch.object(providers, "chat", return_value=response) as mocked:
            orders = providers.order_timed_windows(segments, [[candidate], [candidate]])
        self.assertEqual(orders, {0: [0], 1: [0]})
        request = json.loads(mocked.call_args.args[2])
        self.assertEqual([(row["start"], row["end"], row["query"]) for row in request],
                         [(0, 6, "倒豆"), (7, 12, "冲咖啡")])
        self.assertEqual(request[0]["candidates"][0]["in"], 4)

    def test_visual_text_and_timestamped_audio(self):
        root = Path(__file__).resolve().parents[1] / "studio" / "demo"
        Fixture.calls = []
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as mock, ExitStack() as stack:
            thread = threading.Thread(target=mock.serve_forever, daemon=True)
            thread.start()
            stack.callback(mock.shutdown)
            values = {"BASE_URL": f"http://127.0.0.1:{mock.server_port}/v1", "API_KEY": "local-test-only",
                    "VISION_MODEL": "vision", "CHAT_MODEL": "text", "ASR_MODEL": "speech", "LOCAL_ASR": ""}
            for key, value in values.items():
                stack.enter_context(patch.object(providers, key, value))
            self.assertEqual(providers.describe([(0, root / "opening.jpg")]), {0: "展览海报"})
            self.assertEqual(providers.order_windows("demo", "demo", [{"text": "A"}, {"text": "B"}]), [1, 0])
            self.assertEqual(providers.interpret("换成结果页", [])["range"], [2, 4])
            with tempfile.TemporaryDirectory() as tmp:
                cues = providers.transcribe(root / "opening.mp4", 10, Path(tmp))
            self.assertEqual(cues, [{"start": 25, "end": 75, "text": "local fixture"}])
        self.assertEqual(len(Fixture.calls), 4)
        self.assertTrue(all(auth == "Bearer local-test-only" for _, auth, _ in Fixture.calls))
        self.assertIn(b"data:image/jpeg;base64,", Fixture.calls[0][2])
        self.assertIn(b"verbose_json", Fixture.calls[-1][2])
        self.assertIn(b"audio/mpeg", Fixture.calls[-1][2])
