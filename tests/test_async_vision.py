import asyncio
import threading
import unittest
from unittest.mock import patch

from studio.indexer import describe_batches


class AsyncVisionTests(unittest.TestCase):
    def test_two_concurrent_batches_and_partial_failure(self):
        barrier = threading.Barrier(2, timeout=3)
        lock = threading.Lock()
        active = peak = 0

        def describe(batch):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if batch[0][0] < 8:
                    barrier.wait()
                if batch[0][0] == 4:
                    raise ValueError("unavailable")
                return {i: str(i) for i, _ in batch}
            finally:
                with lock:
                    active -= 1

        progress = []
        with patch("studio.indexer.providers.describe", side_effect=describe):
            out = asyncio.run(describe_batches([(i, None) for i in range(12)],
                                               lambda value, _: progress.append(value)))
        self.assertEqual(peak, 2)
        self.assertEqual(out[1], ({}, "ValueError"))
        self.assertEqual(out[2][0][11], "11")
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], 90)
