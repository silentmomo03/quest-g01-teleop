"""Short native recording with simulated headset absence; never publishes robot commands."""

import asyncio
import json
import time

from quest_native_input import NativeVRInput
from verification._recording import new_manager, recording_args


async def main(root):
    manager = new_manager(root)
    manager.description = "摘下头显恢复验收：合成输入，仅录制静止机器人，不用于训练"
    adapter = NativeVRInput()
    seq = 0
    owner = "before-removal"

    def observe(y=False):
        nonlocal seq
        seq += 1
        hand = dict(
            p=[0.0, 1.0, -0.3],
            q=[0.0, 0.0, 0.0, 1.0],
            tracked=True,
            squeeze=0.0,
            trigger=0.0,
            buttons=[0.0] * 6,
            axes=[0.0] * 4,
        )
        sample = dict(
            seq=seq,
            pTracked=True,
            left=dict(hand, buttons=[0.0, 0.0, 0.0, 0.0, 0.0, float(y)]),
            hand=hand,
        )
        manager.observe(owner, sample, adapter.update(sample, time.monotonic()), time.time_ns())

    try:
        manager.attach(owner)
        observe(True)
        await manager.job
        assert manager.phase == "recording", manager.snapshot()
        uid = manager.uid
        manager.meta.update(test_only=True, input_source="synthetic_validation_no_ros_publish")
        await manager._persist()
        for _ in range(20):
            observe()
            await asyncio.sleep(0.05)
        manager.pause_input(owner, "visibility")
        await asyncio.sleep(0.2)
        frames = manager.frames
        await manager.detach(owner)
        await asyncio.sleep(2)
        status = await manager.dlb.query(uid)
        assert status["status"] == "RECORDING", status
        assert manager.frames == frames, "headset absence must not generate input frames"
        owner = "after-removal"
        seq = 0
        adapter = NativeVRInput()
        manager.attach(owner)
        observe(True)  # A held Y on reconnect must not stop the existing episode.
        assert manager.uid == uid and manager.phase == "recording"
        for _ in range(20):
            observe()
            await asyncio.sleep(0.05)
        observe(True)
        await manager.job
        assert manager.phase in ("saved", "saved_with_warnings"), manager.snapshot()
        folder = manager.root / uid
        report = json.loads((folder / "quest/alignment.json").read_text(encoding="utf-8"))
        events = [
            json.loads(line)
            for line in (folder / "quest/input_events.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        pauses = report["input_pauses"]
        assert pauses, report
        gap = next(p for p in pauses if p["reason"] == "visibility")
        camera_frames = [
            i for i, t in enumerate(report["reference_ns"]) if gap["start_ns"] <= t < gap["end_ns"]
        ]
        assert len(camera_frames) > 10, "native camera must continue across headset absence"
        assert all(report["indices"]["quest/received_ns"][i] == -1 for i in camera_frames)
        assert report["h5"]["state/joint/position"]["shape"][0] > 0
        result = dict(
            uid=uid,
            state=manager.phase,
            input_frames=manager.frames,
            absence_input_frames=0,
            camera_frames_during_absence=len(camera_frames),
            pause=gap,
            events=events,
            native=report["native"],
            no_robot_commands_published=True,
        )
        (root / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await manager.detach(owner)
        await manager.close()


if __name__ == "__main__":
    args = recording_args(__doc__)
    asyncio.run(main(args.out))
