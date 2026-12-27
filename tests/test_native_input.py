import copy
import math
import struct
import tempfile
import unittest
from pathlib import Path

from native_vr_records import packets
from quest_motion import robot_axes, robot_rotation
from quest_native_input import (
    NativeVRInput,
    heading_alignment,
    pico_position,
    pico_rotation,
    rotate,
)


def sample(grip=0.0):
    hand = {
        "p": [0.1, 1.0, -0.3],
        "q": [0.0, 0.0, 0.0, 1.0],
        "tracked": True,
        "emulated": False,
        "squeeze": grip,
        "trigger": 0.4,
    }
    return {"pTracked": True, "left": copy.deepcopy(hand), "hand": copy.deepcopy(hand)}


class NativeInputTests(unittest.TestCase):
    def test_b_waist_without_grip_and_arm_resume(self):
        adapter = NativeVRInput()
        row = sample()
        adapter.update(row, 0)
        row["hand"]["buttons"] = [0, 0, 0, 0, 0, 1]
        first = adapter.update(row, 0.01)["message"]["vr_controller_states"][1]
        self.assertEqual(first["position"], dict(x=0.0, y=0.0, z=0.0))
        row["hand"]["p"] = [0.1, 1.12, -0.5]
        moved = adapter.update(row, 0.02)["message"]["vr_controller_states"][1]
        self.assertAlmostEqual(moved["position"]["y"], 0.12)
        self.assertAlmostEqual(moved["position"]["z"], 0.2)
        self.assertEqual(moved["hand_trig"], 0.0)
        row["hand"]["squeeze"] = 1.0
        adapter.update(row, 0.03)
        row["hand"]["buttons"][5] = 0
        resumed = adapter.update(row, 0.04)["message"]["vr_controller_states"][1]
        self.assertEqual(resumed["position"], dict(x=0.0, y=0.0, z=0.0))
        row["hand"]["p"][2] -= 0.03
        self.assertAlmostEqual(
            adapter.update(row, 0.05)["message"]["vr_controller_states"][1]["position"]["z"], 0.03
        )
        row["hand"]["buttons"][5] = 1
        self.assertEqual(
            adapter.update(row, 0.06)["message"]["vr_controller_states"][1]["position"],
            dict(x=0.0, y=0.0, z=0.0),
        )
        adapter.stop()
        self.assertIsNone(adapter.waist_anchor)

    def test_complete_viewer_pose_and_touch_controls(self):
        half = math.sqrt(0.5)
        adapter = NativeVRInput(alignment_xyzw=(0.0, -half, 0.0, half))
        frame = sample()
        frame["head"] = {"p": [1.0, 1.6, 0.0], "q": [0.0, half, 0.0, half]}
        for seq, (x, y) in enumerate(
            ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0), (0.0, 0.0))
        ):
            pressed = float(seq < 3)
            frame["left"].update(
                axes=[0.9, 0.9, x, y], buttons=[0.0, 0.0, 0.0, pressed, pressed, 0.0]
            )
            frame["hand"].update(
                axes=[0.0, 0.0, -x, -y], buttons=[0.0, 0.0, 0.0, 0.0, 0.0, pressed]
            )
            packet = adapter.update(frame, seq * 0.01, wall_ns=2_000_000_003)
            self.assertIsNone(packet["reason"])
            self.assertEqual(
                packet["message"]["header"],
                {"frame_id": "vr_frame", "stamp": {"sec": 2, "nanosec": 3}},
            )
            left, right, head = packet["message"]["vr_controller_states"]
            self.assertEqual(
                (left["axis_x"], left["axis_y"], right["axis_x"], right["axis_y"]), (x, -y, -x, y)
            )
            self.assertEqual(
                (left["key_one"], left["key_two"], left["axis_click"]),
                (bool(pressed), False, bool(pressed)),
            )
            self.assertEqual(
                (right["key_one"], right["key_two"], right["axis_click"]),
                (False, bool(pressed), False),
            )
            for key, value in zip("xyz", (0.0, 1.6, -1.0)):
                self.assertAlmostEqual(head["position"][key], value)
            self.assertAlmostEqual(head["orientation"]["w"], 1.0)
        frame["left"]["axes"][2] = 2.0
        stopped = adapter.update(frame, 0.05)
        self.assertEqual(stopped["reason"], "invalid_gamepad_range")
        self.assertFalse(
            any(
                h["key_one"] or h["axis_click"] or h["axis_x"]
                for h in stopped["message"]["vr_controller_states"]
            )
        )

    def test_clutch_release_independent_and_no_double_scale(self):
        adapter = NativeVRInput()
        self.assertFalse(adapter.update(sample(1), 0)["active"])
        adapter.update(sample(), 0.01)
        first = adapter.update(sample(1), 0.02)
        self.assertEqual(first["active"], ["left", "right"])
        moved = sample(1)
        moved["left"]["p"][2] -= 0.2
        moved["hand"]["squeeze"] = 0.0
        result = adapter.update(moved, 0.03)
        hands = result["message"]["vr_controller_states"]
        self.assertEqual(result["active"], ["left"])
        self.assertAlmostEqual(hands[0]["position"]["z"], 0.2)
        self.assertEqual(hands[1]["orientation"]["w"], 1.0)
        self.assertEqual(
            [(s["name"], s["id"]) for s in hands], [("left", 0), ("right", 1), ("head", 2)]
        )

    def test_reflection_rotation_consistency(self):
        # Independent change-of-basis property: rotate first vs transform first.
        for axis in [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]:
            for angle in [-1.2, 0.3, 1.1]:
                q = (*[a * math.sin(angle / 2) for a in axis], math.cos(angle / 2))
                v = (0.3, -0.5, 0.7)
                a = pico_position(rotate(q, v))
                # Unity's left-handed quaternion components describe the reflected rotation.
                b = rotate(pico_rotation(q), pico_position(v))
                for x, y in zip(a, b):
                    self.assertAlmostEqual(x, y)
                p = pico_position(v)
                native = (p[2], -p[0], p[1])
                self.assertEqual(native, robot_axes(v))
                x, y, z, w = pico_rotation(q)
                native_q = (-z, x, -y, w)
                for a, b in zip(native_q, robot_rotation(q)):
                    self.assertAlmostEqual(a, b)

    def test_tracking_loss_release_and_regrip(self):
        adapter = NativeVRInput()
        adapter.update(sample(), 0)
        adapter.update(sample(1), 0.01)
        bad = sample(1)
        bad["left"]["tracked"] = False
        result = adapter.update(bad, 0.02)
        self.assertEqual(result["active"], [])
        self.assertEqual(
            [s["index_trig"] for s in result["message"]["vr_controller_states"][:2]], [0.4, 0.4]
        )
        self.assertFalse(adapter.update(sample(1), 0.03)["active"])
        adapter.update(sample(), 0.04)
        self.assertTrue(adapter.update(sample(1), 0.05)["active"])
        self.assertEqual(adapter.stop("session_closed")["reason"], "session_closed")
        self.assertFalse(adapter.update(sample(1), 0.22)["active"])

    def test_invalid_input_does_not_leave_one_arm_active(self):
        adapter = NativeVRInput()
        adapter.update(sample(), 0)
        adapter.update(sample(1), 0.01)
        bad = sample(1)
        bad["hand"]["p"][0] = float("nan")
        self.assertFalse(adapter.update(bad, 0.02)["active"])
        self.assertFalse(adapter.update(sample(1), 0.03)["active"])

    def test_untracked_idle_hand_does_not_block_other_hand(self):
        adapter = NativeVRInput()
        value = sample()
        value["left"] = None
        adapter.update(value, 0)
        value["hand"]["squeeze"] = 1.0
        self.assertEqual(adapter.update(value, 0.01)["active"], ["right"])
        value["left"] = sample(1)["left"]
        self.assertEqual(adapter.update(value, 0.02)["active"], ["right"])

    def test_calibrated_heading(self):
        yaw = math.pi / 2
        adapter = NativeVRInput(alignment_xyzw=(0.0, -math.sin(yaw / 2), 0.0, math.cos(yaw / 2)))
        adapter.update(sample(), 0)
        adapter.update(sample(1), 0.01)
        moved = sample(1)
        moved["left"]["p"][0] -= 0.2
        p = adapter.update(moved, 0.02)["message"]["vr_controller_states"][0]["position"]
        self.assertAlmostEqual(p["x"], 0.0)
        self.assertAlmostEqual(p["z"], 0.2)

    def test_heading_rejects_grips_missing_tracking_and_vertical_head(self):
        value = sample()
        value["head"] = {"q": [0.0, 0.0, 0.0, 1.0]}
        self.assertEqual(heading_alignment(value), (0.0, 0.0, 0.0, 1.0))
        bad = copy.deepcopy(value)
        bad["left"]["squeeze"] = 1
        with self.assertRaisesRegex(ValueError, "松开"):
            heading_alignment(bad)
        bad = copy.deepcopy(value)
        bad["hand"]["tracked"] = False
        with self.assertRaisesRegex(ValueError, "定位"):
            heading_alignment(bad)
        bad = copy.deepcopy(value)
        bad["head"]["q"] = [math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)]
        with self.assertRaisesRegex(ValueError, "平视"):
            heading_alignment(bad)

    def test_record_parser_rejects_truncation_and_trailing_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "input.pbdat"
            valid = struct.pack("<Q5Q", 1, 10, 11, 12, 13, 3) + b"abc"
            p.write_bytes(valid)
            self.assertEqual(list(packets(p)), [([10, 11, 12, 13], b"abc")])
            for raw in [valid[:-1], valid + b"x", valid[:20]]:
                p.write_bytes(raw)
                with self.assertRaises(ValueError):
                    list(packets(p))


if __name__ == "__main__":
    unittest.main()
