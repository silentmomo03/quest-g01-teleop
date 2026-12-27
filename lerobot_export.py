"""Offline G01 -> official LeRobot v3 writer, 30 Hz, 16D arm/gripper profile.

Run only with the separately installed export environment, never the ROS interpreter.
"""

import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import tempfile
import time
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lerobot_alignment import ACTION_NAMES, CAMERAS, FPS, STATE_NAMES, Series, timeline, vector_at
from recording_data import episode_path, export_episode, write_json


class TimedProgress:
    def __init__(self, callback):
        self.callback = callback
        self.started = time.perf_counter()
        self.changed = self.started
        self.state = None
        self.stages = {}

    def summary(self):
        result = self.stages.copy()
        if self.state:
            result[self.state] = result.get(self.state, 0.0) + time.perf_counter() - self.changed
        return {k: round(v, 3) for k, v in result.items()}

    def __call__(self, state, **fields):
        now = time.perf_counter()
        if state != self.state:
            if self.state:
                self.stages[self.state] = self.stages.get(self.state, 0.0) + now - self.changed
            self.state = state
            self.changed = now
        self.callback(
            state,
            elapsed_s=round(now - self.started, 2),
            stage_elapsed_s=round(now - self.changed, 2),
            stage_seconds=self.summary(),
            **fields,
        )


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class Camera:
    def __init__(self, folder, name, hardware=False):
        import av
        from PIL import Image

        self.folder = folder / "camera" / name
        self.container = None
        self.current = -1
        self.image = None
        self.hardware = None
        if name in ("hand_left", "hand_right"):
            self.files = sorted((self.folder / "color").glob("*.jpg"), key=lambda p: int(p.stem))
            self.times = [int(p.stem) for p in self.files]
            if not self.files:
                raise ValueError(name + " 没有图像")
            with Image.open(self.files[0]) as image:
                self.size = image.size
        else:
            self.files = None
            self.times = [
                int(line.split()[0])
                for line in (self.folder / (name + ".txt")).read_text().splitlines()
                if line.strip()
            ]
            self.container = av.open(str(self.folder / (name + ".h265")))
            stream = self.container.streams.video[0]
            stream.thread_count = 2
            self.size = (stream.width, stream.height)
            self.decoder = iter(self.container.decode(video=0))
            if hardware:
                from lerobot_hardware import Decoder

                self.hardware = Decoder(self.folder / (name + ".h265"), *self.size)
        if not self.times or any(b < a for a, b in zip(self.times, self.times[1:])):
            raise ValueError(name + " 时间戳无效")
        self.selected = set()
        self.max_age_ns = 0
        self.decode_seconds = 0.0

    def at(self, t):
        started = time.perf_counter()
        from PIL import Image

        i = bisect_right(self.times, t) - 1
        if i < 0:
            raise ValueError("相机不能用未来图像回填")
        self.selected.add(i)
        self.max_age_ns = max(self.max_age_ns, t - self.times[i])
        if self.files:
            if self.current != i:
                with Image.open(self.files[i]) as image:
                    self.image = image.convert("RGB")
                self.current = i
        else:
            while self.current < i:
                try:
                    self.image = (
                        self.hardware.frame()
                        if self.hardware
                        else next(self.decoder).to_ndarray(format="rgb24")
                    )
                except StopIteration:
                    raise ValueError("H.265 帧数少于相机时间戳数量") from None
                self.current += 1
        self.decode_seconds += time.perf_counter() - started
        return self.image

    def close(self):
        if self.hardware:
            self.hardware.close(abort=True)
        if self.container:
            self.container.close()


def load_streams(folder):
    import h5py

    streams = {}
    with h5py.File(folder / "record/raw_joints.h5", "r") as h:
        for kind in ("state", "action"):
            for part, width in (("joint", 14), ("left_effector", 1), ("right_effector", 1)):
                name = kind + "/" + part
                if name + "/position" not in h or h[name + "/position"].shape is None:
                    raise ValueError(name + " 缺少数据")
                streams[name] = Series(
                    name, h[name + "/timestamp"][:], h[name + "/position"][:], width
                )
    return streams


def validate_inputs(folder, first, last):
    previous = None
    count = 0
    with (folder / "quest/input.jsonl").open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            t = int(row["received_ns"])
            if not first <= t <= last:
                continue
            if row.get("input_error"):
                raise ValueError("有效导出时段存在输入异常：" + str(row["input_error"]))
            seq = row["input"]["seq"]
            if previous is not None and seq != previous + 1:
                raise ValueError("有效导出时段存在 Quest 输入序号缺失")
            previous = seq
            count += 1
    if count < 2:
        raise ValueError("有效导出时段缺少 Quest 输入记录")
    return count


def validate_dataset(root, repo_id, expected, source_root=None, verified_videos=None):
    import av
    import numpy as np
    import pyarrow.parquet as pq
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    ds = LeRobotDataset(repo_id, root=root, video_backend="pyav")
    assert ds.meta.info["codebase_version"] == "v3.0"
    assert ds.num_episodes == len(expected) and ds.num_frames == sum(x["frames"] for x in expected)
    offset = 0
    checked = 0
    for ep in expected:
        source_streams = load_streams(episode_path(source_root, ep["uid"])) if source_root else None
        for frame in sorted({0, ep["frames"] // 2, ep["frames"] - 1}):
            row = ds[offset + frame]
            assert tuple(row["action"].shape) == (16,) and tuple(
                row["observation.state"].shape
            ) == (16,)
            assert (
                np.isfinite(row["action"].numpy()).all()
                and np.isfinite(row["observation.state"].numpy()).all()
            )
            if source_streams:
                state, action = vector_at(
                    source_streams, ep["source_start_ns"] + frame * 10**9 // FPS
                )
                assert np.allclose(row["action"].numpy(), action, rtol=1e-5, atol=1e-6)
                assert np.allclose(row["observation.state"].numpy(), state, rtol=1e-5, atol=1e-6)
            for key in CAMERAS:
                image = row["observation.images." + key]
                assert image.shape[0] == 3 and image.numel() > 0
            checked += 1
        offset += ep["frames"]
    video_counts = {}
    verified_files = 0
    decoded_files = 0
    for key in CAMERAS:
        total = 0
        for p in (root / "videos" / ("observation.images." + key)).rglob("*.mp4"):
            verified = (verified_videos or {}).get(digest(p))
            if verified is not None:
                total += verified
                verified_files += 1
            else:
                with av.open(str(p)) as c:
                    total += sum(1 for _ in c.decode(video=0))
                decoded_files += 1
        assert total == ds.num_frames, (key, total, ds.num_frames)
        video_counts[key] = total
    parquet_rows = sum(pq.read_metadata(p).num_rows for p in (root / "data").rglob("*.parquet"))
    assert parquet_rows == ds.num_frames
    # Verify temporal samples, including episode-boundary padding, through the official reader.
    sequence = LeRobotDataset(
        repo_id,
        root=root,
        video_backend="pyav",
        delta_timestamps={"action": [0.0, 1 / FPS, 2 / FPS]},
    )
    for i in (0, len(sequence) - 1):
        assert tuple(sequence[i]["action"].shape) == (3, 16)
    return dict(
        official_loader=True,
        episodes=ds.num_episodes,
        frames=ds.num_frames,
        sampled_frames=checked,
        video_frames=video_counts,
        parquet_rows=parquet_rows,
        temporal_actions=True,
        byte_verified_video_files=verified_files,
        fully_decoded_video_files=decoded_files,
    )


def prepare_episode(folder, work, hardware, progress):
    import av
    import numpy as np

    from lerobot_streaming import OfflineStreamingEncoder

    streams = load_streams(folder)
    cameras = {}
    encoder = OfflineStreamingEncoder(hardware)
    readers = ThreadPoolExecutor(max_workers=3)
    try:
        for key, name in CAMERAS.items():
            cameras[key] = Camera(folder, name, hardware)
        times = timeline(
            [v for k, v in streams.items() if k.startswith("state/")],
            [v for k, v in streams.items() if k.startswith("action/")],
            [c.times for c in cameras.values()],
        )
        count = validate_inputs(folder, times[0], times[-1])
        features = {
            "observation.state": dict(dtype="float32", shape=(16,), names=STATE_NAMES),
            "action": dict(dtype="float32", shape=(16,), names=ACTION_NAMES),
        }
        for key, c in cameras.items():
            features["observation.images." + key] = dict(
                dtype="video",
                shape=(c.size[1], c.size[0], 3),
                names=["height", "width", "channels"],
            )
        encoder.start_episode(["observation.images." + key for key in cameras], work)
        states = []
        actions = []
        alignment_seconds = 0.0
        for index, t in enumerate(times):
            tick = time.perf_counter()
            state, action = vector_at(streams, t)
            alignment_seconds += time.perf_counter() - tick
            states.append(state)
            actions.append(action)
            pending = {key: readers.submit(c.at, t) for key, c in cameras.items()}
            for key, future in pending.items():
                encoder.feed_frame(
                    "observation.images." + key, np.asarray(future.result(), dtype=np.uint8)
                )
            if index % 30 == 0:
                progress(index + 1, len(times), encoder.snapshot())
        result = encoder.finish_episode()
        video_stats = {}
        validation = {}

        def decode_all(path):
            with av.open(str(path)) as container:
                container.streams.video[0].thread_count = 2
                return sum(1 for _ in container.decode(video=0))

        for key, (video, stats) in result.items():
            destination = work / (key.split(".")[-1] + ".mp4")
            shutil.move(video, destination)
            validation[key] = readers.submit(decode_all, destination)
            video_stats[key] = {k: v.tolist() for k, v in stats.items()}
        decoded = {key: future.result() for key, future in validation.items()}
        if any(n != len(times) for n in decoded.values()):
            raise ValueError("缓存视频帧数与对齐数据不一致")
        np.savez(
            work / "vectors.npz",
            state=np.asarray(states, dtype=np.float32),
            action=np.asarray(actions, dtype=np.float32),
        )
        report = dict(
            frames=len(times),
            source_start_ns=times[0],
            source_end_ns=times[-1],
            encoding=encoder.metrics,
            alignment_seconds=round(alignment_seconds, 3),
            removed_start_ns=times[0] - min(c.times[0] for c in cameras.values()),
            input_frames=count,
            streams={k: v.summary() for k, v in streams.items()},
            cameras={
                k: dict(
                    source_frames=len(c.times),
                    selected_frames=len(c.selected),
                    max_image_age_ns=c.max_age_ns,
                    width=c.size[0],
                    height=c.size[1],
                    decode_seconds=round(c.decode_seconds, 3),
                )
                for k, c in cameras.items()
            },
        )
        return dict(
            features=features, video_stats=video_stats, report=report, decoded_frames=decoded
        )
    finally:
        readers.shutdown(wait=True)
        for c in cameras.values():
            c.close()
        encoder.close()


def convert(job, progress):
    progress = TimedProgress(progress)
    progress("preparing")
    temp_root = Path(job.get("temp_root", str(Path(job["output"]).parent / ".tmp")))
    temp_root.mkdir(parents=True, exist_ok=True)
    temp_root.chmod(0o755)
    tempfile.tempdir = str(temp_root)
    import numpy as np
    import torch
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    from lerobot_episode_cache import CachedEncoder, EpisodeCache
    from lerobot_hardware import available

    if importlib.metadata.version("lerobot") != "0.4.4":
        raise RuntimeError("需要已验证的 LeRobot 0.4.4 导出环境")
    torch.set_num_threads(2)
    root = Path(job["output"])
    repo_id = "quest_g01/" + job["name"]
    if root.exists():
        raise ValueError("导出目录已存在，请使用新的导出任务")
    hardware = available() and job.get("video_backend", "auto") != "cpu"
    cache_root = Path(job.get("cache_root", str(root.parent / ".episodes")))
    ds = None
    reports = []
    source = []
    hits = 0
    fallbacks = []
    completed_frames = 0
    started = time.perf_counter()
    verified_videos = {}
    try:
        for episode, uid in enumerate(job["uids"]):
            folder = episode_path(job["source_root"], uid)
            meta = json.loads((folder / "quest/episode.json").read_text(encoding="utf8"))
            if meta["state"] not in ("saved", "saved_with_warnings"):
                raise ValueError(uid + " 尚未保存完成")
            task = meta.get("description", "").strip()
            if not task:
                raise ValueError(uid + " 缺少任务说明")

            def notify(frame, frames, cameras):
                progress(
                    "converting",
                    episode=episode + 1,
                    episodes=len(job["uids"]),
                    frame=frame,
                    frames=frames,
                    cameras=cameras,
                    completed_episodes=episode,
                    cache_hits=hits,
                    remaining_conversion_s=round(
                        (time.perf_counter() - started)
                        / (episode + frame / frames)
                        * (len(job["uids"]) - episode - frame / frames),
                        1,
                    ),
                    overall_fraction=(episode + frame / frames) / len(job["uids"]),
                )

            progress(
                "preparing",
                episode=episode + 1,
                episodes=len(job["uids"]),
                completed_episodes=episode,
                cache_hits=hits,
            )
            cache = EpisodeCache(cache_root, job["source_root"], "jetson" if hardware else "cpu")
            try:
                cached, entry, reused = cache.build(
                    uid, lambda work: prepare_episode(folder, work, hardware, notify)
                )
            except Exception as error:
                if not hardware:
                    raise
                fallbacks.append(dict(uid=uid, error=str(error)))
                hardware = False
                cache = EpisodeCache(cache_root, job["source_root"], "cpu")
                cached, entry, reused = cache.build(
                    uid, lambda work: prepare_episode(folder, work, False, notify)
                )
            hits += int(reused)
            if ds is None:
                ds = LeRobotDataset.create(
                    repo_id,
                    FPS,
                    entry["features"],
                    root=root,
                    robot_type="agibot_g01_quest_arms_grippers",
                    video_backend="pyav",
                    vcodec="h264",
                    streaming_encoding=False,
                )
                # Official v3 file sizing: avoid repeatedly remuxing large growing videos.
                ds.meta.update_chunk_settings(video_files_size_in_mb=1)
            else:
                for key, ft in entry["features"].items():
                    if tuple(ds.features[key]["shape"]) != tuple(ft["shape"]):
                        raise ValueError("所选样本特征或分辨率不一致")
            ds._streaming_encoder = CachedEncoder(cached, entry, temp_root)
            for key, n in entry.get("decoded_frames", {}).items():
                verified_videos[entry["files"][key.split(".")[-1] + ".mp4"]] = n
            with np.load(cached / "vectors.npz", allow_pickle=False) as vectors:
                n = len(vectors["state"])
                buffer = ds.create_episode_buffer()
                buffer.update(
                    size=n,
                    task=[task] * n,
                    frame_index=list(range(n)),
                    timestamp=[i / FPS for i in range(n)],
                )
                buffer["observation.state"] = vectors["state"]
                buffer["action"] = vectors["action"]
                for key in CAMERAS:
                    buffer["observation.images." + key] = [None] * n
                progress(
                    "finalizing", episode=episode + 1, episodes=len(job["uids"]), cache_hits=hits
                )
                ds.save_episode(episode_data=buffer, parallel_encoding=False)
                ds._streaming_encoder.close()
            report = dict(
                entry["report"],
                uid=uid,
                episode_index=episode,
                cache_reused=reused,
                backend=entry["backend"],
            )
            reports.append(report)
            completed_frames += n
            source.append(
                dict(
                    uid=uid,
                    episode_index=episode,
                    task=task,
                    label=meta.get("label", "unmarked"),
                    h5_sha256=digest(folder / "record/raw_joints.h5"),
                    quest_sha256=digest(folder / "quest/input.jsonl"),
                )
            )
            progress(
                "finalizing",
                episode=episode + 1,
                episodes=len(job["uids"]),
                completed_episodes=episode + 1,
                cache_hits=hits,
                overall_fraction=(episode + 1) / len(job["uids"]),
                remaining_conversion_s=round(
                    (time.perf_counter() - started)
                    / (episode + 1)
                    * (len(job["uids"]) - episode - 1),
                    1,
                ),
            )
        ds.finalize()
        for base, dirs, files in os.walk(root, followlinks=False):
            Path(base).chmod(0o755)
            dirs[:] = [n for n in dirs if not (Path(base) / n).is_symlink()]
            for name in files:
                p = Path(base) / name
                if p.is_file() and not p.is_symlink():
                    p.chmod(0o644)
        progress("validating", cache_hits=hits)
        validation = validate_dataset(root, repo_id, reports, job["source_root"], verified_videos)
        report = dict(
            format="LeRobot v3.0",
            lerobot_version="0.4.4",
            fps=FPS,
            profile="arms_grippers_16",
            episodes=reports,
            validation=validation,
            cache_hits=hits,
            hardware_fallbacks=fallbacks,
            export_pipeline="verified episode cache; Jetson decode/encode with CPU fallback; official writer",
            image_statistics="all aligned RGB frames, official spatial downsampling, exact uint8 histograms",
            stage_seconds_before_packing=progress.summary(),
            alignment=dict(
                state="linear interpolation within measured coverage",
                action="last published target; no future backfill",
                images="last frame at or before grid time; no compositing or resizing",
                grid="30 Hz",
            ),
            units=dict(
                joints="rad", state_grippers="m", action_grippers="native normalized command 0..1"
            ),
        )
        write_json(
            root / "source_manifest.json",
            dict(sources=source, created_ns=time.time_ns(), source="quest"),
        )
        write_json(root / "export_report.json", report)
        progress("packing", cache_hits=hits)
        archive = export_episode(root, Path(job["archive"]))
        progress(
            "complete",
            frames=validation["frames"],
            episodes=validation["episodes"],
            bytes=archive.stat().st_size,
            validation=validation,
            cache_hits=hits,
            hardware_fallbacks=fallbacks,
        )
        return report
    finally:
        if ds is not None:
            ds.finalize()
            ds.stop_image_writer()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("job", type=Path)
    args = parser.parse_args()
    job = json.loads(args.job.read_text(encoding="utf-8"))
    previous_state = None

    def progress(state, **fields):
        global previous_state
        row = dict(state=state, updated_ns=time.time_ns(), **fields)
        write_json(args.job.parent / "progress.json", row)
        if state != previous_state:
            with (args.job.parent / "stages.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            previous_state = state

    try:
        convert(job, progress)
    except Exception as e:
        progress("failed", error=str(e))
        raise
