"""G01 vendor-runtime regression. Every actuator output is remapped to private topics.

Callbacks use synthetic inputs; no executor spins and no hardware command is sent.
"""

import argparse
import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from verification._private_ros import private_args, start_private

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--transport", action="store_true", help="Use a private ROS worker and local bridge"
    )
    args = parser.parse_args()

import numpy as np
import rclpy
from genie_msgs.msg import HeadState, MotorState, VRData, WaistState
from rosidl_runtime_py.set_message import set_message_fields
from vr_control_py.vr_arm_control import VRArmController

from copilot_teleop import CopilotTeleop
from quest_native_input import NativeVRInput
from quest_vr_control import QuestArms, QuestBody


class Sink:
    def __init__(self):
        self.rows = []

    def publish(self, msg):
        self.rows.append(copy.deepcopy(msg))


def frame():
    h = dict(
        p=[0.0, 1.0, -0.3],
        q=[0.0, 0.0, 0.0, 1.0],
        squeeze=0.0,
        trigger=0.3,
        tracked=True,
        buttons=[0.0] * 6,
        axes=[0.0] * 4,
    )
    return dict(pTracked=True, left=copy.deepcopy(h), hand=copy.deepcopy(h))


def message(adapter, row, t):
    packet = adapter.update(row, t)
    assert packet["reason"] is None, packet["reason"]
    msg = VRData()
    set_message_fields(msg, packet["message"])
    return msg


class ControlsTests(unittest.TestCase):
    def test_body_inputs_outputs_and_release(self):
        node = QuestBody(SimpleNamespace(left_arm_state="idle", right_arm_state="idle"))
        try:
            node.head_pub = Sink()
            node.waist_pub = Sink()
            node.wheel_pub = Sink()
            node.head_state_callback(
                HeadState(motor_states=[MotorState(position=0.0), MotorState(position=0.0)])
            )
            node.waist_state_callback(
                WaistState(motor_states=[MotorState(position=0.3), MotorState(position=0.2)])
            )
            adapter = NativeVRInput()
            row = frame()
            # Head works without stick click; forward/up and left/yaw signs.
            row["hand"]["axes"] = [0.0, 0.0, -1.0, -1.0]
            data = message(adapter, row, 0.0)
            before = copy.deepcopy(data)
            node.vr_callback(data)
            self.assertEqual(data, before)
            self.assertGreater(node.head_pub.rows[-1].position[0], 0.0)
            self.assertLess(node.head_pub.rows[-1].position[1], 0.0)
            row["hand"]["axes"] = [0.0] * 4
            n = len(node.head_pub.rows)
            node.vr_callback(message(adapter, row, 0.01))
            self.assertEqual(len(node.head_pub.rows), n)
            # Both directions of chassis and the release-to-zero contract.
            row["left"]["axes"] = [0.0, 0.0, -1.0, -1.0]
            node.vr_callback(message(adapter, row, 0.02))
            self.assertEqual(node.wheel_pub.rows[-1].twist.linear.x, 0.0)
            row["left"]["buttons"][3] = 1.0
            node.vr_callback(message(adapter, row, 0.03))
            self.assertGreater(node.wheel_pub.rows[-1].twist.linear.x, 0.0)
            self.assertGreater(node.wheel_pub.rows[-1].twist.angular.z, 0.0)
            row["left"]["axes"] = [0.0, 0.0, 1.0, 1.0]
            node.vr_callback(message(adapter, row, 0.04))
            self.assertLess(node.wheel_pub.rows[-1].twist.linear.x, 0.0)
            self.assertLess(node.wheel_pub.rows[-1].twist.angular.z, 0.0)
            row["left"]["buttons"][3] = 0.0
            node.vr_callback(message(adapter, row, 0.05))
            self.assertEqual(node.wheel_pub.rows[-1].twist.linear.x, 0.0)
            self.assertEqual(node.wheel_pub.rows[-1].twist.angular.z, 0.0)
            # Waist B alone, no grip, anchored to feedback on B press.
            row["hand"]["buttons"][5] = 1.0
            node.vr_callback(message(adapter, row, 0.06))
            initial = list(node.waist_pub.rows[-1].position)
            self.assertAlmostEqual(initial[0], 0.3)
            self.assertAlmostEqual(initial[1], 0.2)
            row["hand"]["p"] = [0.0, 1.1, -0.4]
            node.vr_callback(message(adapter, row, 0.07))
            self.assertAlmostEqual(node.waist_pub.rows[-1].position[1], 0.3)
            self.assertGreater(node.waist_pub.rows[-1].position[0], 0.3)
            row["hand"]["buttons"][5] = 0.0
            n = len(node.waist_pub.rows)
            node.vr_callback(message(adapter, row, 0.08))
            self.assertEqual(len(node.waist_pub.rows), n)
            self.assertEqual(node.waist_pub.rows[-1].name, ["joint_body_pitch", "joint_lift_body"])
        finally:
            node.destroy_node()

    def test_a_reset_edges_rebase_and_no_x_task_action(self):
        node = QuestArms()
        try:
            node.has_hal_data = node.has_init_ik = True
            node.current_left_q = np.zeros(7)
            node.current_right_q = np.zeros(7)
            node.left_record_pose = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0])
            node.right_record_pose = node.left_record_pose.copy()
            node.solver = SimpleNamespace(get_current_target=lambda part: (np.zeros(3), np.eye(3)))
            adapter = NativeVRInput()
            row = frame()
            with (
                patch.object(VRArmController, "vr_callback") as callback,
                patch.object(node, "start_reset", wraps=node.start_reset) as reset,
            ):
                node.vr_callback(message(adapter, row, 0.0))
                row["left"]["buttons"][4] = 1.0
                node.vr_callback(message(adapter, row, 0.01))
                self.assertEqual(reset.call_count, 0)
                self.assertEqual(
                    node.Mapping(*message(adapter, row, 0.02).vr_controller_states[:2]), "空"
                )
                row["left"]["buttons"][5] = 1.0
                node.vr_callback(message(adapter, row, 0.025))
                self.assertFalse(
                    callback.call_args.args[0].vr_controller_states[0].key_two,
                    "Y recording must not invoke vendor left-arm waist gating",
                )
                row["hand"]["buttons"][4] = 1.0
                node.vr_callback(message(adapter, row, 0.03))
                self.assertEqual(reset.call_count, 1)
                self.assertEqual(
                    (node.left_arm_state, node.right_arm_state), ("resetting", "resetting")
                )
                node.vr_callback(message(adapter, row, 0.04))
                self.assertEqual(reset.call_count, 1)
                # Completing reset while gripping must zero the next arm displacement.
                row["hand"]["squeeze"] = 1.0
                row["left"]["squeeze"] = 1.0
                node.vr_callback(message(adapter, row, 0.05))
                row["hand"]["p"][2] -= 0.15
                node.left_arm_state = node.right_arm_state = "idle"
                node.vr_callback(message(adapter, row, 0.06))
                delivered = callback.call_args.args[0].vr_controller_states[1]
                self.assertAlmostEqual(delivered.position.z, 0.0)
                row["hand"]["p"][2] -= 0.02
                node.vr_callback(message(adapter, row, 0.07))
                self.assertAlmostEqual(
                    callback.call_args.args[0].vr_controller_states[1].position.z, 0.02
                )
                row["hand"]["buttons"][4] = 0.0
                node.vr_callback(message(adapter, row, 0.08))
                row["hand"]["buttons"][4] = 1.0
                node.vr_callback(message(adapter, row, 0.09))
                self.assertEqual(reset.call_count, 2)
        finally:
            node.destroy_node()


async def check_transport(folder):
    native = CopilotTeleop(folder, live=False)
    samples = {name: [] for name in ("head_command", "waist_command", "wheel_command")}
    await start_private(native)
    monitor = None
    try:
        socket = await native.client.ws_connect("http://127.0.0.1:9090")
        for name in samples:
            await socket.send_json(dict(op="subscribe", topic=native.output + name, queue_length=1))

        async def receive():
            async for event in socket:
                row = json.loads(event.data)
                if row.get("op") == "publish":
                    samples[row["topic"].rsplit("/", 1)[1]].append(row["msg"])

        monitor = asyncio.create_task(receive())
        seq = 0

        async def send(row, count):
            nonlocal seq
            for _ in range(count):
                seq += 1
                await native.sample(dict(row, seq=seq, tracked=True))
                await asyncio.sleep(0.04)

        neutral = frame()
        for _ in range(100):
            await send(neutral, 1)
            if (
                native.controls.get("head_ready")
                and native.controls.get("waist_ready")
                and native.actual
            ):
                break
        else:
            raise AssertionError("private worker did not receive robot feedback")
        row = frame()
        row["left"]["buttons"][3] = 1.0
        row["left"]["axes"] = [0.0, 0.0, -0.5, -0.5]
        row["hand"]["axes"] = [0.0, 0.0, -0.5, -0.5]
        await send(row, 15)
        await send(neutral, 4)
        row = frame()
        row["hand"]["buttons"][5] = 1.0
        await send(row, 4)
        row["hand"]["p"][1] -= 0.02
        row["hand"]["p"][2] -= 0.02
        await send(row, 12)
        await send(neutral, 4)
        row = frame()
        row["hand"]["buttons"][4] = 1.0
        await send(row, 12)
        assert native.controls.get("resetting"), native.controls
        await send(neutral, 55)
        assert not native.controls.get("resetting"), native.controls
        assert not native.errors, native.errors
        assert all(samples.values()), {k: len(v) for k, v in samples.items()}
        assert any(
            r["twist"]["linear"]["x"] > 0 and r["twist"]["angular"]["z"] > 0
            for r in samples["wheel_command"]
        )
        assert samples["wheel_command"][-1]["twist"]["linear"]["x"] == 0
        assert (
            len(native.commands["left"]["value"]) == 7
            and len(native.commands["right"]["value"]) == 7
        )
        print(
            json.dumps(
                dict(
                    private_output_prefix=native.output,
                    counts={k: len(v) for k, v in samples.items()},
                    head_last=samples["head_command"][-1]["position"],
                    waist_first=samples["waist_command"][0]["position"],
                    waist_last=samples["waist_command"][-1]["position"],
                    controls=native.controls,
                    errors=native.errors,
                ),
                indent=2,
            )
        )
    finally:
        if monitor:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass
        await native.close()


if __name__ == "__main__":
    if args.transport:
        with tempfile.TemporaryDirectory(prefix="quest-controls-") as folder:
            asyncio.run(check_transport(Path(folder)))
        raise SystemExit(0)
    rclpy.init(args=private_args("/quest/verification/controls/"))
    try:
        result = unittest.main(argv=["check_controls"], exit=False, verbosity=2).result
        if not result.wasSuccessful():
            raise SystemExit(1)
    finally:
        rclpy.shutdown()
