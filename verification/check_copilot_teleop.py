"""Run the installed Copilot controllers with measured state, remapping every control output to private topics."""

import asyncio
import json
from pathlib import Path

from copilot_teleop import CopilotTeleop
from verification._private_ros import start_private


async def check(folder, external=False):
    native = CopilotTeleop(folder, live=False, external=external)
    folder.mkdir(parents=True, exist_ok=False)
    await start_private(native)
    private_timing = []

    async def read_timing():
        async with native.client.ws_connect("ws://127.0.0.1:9090") as ws:
            topic = native.output + "timing"
            await ws.send_json(
                dict(op="subscribe", topic=topic, type="std_msgs/msg/String", queue_length=1)
            )
            async for event in ws:
                if event.type.name != "TEXT":
                    continue
                row = json.loads(event.data)
                if row.get("op") == "publish" and row.get("topic") == topic:
                    private_timing.append(json.loads(row["msg"]["data"]))

    reader = asyncio.create_task(read_timing())
    seq = 0
    report = {}
    timing = {}
    smoothing_faults = []
    try:
        for _ in range(250):
            seq += 1
            h = dict(p=[0, 1, -0.3], q=[0, 0, 0, 1], squeeze=0.0, trigger=0.35, tracked=True)
            await native.sample(
                dict(
                    seq=seq,
                    pTracked=True,
                    tracked=True,
                    left=h,
                    hand=h,
                    head=dict(p=[0, 1.6, 0], q=[0, 0, 0, 1]),
                )
            )
            if {"left", "right"} <= set(native.actual):
                break
            await asyncio.sleep(0.04)
        else:
            raise RuntimeError("no measured arm state during neutral warmup")
        for side in ("left", "right"):
            samples = []
            first = None
            for i in range(135):
                seq += 1
                grip = float(35 <= i < 115)
                dx = 0.03 * min(1, max(0, (i - 55) / 30))
                hand = dict(
                    p=[0, 1, -0.3 - dx], q=[0, 0, 0, 1], squeeze=grip, trigger=0.35, tracked=True
                )
                frame = dict(
                    seq=seq,
                    pTracked=True,
                    tracked=True,
                    head=dict(p=[0, 1.6, 0], q=[0, 0, 0, 1]),
                    left=dict(hand, squeeze=grip if side == "left" else 0),
                    hand=dict(hand, squeeze=grip if side == "right" else 0),
                )
                await native.sample(frame)
                row = native.snapshot()["commands"].get(side)
                if row and grip:
                    if i < 55:
                        first = row["value"]
                    if first:
                        samples.append(max(abs(a - b) for a, b in zip(first, row["value"])))
                await asyncio.sleep(0.04)
            report[side] = dict(samples=len(samples), max_angle_change_rad=max(samples or [0]))
        if reader.done():
            await reader
        for item in private_timing:
            timing[item["stamp_ns"]] = item
            faults = item.get("smoothing", {}).get("faults", {})
            if any(faults.values()):
                smoothing_faults.append(faults.copy())
        assert timing, "No private timing received"
        report["errors"] = native.errors
        report["smoothing_faults"] = smoothing_faults
        report["outputs"] = sorted(native.commands)
        report["timing_ms"] = {}
        for key in ("input_delay_ms", "solve_ms"):
            values = sorted(t[key] for t in timing.values() if t.get(key) is not None)
            if values:
                report["timing_ms"][key] = dict(
                    samples=len(values),
                    median=values[len(values) // 2],
                    p95=values[int((len(values) - 1) * 0.95)],
                    max=values[-1],
                )
        print(json.dumps(report, indent=2), flush=True)
        assert not native.errors and all(
            report[s]["max_angle_change_rad"] > 1e-4 for s in ("left", "right")
        )
        assert not smoothing_faults, smoothing_faults
        assert set(native.commands) == {"left", "right", "left_jaw", "right_jaw"}
    finally:
        if native.log:
            native.log.write("\nVERIFICATION_CLOSE_REQUESTED\n")
            native.log.flush()
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await native.close()


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path, help="New directory for logs")
    p.add_argument(
        "--external",
        action="store_true",
        help="Use an already isolated worker in /quest/verification/persistent/",
    )
    a = p.parse_args()
    asyncio.run(check(a.folder, a.external))
