import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import WSMsgType

from copilot_teleop import CopilotTeleop
from copilot_vr_input import CopilotVRInput


class NativeInputContinuity(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_frame_and_release_keep_session_usable(self):
        sent = []

        class Socket:
            async def send_json(self, row):
                sent.append(copy.deepcopy(row))

        relay = CopilotVRInput(Socket(), "/quest/test")

        def sample(seq, grip, z):
            h = dict(p=[0, 1, z], q=[0, 0, 0, 1], squeeze=grip, trigger=0.3, tracked=True)
            return dict(seq=seq, pTracked=True, tracked=True, left=h, hand=h)

        await relay.sample(sample(1, 0, -0.3), now=0)
        await relay.sample(sample(2, 1, -0.3), now=0.01)
        out = await relay.sample(sample(4, 1, -0.35), now=0.6)
        self.assertAlmostEqual(out["message"]["vr_controller_states"][0]["position"]["z"], 0.05)
        count = len(sent)
        self.assertIsNone(await relay.sample(sample(3, 1, -0.9), now=0.61))
        self.assertEqual(len(sent), count)
        await relay.release()
        await relay.sample(sample(5, 0, -0.35), now=0.7)
        await relay.sample(sample(6, 1, -0.35), now=0.71)
        out = await relay.sample(sample(7, 1, -0.37), now=0.72)
        self.assertAlmostEqual(out["message"]["vr_controller_states"][0]["position"]["z"], 0.02)

    async def test_private_topic_names_and_original_output_destinations(self):
        diagnostic = CopilotTeleop(Path("/tmp/123-native-session"))
        self.assertEqual(diagnostic.input, "/quest/copilot/session_123_native_session/vr_data")
        self.assertTrue(diagnostic.output.startswith("/quest/verification/"))
        live = CopilotTeleop(Path("/tmp/123-native-session"), live=True)
        self.assertEqual(live.output, "/wbc/")

    async def test_feedback_uses_source_time_and_rejects_older_samples(self):
        native = CopilotTeleop(Path("/tmp/feedback-test"), live=True)

        def event(topic, msg):
            return SimpleNamespace(
                type=WSMsgType.TEXT, data=json.dumps(dict(op="publish", topic=topic, msg=msg))
            )

        def stamp(ns):
            return {"stamp": {"sec": 0, "nanosec": ns}}

        rows = [
            event(
                "/hal/neck_state",
                dict(header=stamp(200), motor_states=[{"position": 0.1}, {"position": 0.2}]),
            ),
            event(
                "/hal/neck_state",
                dict(header=stamp(100), motor_states=[{"position": 9.0}, {"position": 9.0}]),
            ),
            event("/wbc/head_command", dict(header=stamp(210), position=[0.3, 0.4])),
            event(
                "/hal/waist_state",
                dict(header=stamp(220), motor_states=[{"position": 0.5}, {"position": 0.25}]),
            ),
            event(
                "/hal/arm_joint_state",
                dict(
                    header=stamp(230),
                    name=[f"{s}_arm_joint{i}" for s in ("left", "right") for i in range(1, 8)],
                    position=list(range(14)),
                ),
            ),
        ]

        class Socket:
            def __aiter__(self):
                return self

            async def __anext__(self):
                if not rows:
                    raise StopAsyncIteration
                return rows.pop(0)

        native.socket = Socket()
        await native.receive()
        self.assertEqual(native.actual["head"], dict(value=[0.1, 0.2], stamp_ns=200))
        self.assertEqual(native.commands["head"]["value"], [0.3, 0.4])
        self.assertEqual(native.actual["waist"]["value"], [0.5, 0.25])
        self.assertEqual(native.actual["left"]["value"], list(range(7)))
        self.assertEqual(native.actual["right"]["value"], list(range(7, 14)))
