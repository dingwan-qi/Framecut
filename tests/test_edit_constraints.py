"""Check frame-level boundaries that an API render alone does not expose."""
import unittest
from unittest.mock import patch

from studio import edit, planner


def asset(aid, name, seconds=12):
    return {"id": aid, "name": name, "note": name, "kind": "video", "status": "ready",
            "info": {"frames": seconds * 25, "has_audio": True}, "analysis": {"samples": []}, "cues": []}


class TimelineConstraints(unittest.TestCase):
    def setUp(self):
        self.library = {a["id"]: a for a in (
            asset("first", "展览开场 opening"), asset("demo", "交互操作 controls"),
            asset("end", "最终结果页 final result"))}

    def test_requested_ending_and_duration(self):
        settings = planner.settings({"scene": "demo", "seconds": 16, "music": "none",
                                   "goal": "从开场切到交互演示，最后结果页至少停留三秒"})
        with patch.object(planner, "CHAT_MODEL", ""):
            tl = planner.plan(self.library, settings)
        planner.validate(tl, self.library)
        self.assertEqual([s["video"] for s in tl["clips"]], ["first", "demo", "end"])
        self.assertEqual(planner.duration(tl), 400)
        self.assertGreaterEqual(tl["clips"][-1]["frames"], 75)

    def test_explicit_ranges_keep_both_boundaries_and_bind_content(self):
        with patch.object(planner, "CHAT_MODEL", ""):
            for goal, expected in [
                ("0-6秒展览开场，7-12秒交互操作，13-18秒最终结果页",
                 [(0, 150, "first"), (175, 300, "demo"), (325, 450, "end")]),
                ("第零到二秒展览开场，2.0–10.4秒交互操作，10.4至18秒最终结果页",
                 [(0, 50, "first"), (50, 260, "demo"), (260, 450, "end")]),
            ]:
                with self.subTest(goal=goal):
                    tl = planner.plan(self.library, planner.settings({
                        "seconds": 18, "music": "pulse", "goal": goal,
                    }))
                    planner.validate(tl, self.library)
                    at = 0
                    actual = []
                    for c in tl["clips"]:
                        end = at + c["frames"]
                        if c["label"] != "自动补齐":
                            actual.append((at, end, c["video"]))
                        at = end
                    self.assertEqual(actual, expected)
                    self.assertEqual(at, 450)

    def test_invalid_explicit_ranges_fail_before_planning(self):
        for goal in ("0-8秒开场，7-12秒演示", "0-19秒展览开场", "8到6秒开场", "-2到6秒开场"):
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                planner.settings({"seconds": 18, "goal": goal})

    def test_only_the_unmatched_tail_of_a_timed_section_needs_confirmation(self):
        videos = {a["id"]: a for a in (asset("first", "北极熊潜水", 1), asset("other", "红色开场", 3))}
        settings = planner.settings({"seconds": 3, "goal": "0–3秒北极熊潜水", "music": "none"})
        with patch.object(planner, "CHAT_MODEL", ""):
            timeline = planner.plan(videos, settings)
        self.assertEqual(timeline["unmatched"], [{"start": 25, "end": 75, "query": "北极熊潜水"}])

    def test_local_and_global_music(self):
        clips = [planner.clip(a, 0, 100, a["name"]) for a in self.library.values()]
        tl = {"clips": clips, "music": "pulse", "gain": .22, "warnings": [], "aspect": "9:16"}
        with patch.object(edit, "CHAT_MODEL", ""):
            result = edit.change(tl, self.library, {"instruction": "把第 2 到 6 秒的配乐关掉"})
            global_result = edit.change(tl, self.library, {"instruction": "把整片配乐调低", "clip": clips[1]["id"]})
        segments = result["timeline"]["clips"]
        self.assertEqual([c.get("music_level", 1) for c in segments], [1, 0, 0, 1, 1])
        self.assertEqual(sum(c["frames"] for c in segments if c.get("music_level", 1) == 0), 100)
        self.assertEqual(result["timeline"]["gain"], .22)
        self.assertEqual(global_result["scope"], [0, 300])
        self.assertAlmostEqual(global_result["timeline"]["gain"], .121)
        self.assertEqual(tl["gain"], .22)

    def test_short_material_and_no_invented_footage(self):
        one = asset("one", "素材", 3)
        with patch.object(planner, "CHAT_MODEL", ""):
            tl = planner.plan({"one": one}, planner.settings({"scene": "vlog", "seconds": 45}))
        self.assertEqual(planner.duration(tl), 75)
        self.assertTrue(tl["warnings"])
        planner.validate(tl, {"one": one})
