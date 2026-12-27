"""Record a short native ODC episode; synthetic Quest input is saved only, never published."""

import asyncio
import json
import time
import zipfile

from quest_native_input import NativeVRInput
from recording_data import export_episode
from verification._recording import new_manager, recording_args


async def main(root):
    manager = new_manager(root)
    manager.description = "自动验收样本：合成 Quest 输入，机器人静止，不用于训练"
    manager.attach("offline-test")
    adapter = NativeVRInput()
    seq = 0

    def observe(y):
        nonlocal seq
        seq += 1
        h = dict(
            p=[0.0, 1.0, -0.3],
            q=[0.0, 0.0, 0.0, 1.0],
            tracked=True,
            squeeze=0.0,
            trigger=0.0,
            buttons=[0.0] * 6,
            axes=[0.0] * 4,
        )
        row = dict(
            seq=seq,
            pTracked=True,
            left=dict(h, buttons=[0.0, 0.0, 0.0, 0.0, 0.0, float(y)]),
            hand=h,
        )
        manager.observe("offline-test", row, adapter.update(row, time.monotonic()), time.time_ns())

    try:
        observe(True)
        await manager.job
        assert manager.phase == "recording", manager.snapshot()
        manager.meta["test_only"] = True
        manager.meta["input_source"] = "synthetic_validation_no_ros_publish"
        await manager._persist()
        for _ in range(65):
            observe(False)
            await asyncio.sleep(0.05)
        observe(True)
        await manager.job
        assert manager.phase in ("saved", "saved_with_warnings"), manager.snapshot()
        folder = manager.root / manager.uid
        index = json.loads((folder / "quest/alignment.json").read_text(encoding="utf-8"))
        assert index["streams"]["quest/received_ns"]["count"] >= 60
        assert index["native"]["data_validate"]["validate"], index["native"]
        assert index["cameras"]["head_color"]["frames"] > 0
        assert index["h5"]["state/joint/position"]["shape"][0] > 0
        await manager.annotate(manager.uid, "unmarked", manager.description)
        target = manager.export_root / (manager.uid + ".zip")
        await asyncio.to_thread(export_episode, folder, target)
        with zipfile.ZipFile(target) as z:
            assert z.testzip() is None
            assert manager.uid + "/record/raw_joints.h5" in z.namelist()
            assert manager.uid + "/quest/input.jsonl" in z.namelist()
        print(
            json.dumps(
                dict(
                    uid=manager.uid,
                    status=manager.phase,
                    frames=manager.frames,
                    cameras=index["cameras"],
                    native=index["native"],
                    warnings=index["warnings"],
                    export_bytes=target.stat().st_size,
                    export=str(target),
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        await manager.detach("offline-test")
        await manager.close()


if __name__ == "__main__":
    args = recording_args(__doc__)
    asyncio.run(main(args.out))
