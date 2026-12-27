"""Run the real official writer/loader on two small, explicitly synthetic episodes."""

import argparse
import json
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from lerobot_export import convert
from recording_data import write_json


@contextmanager
def workspace(out):
    """Keep reports only in an explicitly requested, new directory."""
    if out is None:
        with tempfile.TemporaryDirectory(prefix="quest-lerobot-verify-") as temp:
            yield Path(temp).resolve()
    else:
        out = out.resolve()
        out.mkdir(parents=True, mode=0o700, exist_ok=False)
        yield out


def synthetic_samples(samples, count=2, frames=30):
    import av
    import h5py
    import numpy as np
    from PIL import Image

    uids = []
    for episode in range(count):
        uid = str(uuid.uuid4())
        uids.append(uid)
        folder = samples / uid
        (folder / "record").mkdir(parents=True)
        (folder / "quest").mkdir()
        ts = np.asarray(
            [1_800_000_000_000_000_000 + episode * 10**10 + i * 10**9 // 30 for i in range(frames)],
            dtype=np.int64,
        )
        with h5py.File(folder / "record/raw_joints.h5", "w") as h:
            for kind in ("state", "action"):
                for part, width in [("joint", 14), ("left_effector", 1), ("right_effector", 1)]:
                    times = ts if kind == "state" else ts[2::3]
                    h.create_dataset(kind + "/" + part + "/timestamp", data=times)
                    values = np.linspace(0, 0.2, len(times))[:, None] * np.ones((1, width))
                    if kind == "state" and width == 1:
                        values *= 600
                    h.create_dataset(kind + "/" + part + "/position", data=values)
        camera = folder / "camera/head_color"
        camera.mkdir(parents=True)
        with av.open(str(camera / "head_color.h265"), "w", format="hevc") as output:
            stream = output.add_stream("libx265", rate=30)
            stream.width = 64
            stream.height = 48
            stream.pix_fmt = "yuv420p"
            stream.options = {"x265-params": "pools=1:frame-threads=1:log-level=error"}
            for i, t in enumerate(ts):
                rgb = np.full((48, 64, 3), i * 7, dtype=np.uint8)
                for side in ("hand_left", "hand_right"):
                    p = folder / "camera" / side / "color"
                    p.mkdir(parents=True, exist_ok=True)
                    Image.fromarray(rgb).save(p / (str(t) + ".jpg"))
                for packet in stream.encode(av.VideoFrame.from_ndarray(rgb, format="rgb24")):
                    output.mux(packet)
            for packet in stream.encode():
                output.mux(packet)
        (camera / "head_color.txt").write_text("".join(str(t) + " I\n" for t in ts))
        write_json(
            folder / "quest/episode.json",
            dict(
                uid=uid,
                state="saved",
                description="synthetic episode " + str(episode),
                label="unmarked",
                test_only=True,
                source="quest",
                version="quest-recording-1",
                task_mode="ODC",
            ),
        )
        (folder / "quest/input.jsonl").write_text(
            "".join(
                json.dumps(dict(received_ns=int(t), input=dict(seq=i), input_error=None)) + "\n"
                for i, t in enumerate(ts)
            )
        )
    return uids


def check(root):
    samples = root / "samples"
    uids = synthetic_samples(samples)
    job = dict(
        name="synthetic_verify",
        uids=uids,
        source_root=str(samples),
        output=str(root / "dataset"),
        archive=str(root / "dataset.zip"),
    )
    result = convert(job, lambda state, **fields: print(state, fields, flush=True))
    assert result["validation"]["episodes"] == 2
    print(json.dumps(dict(root=str(root), validation=result["validation"]), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Keep outputs in a new directory")
    args = parser.parse_args()
    with workspace(args.out) as root:
        check(root)
