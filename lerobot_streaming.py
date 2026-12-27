"""Bounded, lossless offline adapter for LeRobot 0.4.4's streaming writer interface."""

import queue
import tempfile
import threading
import time
from fractions import Fraction
from pathlib import Path

from lerobot.datasets.video_utils import StreamingVideoEncoder


class RGBStats:
    """Exact uint8 histograms over spatially downsampled frames; no uint8 squaring."""

    def __init__(self):
        import numpy as np

        self.hist = np.zeros((3, 256), dtype=np.int64)

    def update(self, image):
        import numpy as np
        from lerobot.datasets.compute_stats import auto_downsample_height_width

        sampled = auto_downsample_height_width(image.transpose(2, 0, 1))
        for channel in range(3):
            self.hist[channel] += np.bincount(sampled[channel].ravel(), minlength=256)

    def result(self):
        import numpy as np
        from lerobot.datasets.compute_stats import DEFAULT_QUANTILES

        n = int(self.hist[0].sum())
        values = np.arange(256, dtype=np.float64)
        if n == 0:
            raise ValueError("No image samples for statistics")
        mean = (self.hist @ values) / n
        result = dict(
            min=np.asarray([np.flatnonzero(h)[0] for h in self.hist], dtype=np.float64),
            max=np.asarray([np.flatnonzero(h)[-1] for h in self.hist], dtype=np.float64),
            mean=mean,
            std=np.sqrt(np.maximum((self.hist @ (values**2)) / n - mean**2, 0)),
            count=np.asarray([n]),
        )
        cumulative = self.hist.cumsum(axis=1)
        for q in DEFAULT_QUANTILES:
            rank = (n - 1) * q
            low = int(rank)
            high = int(np.ceil(rank))
            fraction = rank - low
            a = np.asarray(
                [np.searchsorted(h, low, side="right") for h in cumulative], dtype=np.float64
            )
            b = np.asarray(
                [np.searchsorted(h, high, side="right") for h in cumulative], dtype=np.float64
            )
            result[f"q{int(q * 100):02d}"] = a + (b - a) * fraction
        return result


class CameraEncoder(threading.Thread):
    def __init__(self, path, frames, stop, threads, hardware=False):
        super().__init__(daemon=True)
        self.path = path
        self.queue = frames
        self.stop_event = stop
        self.threads = threads
        self.error = None
        self.stats = None
        self.count = 0
        self.encode_seconds = 0.0
        self.stats_seconds = 0.0
        self.hardware = hardware

    def run(self):
        import av

        container = None
        stream = None
        tracker = RGBStats()
        hardware = None
        try:
            while not self.stop_event.is_set():
                try:
                    image = self.queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if image is None:
                    break
                started = time.perf_counter()
                if self.hardware:
                    if hardware is None:
                        from lerobot_hardware import Encoder

                        hardware = Encoder(self.path, image.shape[1], image.shape[0])
                    hardware.write(image)
                elif container is None:
                    container = av.open(str(self.path), "w")
                    stream = container.add_stream(
                        "h264",
                        rate=30,
                        options={
                            "g": "2",
                            "crf": "30",
                            "preset": "veryfast",
                            "threads": str(self.threads),
                        },
                    )
                    stream.width = image.shape[1]
                    stream.height = image.shape[0]
                    stream.pix_fmt = "yuv420p"
                    stream.time_base = Fraction(1, 30)
                if not self.hardware:
                    frame = av.VideoFrame.from_ndarray(image, format="rgb24")
                    frame.pts = self.count
                    frame.time_base = Fraction(1, 30)
                    for packet in stream.encode(frame):
                        container.mux(packet)
                self.encode_seconds += time.perf_counter() - started
                started = time.perf_counter()
                tracker.update(image)
                self.stats_seconds += time.perf_counter() - started
                self.count += 1
            if self.stop_event.is_set():
                raise RuntimeError("Encoding cancelled")
            started = time.perf_counter()
            if stream:
                for packet in stream.encode():
                    container.mux(packet)
            if container:
                container.close()
                container = None
            if hardware:
                hardware.close()
                hardware = None
            self.encode_seconds += time.perf_counter() - started
            self.stats = tracker.result()
        except Exception as e:
            self.error = e
        finally:
            if container:
                container.close()
            if hardware:
                hardware.close(abort=True)


class OfflineStreamingEncoder(StreamingVideoEncoder):
    def __init__(self, hardware=False):
        super().__init__(fps=30, vcodec="h264", queue_maxsize=8, encoder_threads=2)
        self.metrics = {}
        self.submitted = {}
        self.wait_seconds = {}
        self.hardware = hardware

    def start_episode(self, video_keys, temp_dir):
        if self._episode_active:
            raise RuntimeError("Previous encoding episode is still active")
        self.metrics = {}
        self.submitted = {}
        self.wait_seconds = {}
        for key in video_keys:
            frames = queue.Queue(maxsize=8)
            stop = threading.Event()
            folder = Path(tempfile.mkdtemp(prefix="encode-", dir=temp_dir))
            folder.chmod(0o755)
            path = folder / "video.mp4"
            threads = 2 if key.endswith(".head") else 1
            worker = CameraEncoder(path, frames, stop, threads, self.hardware)
            self._frame_queues[key] = frames
            self._threads[key] = worker
            self._stop_events[key] = stop
            self._video_paths[key] = path
            self.submitted[key] = 0
            self.wait_seconds[key] = 0.0
            worker.start()
        self._episode_active = True

    def _put(self, key, image):
        started = time.perf_counter()
        while True:
            worker = self._threads[key]
            if worker.error:
                raise RuntimeError(f"{key}: {worker.error}") from worker.error
            if not worker.is_alive():
                raise RuntimeError(f"{key}: encoder exited unexpectedly")
            try:
                self._frame_queues[key].put(image, timeout=0.1)
                break
            except queue.Full:
                continue  # Offline backpressure: never discard an image.
        self.wait_seconds[key] += time.perf_counter() - started

    def feed_frame(self, video_key, image):
        if not self._episode_active:
            raise RuntimeError("No active encoding episode")
        self._put(video_key, image.copy())
        self.submitted[video_key] += 1

    def snapshot(self):
        return {
            key: dict(
                encoded=worker.count,
                submitted=self.submitted[key],
                queued=self._frame_queues[key].qsize(),
                encode_seconds=round(worker.encode_seconds, 2),
                statistics_seconds=round(worker.stats_seconds, 2),
            )
            for key, worker in self._threads.items()
        }

    def finish_episode(self):
        if not self._episode_active:
            return {}
        for key in self._threads:
            self._put(key, None)
        result = {}
        for key, worker in self._threads.items():
            worker.join()
            if worker.error:
                raise RuntimeError(f"{key}: {worker.error}") from worker.error
            if worker.count != self.submitted[key]:
                raise RuntimeError(f"{key}: encoded frame count mismatch")
            self.metrics[key] = dict(
                frames=worker.count,
                encoder_threads=worker.threads,
                backend="jetson-h264" if self.hardware else "libx264",
                encode_seconds=round(worker.encode_seconds, 3),
                statistics_seconds=round(worker.stats_seconds, 3),
                queue_wait_seconds=round(self.wait_seconds[key], 3),
                dropped_frames=0,
            )
            result[key] = (self._video_paths[key], worker.stats)
        self._cleanup()
        self._episode_active = False
        return result
