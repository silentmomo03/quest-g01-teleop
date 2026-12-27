"""Read historical factory VR records without initializing ROS or a DDS node."""

import argparse
import collections
import hashlib
import json
import os
import statistics
import struct
from pathlib import Path


def packets(path):
    """G01 dds_record file: count u64, then four timestamps, size u64, protobuf."""
    with Path(path).open("rb") as stream:
        raw = stream.read(8)
        if len(raw) != 8:
            raise ValueError("Truncated record count")
        (count,) = struct.unpack("<Q", raw)
        if count > 10_000_000:
            raise ValueError("Unreasonable record count")
        for index in range(count):
            header = stream.read(40)
            if len(header) != 40:
                raise ValueError(f"Truncated packet header {index}")
            *stamps, size = struct.unpack("<5Q", header)
            if not 0 < size <= 16_000_000:
                raise ValueError(f"Invalid packet size {index}: {size}")
            payload = stream.read(size)
            if len(payload) != size:
                raise ValueError(f"Truncated packet payload {index}")
            yield stamps, payload
        if stream.read(1):
            raise ValueError("Trailing bytes after declared record count")


def vr_messages(path):
    os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
    from genie_msgs_pb.msg.VRData_pb2 import VRData

    for stamps, payload in packets(path):
        msg = VRData()
        msg.ParseFromString(payload)
        yield stamps, msg


def inspect(path):
    status, identities, frames = collections.Counter(), collections.Counter(), collections.Counter()
    timestamps, arms = [], {s: [] for s in ("left", "right")}
    transitions = {s: [] for s in arms}
    previous = {s: False for s in arms}
    for index, (stamps, msg) in enumerate(vr_messages(path)):
        timestamps.append(stamps[0])
        status[f"{msg.status},{msg.err_code}"] += 1
        frames[msg.header.frame_id] += 1
        for j, hand in enumerate(msg.vr_controller_states):
            identities[f"{j}:{hand.name}:{hand.id}"] += 1
            if hand.name not in arms:
                continue
            p, q = hand.position, hand.orientation
            active = hand.hand_trig > 0.8
            value = {
                "p": [p.x, p.y, p.z],
                "q": [q.x, q.y, q.z, q.w],
                "grip": hand.hand_trig,
                "trigger": hand.index_trig,
            }
            arms[hand.name].append(value)
            if active != previous[hand.name]:
                transitions[hand.name].append({"index": index, "active": active, **value})
            previous[hand.name] = active
    gaps = [b - a for a, b in zip(timestamps, timestamps[1:])]
    summary = {
        "source": str(path),
        "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
        "frames": len(timestamps),
        "status_error_counts": dict(status),
        "identities": dict(identities),
        "frame_ids": dict(frames),
        "median_input_hz": 1e9 / statistics.median(gaps) if gaps else None,
        "timestamps_increasing": all(g > 0 for g in gaps),
        "arms": {},
    }
    for side, rows in arms.items():
        active = [r for r in rows if r["grip"] > 0.8]
        idle = [r for r in rows if r["grip"] <= 0.8]
        summary["arms"][side] = {
            "active_frames": len(active),
            "idle_frames": len(idle),
            "idle_identity_pose_count": sum(
                r["p"] == [0, 0, 0] and r["q"] == [0, 0, 0, 1] for r in idle
            ),
            "grip_range": [min(r["grip"] for r in rows), max(r["grip"] for r in rows)]
            if rows
            else None,
            "trigger_range": [min(r["trigger"] for r in rows), max(r["trigger"] for r in rows)]
            if rows
            else None,
            "active_position_range": [
                [min(r["p"][i] for r in active), max(r["p"][i] for r in active)] for i in range(3)
            ]
            if active
            else None,
            "transitions": transitions[side],
        }
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(inspect(args.record), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(result, encoding="utf-8")
    else:
        print(result)
