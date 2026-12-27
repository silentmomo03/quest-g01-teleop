"""Inject scheduler gaps into an isolated controller; all actuator routes private."""

import asyncio
import copy
import json
import sys
import time
from pathlib import Path

from verification._private_ros import private_args, start_private


def node_main():
    if len(sys.argv) < 3 or sys.argv[3:] != private_args(sys.argv[2]):
        raise ValueError("Internal worker requires a complete private ROS mapping")
    del sys.argv[1:3]
    import quest_vr_control as control

    original = control.QuestArms

    class ProbeArms(original):
        def __init__(self):
            super().__init__()
            self.probe_ticks = 0

        def solve_and_publish(self):
            if self.left_operation_mode == "operation" and self.right_operation_mode == "operation":
                self.probe_ticks += 1
                delay = {50: 0.061136, 100: 0.15, 150: 0.25, 200: 0.5}.get(self.probe_ticks)
                if delay:
                    print("INJECTED_GAP", delay, flush=True)
                    time.sleep(delay)
            super().solve_and_publish()

    control.QuestArms = ProbeArms
    control.main()


async def check(folder):
    from aiohttp import ClientSession

    from copilot_teleop import CopilotTeleop

    folder.mkdir(parents=True, exist_ok=False)
    native = CopilotTeleop(folder, live=False)
    topic = native.output + "timing"
    timing = []
    async with ClientSession() as client:
        async with client.ws_connect("http://127.0.0.1:9090") as monitor:
            await monitor.send_json(
                dict(op="subscribe", topic=topic, type="std_msgs/msg/String", queue_length=1)
            )

            async def read():
                async for event in monitor:
                    if event.type.name != "TEXT":
                        continue
                    row = json.loads(event.data)
                    if row.get("op") == "publish":
                        timing.append(json.loads(row["msg"]["data"]))

            reader = asyncio.create_task(read())
            try:
                await start_private(native, inject_gaps=True)
                seq = 0

                async def send(grip, z=-0.3):
                    nonlocal seq
                    seq += 1
                    h = dict(
                        p=[0.0, 1.0, z],
                        q=[0.0, 0.0, 0.0, 1.0],
                        squeeze=grip,
                        trigger=0.0,
                        tracked=True,
                    )
                    await native.sample(
                        dict(
                            seq=seq,
                            pTracked=True,
                            tracked=True,
                            left=copy.deepcopy(h),
                            hand=h,
                            head=dict(p=[0.0, 1.6, 0.0], q=[0.0, 0.0, 0.0, 1.0]),
                        )
                    )
                    await asyncio.sleep(0.02)

                for _ in range(75):
                    await send(0.0)
                assert {"left", "right"} <= set(native.actual), "no measured arm state"
                # Static target during interruptions: physical robot is NOT following
                # these private commands, so a moving private target cannot validate rebase.
                for _ in range(250):
                    await send(1.0)
                for i in range(100):
                    await send(1.0, -0.3 - 0.01 * min(i / 50, 1))
                assert timing, "no private timing received"
                assert not native.errors, native.errors
                assert not any(any(t["smoothing"]["faults"].values()) for t in timing), timing[-1]
                last = timing[-1]["smoothing"]
                for side in ("left", "right"):
                    assert last["counts"][side]["late"] >= 2, last
                    assert last["counts"][side]["resynced"] >= 2, last
                    assert last["status"][side]["mode"] in ("following", "late"), last
                report = dict(
                    private_output_prefix=native.output,
                    timing_samples=len(timing),
                    smoothing=last,
                    errors=native.errors,
                    injected_gaps_s=[0.061136, 0.15, 0.25, 0.5],
                )
                (folder / "recovery-result.json").write_text(json.dumps(report, indent=2) + "\n")
                print(json.dumps(report, indent=2), flush=True)
                for _ in range(5):
                    await send(0.0)
            finally:
                if native.log:
                    native.log.write("\nVERIFICATION_CLOSE_REQUESTED\n")
                    native.log.flush()
                await native.close()
                reader.cancel()
                try:
                    await reader
                except asyncio.CancelledError:
                    pass


if __name__ == "__main__":
    if sys.argv[1:2] == ["--node"]:
        node_main()
    else:
        import argparse

        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("folder", type=Path, help="New directory for logs and recovery report")
        args = parser.parse_args()
        asyncio.run(check(args.folder))
