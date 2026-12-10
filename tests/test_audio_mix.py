"""Verify that music beat alignment and original audio can coexist on one timeline."""
import unittest
from unittest.mock import patch

import numpy as np

from studio import planner
from studio.config import RATE
from studio.media import stats_audio
from studio.render import soundtrack


class MusicAndDialogue(unittest.TestCase):
    def test_detect_beats_and_duck_only_the_bed(self):
        signal = np.zeros(8000 * 8, dtype=np.float32)
        tick = .8 * np.sin(2*np.pi*900*np.arange(320)/8000) * np.linspace(1, 0, 320)
        for pos in range(4000, len(signal)-320, 4000):
            signal[pos:pos+320] = tick
        rhythm = stats_audio(signal)
        self.assertEqual(rhythm["bpm"], 120)
        music = {"id":"music", "kind":"music", "status":"ready", "info":{"frames":200}, "analysis":rhythm}
        self.assertIn(100, planner.beat_grid("music", {"music":music}, 200))
        a = {"id":"source", "kind":"video", "status":"ready", "name":"夏夜",
             "note":"", "cues":[], "info":{"frames":203, "has_audio":True}, "analysis":{"samples":[]}}
        with patch.object(planner,"CHAT_MODEL",""):
            tl = planner.plan({"source":a,"music":music},planner.settings({"seconds":8,"scene":"vlog","music":"music"}))
        self.assertEqual(tl["clips"][0]["frames"],100)
        self.assertEqual(tl["clips"][0]["audio"],"source")

        # An identical bed is quieter during speech, and .music_level=0 mutes just that bed.
        tl["music"]="pulse"
        signal_stereo = np.zeros((RATE*8,2), dtype=np.float32)
        bed = soundtrack(tl, {}, signal_stereo)
        signal_stereo[RATE:4*RATE] = .12
        mixed = soundtrack(tl, {}, signal_stereo)
        region = slice(RATE*2, RATE*3)
        foreground = signal_stereo[region]
        self.assertLess(np.std(mixed[region]-foreground), .3*np.std(bed[region]))
        tl["clips"][-1]["music_level"] = 0
        quiet = soundtrack(tl, {}, signal_stereo)
        self.assertTrue(np.array_equal(quiet[5*RATE:], signal_stereo[5*RATE:]))
