"""Exercise offline backpressure, encoder failures and exact RGB stats in export env."""

import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path

import av
import numpy as np

from lerobot_streaming import OfflineStreamingEncoder, RGBStats


class StreamingTests(unittest.TestCase):
    def test_queue_backpressure_does_not_drop(self):
        enc = OfflineStreamingEncoder()
        enc._episode_active = True
        q = queue.Queue(maxsize=1)
        q.put("occupied")
        received = []

        def consume():
            time.sleep(0.25)
            received.append(q.get())
            received.append(q.get())

        worker = threading.Thread(target=consume)
        worker.error = None
        enc._threads = {"head": worker}
        enc._frame_queues = {"head": q}
        enc.submitted = {"head": 0}
        enc.wait_seconds = {"head": 0.0}
        worker.start()
        enc.feed_frame("head", np.zeros((8, 8, 3), dtype=np.uint8))
        worker.join()
        self.assertEqual(len(received), 2)
        self.assertEqual(enc.submitted["head"], 1)
        self.assertGreaterEqual(enc.wait_seconds["head"], 0.2)
        enc._episode_active = False

    def test_worker_failure_is_reported(self):
        enc = OfflineStreamingEncoder()
        enc._episode_active = True

        class Dead:
            error = RuntimeError("fixture encoder failure")

        enc._threads = {"head": Dead()}
        enc._frame_queues = {"head": queue.Queue()}
        enc.wait_seconds = {"head": 0.0}
        with self.assertRaisesRegex(RuntimeError, "fixture encoder failure"):
            enc.feed_frame("head", np.zeros((8, 8, 3), dtype=np.uint8))
        enc._episode_active = False

    def test_stats_do_not_overflow_uint8(self):
        stats = RGBStats()
        for value in (0, 255):
            stats.update(np.full((4, 4, 3), value, dtype=np.uint8))
        r = stats.result()
        np.testing.assert_allclose(r["mean"], 127.5)
        np.testing.assert_allclose(r["std"], 127.5)
        self.assertEqual(r["count"][0], 32)
        for key in ("min", "max", "mean", "std", "q01", "q99"):
            self.assertEqual(r[key].shape, (3,))

    def test_all_camera_frames_and_no_png(self):
        with tempfile.TemporaryDirectory() as folder:
            enc = OfflineStreamingEncoder()
            keys = ["observation.images." + x for x in ("head", "left_wrist", "right_wrist")]
            enc.start_episode(keys, Path(folder))
            for i in range(40):
                for key in keys:
                    enc.feed_frame(key, np.full((48, 64, 3), i * 5, dtype=np.uint8))
            results = enc.finish_episode()
            for key, (path, stats) in results.items():
                with av.open(str(path)) as c:
                    self.assertEqual(sum(1 for _ in c.decode(video=0)), 40)
                self.assertEqual(enc.metrics[key]["dropped_frames"], 0)
                self.assertEqual(enc.metrics[key]["frames"], 40)
                self.assertTrue(np.isfinite(stats["std"]).all())
            self.assertFalse(list(Path(folder).rglob("*.png")))
            enc.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
