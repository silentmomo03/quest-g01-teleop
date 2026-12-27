"""Compare optimized exports with existing jobs, without recording or robot commands."""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lerobot_export import Camera
from recording_data import write_json
from verification.check_lerobot import workspace


def compare(baseline, new):
    import numpy as np
    import pyarrow.parquet as pq
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    def table(root):
        return pq.read_table(sorted((root / "data").rglob("*.parquet")))

    old_root = Path(baseline["output"])
    new_root = Path(new["output"])
    a, b = table(old_root), table(new_root)
    for column in (
        "action",
        "observation.state",
        "timestamp",
        "frame_index",
        "episode_index",
        "task_index",
    ):
        np.testing.assert_array_equal(
            np.asarray(a[column].to_pylist()), np.asarray(b[column].to_pylist())
        )
    old = LeRobotDataset("quest_g01/" + baseline["name"], root=old_root, video_backend="pyav")
    fresh = LeRobotDataset("quest_g01/" + new["name"], root=new_root, video_backend="pyav")
    report = json.loads((new_root / "export_report.json").read_text(encoding="utf-8"))
    quality = {}
    offset = 0
    for ep in report["episodes"]:
        folder = Path(new["source_root"]) / ep["uid"]
        selected = sorted({0, ep["frames"] // 2, ep["frames"] - 1})
        decoded_rows = {frame: (old[offset + frame], fresh[offset + frame]) for frame in selected}
        for key, native in [
            ("head", "head_color"),
            ("left_wrist", "hand_left"),
            ("right_wrist", "hand_right"),
        ]:
            camera = Camera(folder, native)
            try:
                for frame in selected:
                    t = ep["source_start_ns"] + frame * 10**9 // 30
                    raw = np.asarray(camera.at(t), dtype=np.float32) / 255
                    results = []
                    for row in decoded_rows[frame]:
                        decoded = row["observation.images." + key].numpy().transpose(1, 2, 0)
                        mse = float(np.mean((raw - decoded) ** 2))
                        results.append(round(-10 * np.log10(max(mse, 1e-12)), 3))
                    quality.setdefault(key, []).append(
                        dict(
                            episode=ep["episode_index"],
                            frame=frame,
                            old_psnr_db=results[0],
                            new_psnr_db=results[1],
                        )
                    )
            finally:
                camera.close()
        offset += ep["frames"]
    assert not list(new_root.rglob("*.png"))
    return dict(numerical_arrays_identical=True, no_intermediate_png=True, quality=quality)


async def benchmark(root, baselines):
    from lerobot_jobs import ExportJobs

    results = []
    for index, path in enumerate(baselines):
        baseline = json.loads(path.read_text(encoding="utf-8"))
        before = json.loads((path.parent / "progress.json").read_text(encoding="utf-8"))
        if before["state"] != "complete":
            raise ValueError(f"Incomplete baseline: {path}")
        # No application lifecycle or job recovery runs against existing exports.
        recorder = SimpleNamespace(
            root=Path(baseline["source_root"]).resolve(), export_root=root / f"exports-{index}"
        )
        jobs = ExportJobs({"recorder": recorder})
        name = baseline["name"][:30] + "-benchmark"
        started = time.perf_counter()
        job_id, reused = await jobs.start(name, baseline["uids"])
        assert not reused
        await jobs.tasks[job_id]
        wall = time.perf_counter() - started
        folder = jobs.job_folder(job_id)
        after = json.loads((folder / "progress.json").read_text(encoding="utf-8"))
        job = json.loads((folder / "request.json").read_text(encoding="utf-8"))
        assert after["state"] == "complete", after
        validation = await asyncio.to_thread(compare, baseline, job)
        started = time.perf_counter()
        cached_id, reused = await jobs.start(name, baseline["uids"])
        cache_time = time.perf_counter() - started
        assert reused and cached_id == job_id
        original = (before["updated_ns"] - baseline["created_ns"]) / 1e9
        result = dict(
            baseline=baseline["name"],
            job_id=job_id,
            baseline_seconds=original,
            new_seconds=wall,
            speedup=original / wall,
            cache_seconds=cache_time,
            progress=after,
            comparison=validation,
        )
        results.append(result)
        write_json(root / "benchmark.json", results)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "baselines", nargs="+", type=Path, help="Completed job request.json file(s)"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="New directory for benchmark output"
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so all checks execute.")
    for path in args.baselines:
        job = json.loads(path.read_text(encoding="utf-8"))
        for key in ("source_root", "output"):
            if args.out.resolve().is_relative_to(Path(job[key]).resolve()):
                parser.error("--out must be outside the original data and exports")
    with workspace(args.out) as folder, patch("lerobot_jobs.PYTHON", Path(sys.executable)):
        asyncio.run(benchmark(folder, args.baselines))
