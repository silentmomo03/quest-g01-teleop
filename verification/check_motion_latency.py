"""Read-only ROS trace of commands and HAL positions; never publishes commands."""

import argparse
import asyncio
import json
import signal
import time
from pathlib import Path

from aiohttp import ClientSession

TOPICS = {
    "/wbc/arm_command": "sensor_msgs/msg/JointState",
    "/wbc/head_command": "sensor_msgs/msg/JointState",
    "/wbc/waist_command": "sensor_msgs/msg/JointState",
    "/hal/arm_joint_state": "sensor_msgs/msg/JointState",
    "/hal/neck_state": "genie_msgs/msg/HeadState",
    "/hal/waist_state": "genie_msgs/msg/WaistState",
    "/quest/copilot/vr_data": "genie_msgs/msg/VRData",
    "/quest/copilot/timing": "std_msgs/msg/String",
}


async def capture(seconds, path):
    counts = {topic: 0 for topic in TOPICS}
    path.parent.mkdir(parents=True, exist_ok=True)
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stopped.set)
    target = path.open("x", encoding="utf-8")
    last_flush = time.monotonic()
    try:
        async with ClientSession() as client:
            async with client.ws_connect("http://127.0.0.1:9090") as ws:
                for topic, typ in TOPICS.items():
                    await ws.send_json(
                        dict(
                            op="subscribe", topic=topic, type=typ, queue_length=1, throttle_rate=10
                        )
                    )
                print("READ_ONLY_CAPTURE_READY", flush=True)
                end = time.monotonic() + seconds
                while time.monotonic() < end and not stopped.is_set():
                    try:
                        packet = await asyncio.wait_for(ws.receive_json(), end - time.monotonic())
                    except asyncio.TimeoutError:
                        break
                    if packet.get("op") != "publish" or packet.get("topic") not in TOPICS:
                        continue
                    msg = packet["msg"]
                    topic = packet["topic"]
                    row = dict(received_ns=time.time_ns(), topic=topic)
                    if topic.endswith("/timing"):
                        row["timing"] = json.loads(msg["data"])
                        row["stamp_ns"] = row["timing"].get("stamp_ns")
                    else:
                        stamp = msg["header"]["stamp"]
                        row["stamp_ns"] = stamp["sec"] * 10**9 + stamp["nanosec"]
                        if topic.endswith("/vr_data"):
                            row["controllers"] = msg["vr_controller_states"]
                        else:
                            position = msg.get("position")
                            if position is None:
                                position = [m["position"] for m in msg["motor_states"]]
                            row["position"] = position
                            if "name" in msg:
                                row["names"] = msg["name"]
                    target.write(json.dumps(row, separators=(",", ":")) + "\n")
                    counts[topic] += 1
                    if time.monotonic() - last_flush >= 1:
                        target.flush()
                        last_flush = time.monotonic()
    finally:
        target.close()
    print(
        json.dumps({"samples": sum(counts.values()), "counts": counts, "path": str(path)}),
        flush=True,
    )


def analyze(path):
    """Estimate target-to-measurement tracking delay, including servo dynamics."""
    import numpy as np

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    report = {"source": str(path), "topics": {}, "tracking": {}}
    channels = {}
    for topic in TOPICS:
        samples = [r for r in rows if r["topic"] == topic and "position" in r]
        if not samples:
            continue
        ages = np.array([(r["received_ns"] - r["stamp_ns"]) / 1e6 for r in samples])
        report["topics"][topic] = dict(
            count=len(samples),
            age_ms_median=float(np.median(ages)),
            age_ms_p95=float(np.percentile(ages, 95)),
            age_ms_max=float(max(ages)),
        )
        # Timestamp order, not arrival order; repeated source stamps are deduplicated.
        unique = {r["stamp_ns"]: r["position"] for r in samples}
        stamps = sorted(unique)
        channels[topic] = (
            np.array(stamps, dtype=np.float64) / 1e9,
            np.array([unique[s] for s in stamps]),
        )
    for name, cmd, actual in [
        ("head", "/wbc/head_command", "/hal/neck_state"),
        ("waist", "/wbc/waist_command", "/hal/waist_state"),
        ("arms", "/wbc/arm_command", "/hal/arm_joint_state"),
    ]:
        if cmd not in channels or actual not in channels:
            continue
        ct, cq = channels[cmd]
        at, aq = channels[actual]
        if cq.shape[1] != aq.shape[1]:
            continue
        axis = int(np.argmax(np.ptp(cq, axis=0)))
        if np.ptp(cq[:, axis]) < 0.005:
            continue
        start = max(ct[0], at[0])
        end = min(ct[-1] + 2.0, at[-1])
        grid = np.arange(start, end, 0.01)
        if len(grid) < 30:
            continue
        measured = np.interp(grid, at, aq[:, axis])
        delays = np.arange(0, 3.001, 0.01)
        # Commands are absolute targets: the last published target persists.
        errors = []
        for delay in delays:
            index = np.clip(np.searchsorted(ct, grid - delay, side="right") - 1, 0, len(ct) - 1)
            errors.append(float(np.mean((measured - cq[index, axis]) ** 2)))
        best = int(np.argmin(errors))
        report["tracking"][name] = dict(
            axis=axis,
            target_span=float(np.ptp(cq[:, axis])),
            equivalent_delay_ms=float(delays[best] * 1000),
            fit_rmse=float(errors[best] ** 0.5),
            note="Includes servo response; source timestamps; no physical-onset ground truth",
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--analyze", type=Path)
    args = parser.parse_args()
    if not 0 < args.seconds <= 1800:
        parser.error("seconds must be in (0, 1800]")
    if args.analyze:
        result = analyze(args.analyze)
        args.out.parent.mkdir(exist_ok=True, parents=True)
        with args.out.open("x", encoding="utf-8") as report:
            report.write(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
    else:
        asyncio.run(capture(args.seconds, args.out))
