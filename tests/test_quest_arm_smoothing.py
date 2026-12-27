"""Test actual QuestArms hooks against a minimal vendor API contract.

No ROS or IK is simulated as experimental evidence. These tests check wiring,
publication gating, and unchanged clutch/reset delegation only.
"""

import ast
import copy
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
from scipy.spatial.transform import Rotation

from arm_smoothing import (
    JointTrajectory,
    MotionFilter,
    PoseSmoother,
    RevalidationRequired,
    array,
    load_config,
)
from quest_motion import inv, mul


class FactoryContract:
    def __init__(self):
        self.published = []
        self.errors = []
        self.callbacks = []
        self.arm_command_freq = 100.0
        self.TRIGGER_THRESHOLD = 0.8
        self.left_arm_state = self.right_arm_state = "idle"
        self.left_operation_mode = self.right_operation_mode = "idle"
        self.left_wrench_warning = self.right_wrench_warning = False
        self.has_hal_data = self.has_init_ik = True
        self.left_record_pose = np.array([0.3, 0.2, 0.4, 0, 0, 0, 1.0])
        self.right_record_pose = np.array([0.3, -0.2, 0.4, 0, 0, 0, 1.0])
        self.current_left_q = np.array([0, 0, 0, -0.8, 0, 0, 0.0])
        self.current_right_q = -self.current_left_q
        self.left_filter = self.right_filter = lambda t, q: np.asarray(q) * 0.9

    def create_publisher(self, *args):
        return NS(publish=lambda *a: None)

    def get_logger(self):
        return NS(error=self.errors.append)

    def compute_target_pose(self, h, ref):
        return np.r_[ref[:3] + 1.3 * np.array([h.position.z, -h.position.x, h.position.y]), ref[3:]]

    def publish_joint_angles(self, left, right):
        if not (self.left_wrench_warning or self.right_wrench_warning):
            self.published.append((np.array(left), np.array(right)))

    def vr_callback(self, data):
        self.callbacks.append(data)

    def joint_state_callback(self, msg):
        self.current_left_q = np.asarray(msg.position[:7])
        self.current_right_q = np.asarray(msg.position[7:])

    def start_reset(self, side):
        self.left_arm_state = self.right_arm_state = "resetting"


def controller(side="left", grip=1.0, x=0.0, y=0.0, z=0.0):
    return NS(
        name=side,
        hand_trig=grip,
        key_one=False,
        key_two=False,
        position=NS(x=x, y=y, z=z),
        orientation=NS(x=0, y=0, z=0, w=1),
    )


class HookTests(unittest.TestCase):
    def setUp(self):
        self.now = 1.0
        self.config = load_config()
        clock = NS(monotonic=lambda: self.now, time_ns=lambda: int(self.now * 1e9))
        self.namespace = dict(
            VRArmController=FactoryContract,
            JointTrajectory=JointTrajectory,
            PoseSmoother=PoseSmoother,
            MotionFilter=MotionFilter,
            load_config=lambda: copy.deepcopy(self.config),
            RevalidationRequired=RevalidationRequired,
            array=array,
            np=np,
            time=clock,
            copy=copy,
            String=NS,
            Rotation=Rotation,
            mul=mul,
            inv=inv,
        )
        tree = ast.parse(
            (Path(__file__).resolve().parents[1] / "quest_vr_control.py").read_text(
                encoding="utf-8"
            )
        )
        cls = next(x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == "QuestArms")
        exec(
            compile(ast.Module(body=[cls], type_ignores=[]), "quest_vr_control.py", "exec"),
            self.namespace,
        )
        self.cls = self.namespace["QuestArms"]

    def ready(self):
        node = self.cls()
        node.publish_joint_angles(node.current_left_q, node.current_right_q)
        node.left_operation_mode = node.right_operation_mode = "operation"
        self.fresh(node)
        return node

    def fresh(self, node, *, positions=None, velocity=None):
        node.pose_sample_time = self.now
        node.input_stamp_ns = int(self.now * 1e9)
        if positions is None:
            positions = np.r_[node.last_sent["left"], node.last_sent["right"]]
        if velocity is None:
            velocity = [0.0] * 14
        stamp = NS(sec=int(self.now), nanosec=int(round((self.now - int(self.now)) * 1e9)))
        node.joint_state_callback(
            NS(position=list(positions), velocity=velocity, header=NS(stamp=stamp))
        )

    def test_filter_works_after_factory_coordinate_mapping_and_scale(self):
        node = self.cls()
        node.pose_sample_time = self.now
        ref = node.left_record_pose
        baseline = FactoryContract.compute_target_pose(node, controller(z=0.1), ref)
        actual = node.compute_target_pose(controller(z=0.1), ref)
        self.assertGreater(actual[0], ref[0])
        self.assertLess(actual[0], baseline[0])
        np.testing.assert_array_equal(actual[1:], baseline[1:])
        self.assertIsNone(node.pose_smoothers["right"].time)

    def test_disabled_mode_preserves_original_pose_and_output(self):
        self.config["enabled"] = False
        node = self.cls()
        h = controller(z=0.1)
        np.testing.assert_array_equal(
            node.compute_target_pose(h, node.left_record_pose),
            FactoryContract.compute_target_pose(node, h, node.left_record_pose),
        )
        node.publish_joint_angles(node.current_left_q, node.current_right_q)
        np.testing.assert_array_equal(node.published[-1][0], node.current_left_q)
        self.assertFalse(node.joint_trajectories)

    def test_both_sides_commit_only_after_successful_publication(self):
        node = self.ready()
        self.now += 0.01
        left = node.current_left_q.copy()
        left[0] = 0.3
        right = node.current_right_q.copy()
        right[0] = -0.2
        node.publish_joint_angles(left, right)
        self.assertEqual(len(node.published), 2)
        for side, i in (("left", 0), ("right", 1)):
            np.testing.assert_array_equal(
                node.joint_trajectories[side].state.position, node.published[-1][i]
            )
        previous = {s: node.joint_trajectories[s].state for s in ("left", "right")}
        self.now += 0.01
        right[0] = float("nan")
        node.publish_joint_angles(left, right)
        self.assertEqual(len(node.published), 3)
        self.assertIsNot(node.joint_trajectories["left"].state, previous["left"])
        np.testing.assert_array_equal(node.published[-1][1], previous["right"].position)
        self.assertTrue(node.motion_faults["right"])

    def test_force_guard_does_not_advance_and_reset_uses_vendor_output(self):
        node = self.ready()
        self.now += 0.01
        goal = node.current_left_q.copy()
        goal[0] = 0.2
        node.left_wrench_warning = True
        node.publish_joint_angles(goal, node.current_right_q)
        self.assertEqual(len(node.published), 1)
        self.assertIsNone(node.joint_trajectories["left"].state)
        node.left_wrench_warning = False
        node.left_arm_state = node.right_arm_state = "resetting"
        node.publish_joint_angles(goal, node.current_right_q)
        np.testing.assert_array_equal(node.published[-1][0], goal)
        np.testing.assert_array_equal(node.left_filter(self.now, goal), goal * 0.9)

    def test_grip_and_b_bindings_are_forwarded_unchanged(self):
        node = self.cls()
        for grip in (0.79, 0.81, 0.0, 1.0):
            left = controller("left", grip)
            right = controller("right", grip)
            right.key_two = True
            msg = NS(vr_controller_states=[left, right], header=NS(stamp=NS(sec=1, nanosec=0)))
            node.vr_callback(msg)
            received = node.callbacks[-1].vr_controller_states
            self.assertEqual([h.hand_trig for h in received], [grip, grip])
            self.assertTrue(received[1].key_two)
            self.assertEqual(node.TRIGGER_THRESHOLD, 0.8)

    def test_normal_motion_bypasses_only_its_own_vendor_filter(self):
        node = self.ready()
        node.right_operation_mode = "idle"
        q = node.current_left_q
        np.testing.assert_array_equal(node.left_filter(1.0, q), q)
        np.testing.assert_array_equal(node.right_filter(1.0, q), q * 0.9)

    def test_late_cycle_automatically_continues_with_fresh_state(self):
        node = self.ready()
        self.now += 0.01
        node.publish_joint_angles(node.current_left_q, node.current_right_q)
        self.now += 0.061136
        self.fresh(node)
        goal = node.current_left_q.copy()
        goal[0] += 0.2
        node.publish_joint_angles(goal, node.current_right_q)
        self.assertEqual(len(node.published), 3)
        self.assertFalse(any(node.motion_faults.values()))
        self.assertEqual(node.motion_status["left"]["mode"], "late")
        self.now += 0.01
        self.fresh(node)
        node.publish_joint_angles(goal, node.current_right_q)
        self.assertEqual(node.motion_status["left"]["mode"], "following")

    def test_stale_feedback_holds_then_recovers_without_regrip(self):
        node = self.ready()
        self.now += 0.01
        node.publish_joint_angles(node.current_left_q, node.current_right_q)
        self.now += 0.25
        old = node.published[-1]
        node.publish_joint_angles(node.current_left_q + 0.1, node.current_right_q - 0.1)
        np.testing.assert_array_equal(node.published[-1][0], old[0])
        self.assertEqual(node.motion_status["left"]["mode"], "waiting_state")
        self.assertFalse(any(node.motion_faults.values()))
        self.fresh(node)
        node.publish_joint_angles(node.current_left_q + 0.1, node.current_right_q - 0.1)
        self.assertEqual(node.motion_status["left"]["mode"], "resynced")
        self.assertFalse(any(node.motion_faults.values()))

    def test_old_feedback_and_invalid_feedback_cannot_look_fresh(self):
        node = self.ready()
        old = node.feedback_time
        self.now += 0.02
        stamp = NS(sec=0, nanosec=1)
        node.joint_state_callback(
            NS(position=[0.0] * 14, velocity=[0.0] * 14, header=NS(stamp=stamp))
        )
        self.assertEqual(node.feedback_time, old)
        node.joint_state_callback(
            NS(position=[float("nan")] * 14, velocity=[], header=NS(stamp=stamp))
        )
        self.assertIsNone(node.feedback_time)

    def test_velocity_fallback_and_publisher_failure_do_not_commit(self):
        from unittest.mock import patch

        node = self.ready()
        self.now += 0.01
        self.fresh(node, velocity=[])
        np.testing.assert_allclose(node.feedback_velocity, 0)
        node.publish_joint_angles(node.current_left_q, node.current_right_q)
        previous = {s: node.joint_trajectories[s].state for s in ("left", "right")}
        self.now += 0.01
        self.fresh(node)
        with patch.object(
            FactoryContract,
            "publish_joint_angles",
            side_effect=RuntimeError("publisher unavailable"),
        ):
            with self.assertRaises(RuntimeError):
                node.publish_joint_angles(node.current_left_q, node.current_right_q)
        for s in previous:
            self.assertIs(node.joint_trajectories[s].state, previous[s])

    def test_long_gap_revalidation_is_per_side_and_recovers_automatically(self):
        node = self.ready()
        self.now += 0.01
        node.publish_joint_angles(node.current_left_q, node.current_right_q)
        self.now += 0.25
        measured = np.r_[node.last_sent["left"] + 0.2, node.last_sent["right"]]
        self.fresh(node, positions=measured)
        left = node.last_sent["left"].copy()
        left[0] += 0.1
        right = node.last_sent["right"].copy()
        right[0] -= 0.1
        node.publish_joint_angles(left, right)
        self.assertEqual(node.motion_status["left"]["mode"], "waiting_state")
        self.assertEqual(node.motion_status["right"]["mode"], "resynced")
        self.assertFalse(any(node.motion_faults.values()))
        self.now += 0.01
        self.fresh(node)
        node.publish_joint_angles(left, right)
        self.assertEqual(node.motion_status["left"]["mode"], "resynced")
        self.assertEqual(node.motion_status["right"]["mode"], "following")

    def test_source_age_is_checked_even_when_callback_just_arrived(self):
        node = self.ready()
        self.now += 0.01
        node.input_stamp_ns = int((self.now - 0.5) * 1e9)
        node.pose_sample_time = self.now
        node.publish_joint_angles(node.current_left_q + 0.1, node.current_right_q)
        self.assertEqual(node.motion_status["left"]["reason"], "waiting for fresh VR input")
        np.testing.assert_array_equal(node.published[-1][0], node.current_left_q)
        self.fresh(node)
        node.feedback_stamp_ns = int((self.now - 0.5) * 1e9)
        node.feedback_time = self.now
        node.publish_joint_angles(node.current_left_q + 0.1, node.current_right_q)
        self.assertEqual(node.motion_status["left"]["reason"], "waiting for fresh joint feedback")


if __name__ == "__main__":
    unittest.main()
