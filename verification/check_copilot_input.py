"""Round trip VRData on a private verification topic; never publish to a control topic."""

import argparse
import asyncio
from uuid import uuid4

from aiohttp import ClientSession

from copilot_vr_input import CopilotVRInput


async def check():
    topic = "/quest/verification/vr_data_" + uuid4().hex
    url = "ws://127.0.0.1:9090"
    async with (
        ClientSession() as client,
        client.ws_connect(url) as reader,
        client.ws_connect(url) as writer,
    ):
        await reader.send_json(
            dict(op="subscribe", topic=topic, type="genie_msgs/msg/VRData", queue_length=1)
        )
        relay = CopilotVRInput(writer, topic)
        await relay.advertise()
        await asyncio.sleep(0.5)

        def sample(seq, grip, z):
            hand = dict(
                p=[0.0, 1.0, z], q=[0.0, 0.0, 0.0, 1.0], squeeze=grip, trigger=0.35, tracked=True
            )
            return dict(
                seq=seq,
                pTracked=True,
                tracked=True,
                left=hand,
                hand=dict(hand, squeeze=0.0),
                head=dict(p=[0.0, 1.6, 0.0], q=[0.0, 0.0, 0.0, 1.0]),
            )

        async def observed():
            while True:
                msg = await reader.receive_json(timeout=4)
                if msg.get("op") == "status" and msg.get("level") == "error":
                    raise RuntimeError(msg["msg"])
                if msg.get("op") == "publish" and msg.get("topic") == topic:
                    return msg["msg"]

        for seq, grip, z in ((1, 0.0, -0.3), (2, 1.0, -0.3), (4, 1.0, -0.34)):
            if seq == 4:
                await asyncio.sleep(0.45)
            converted = await relay.sample(sample(seq, grip, z))
            got = await observed()
            assert got["header"] == converted["message"]["header"]
            h = got["vr_controller_states"][0]
            assert h["hand_trig"] == grip and h["index_trig"] == 0.35
            assert abs(h["position"]["z"] - (0.04 if seq == 4 else 0.0)) < 1e-6
        assert await relay.sample(sample(3, 1.0, -0.8)) is None
        await relay.release()
        assert (await observed())["vr_controller_states"][0]["hand_trig"] == 0
        print(
            "ROS VRData round trip passed: 450 ms gap, omitted/late sequence, held anchor, release"
        )


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    asyncio.run(check())
