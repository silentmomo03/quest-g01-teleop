"""Quest bindings around the installed Copilot arm, gripper and body controllers."""

import copy
import json
import time
from pathlib import Path

import ik_solver
import numpy as np
import rclpy
import yaml
from geometry_msgs.msg import TwistStamped
from rclpy.executors import SingleThreadedExecutor
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from scipy.spatial.transform import Rotation
from sensor_msgs.msg import JointState
from std_msgs.msg import String
from vr_control_py.vr_arm_control import VRArmController
from vr_control_py.vr_body_control import VRBodyController
from vr_control_py.vr_gripper_control import VRGripperController

from arm_smoothing import (
    JointTrajectory,
    MotionFilter,
    PoseSmoother,
    RevalidationRequired,
    array,
    load_config,
)
from quest_motion import inv, mul


class QuestArms(VRArmController):
    def __init__(self):
        super().__init__()
        self.timing = self.create_publisher(String, "/quest/copilot/timing", 1)
        self.last_timing = 0.0
        self.input_delay_ms = None
        self.a_down = False
        self.reset_rebase = False
        self.arm_origins = [None, None]
        self.smoothing_config = load_config()
        self.smoothing_enabled = self.smoothing_config["enabled"]
        self.pose_smoothers = {}
        self.joint_trajectories = {}
        self.pose_references = {s: None for s in ("left", "right")}
        self.last_sent = {s: None for s in ("left", "right")}
        self.motion_faults = {s: None for s in ("left", "right")}
        self.pose_sample_time = None
        self.input_stamp_ns = None
        self.feedback_time = None
        self.feedback_stamp_ns = None
        self.feedback_position = None
        self.feedback_velocity = None
        self.motion_status = {s: dict(mode="idle") for s in ("left", "right")}
        self.motion_counts = {s: dict(late=0, resynced=0) for s in ("left", "right")}
        if self.smoothing_enabled:
            for side in ("left", "right"):
                if self.smoothing_config["pose"]["enabled"]:
                    self.pose_smoothers[side] = PoseSmoother(self.smoothing_config["pose"])
                if self.smoothing_config["trajectory"]["enabled"]:
                    self.joint_trajectories[side] = JointTrajectory(
                        self.smoothing_config["trajectory"], self.smoothing_config["limits"][side]
                    )
                    original = getattr(self, side + "_filter")
                    setattr(
                        self,
                        side + "_filter",
                        MotionFilter(original, lambda s=side: self._shaping(s)),
                    )

    def _shaping(self, side):
        return (
            side in self.joint_trajectories
            and getattr(self, side + "_arm_state") != "resetting"
            and getattr(self, side + "_operation_mode") == "operation"
        )

    def _clear_motion(self, side):
        # State hygiene at EXISTING boundaries; no clutch thresholds or reset policy changes.
        if side in self.pose_smoothers:
            self.pose_smoothers[side].clear()
        if side in self.joint_trajectories:
            self.joint_trajectories[side].clear()
        self.pose_references[side] = None
        self.motion_faults[side] = None
        self.motion_status[side] = dict(mode="idle")

    def joint_state_callback(self, msg):
        now = time.monotonic()
        try:
            q = array(msg.position, 14)
            stamp = msg.header.stamp.sec * 10**9 + msg.header.stamp.nanosec
            if self.feedback_stamp_ns is not None and stamp <= self.feedback_stamp_ns:
                return
            velocity = None
            if len(msg.velocity) == 14:
                try:
                    velocity = array(msg.velocity, 14)
                except ValueError:
                    pass
            if velocity is None and self.feedback_position is not None:
                dt = (stamp - self.feedback_stamp_ns) / 1e9
                if 0.001 <= dt <= 0.1:
                    velocity = (q - self.feedback_position) / dt
        except (ValueError, TypeError, AttributeError):
            self.feedback_time = None
            return
        self.feedback_position = q
        self.feedback_velocity = velocity
        self.feedback_time = now
        self.feedback_stamp_ns = stamp
        super().joint_state_callback(msg)

    def _state_ages(self, now):
        def age(received, stamp):
            if received is None or stamp is None:
                return None
            source = (time.time_ns() - stamp) / 1e9
            elapsed = now - received
            if source < 0 or elapsed < 0:
                return None
            return max(source, elapsed)

        return age(self.pose_sample_time, self.input_stamp_ns), age(
            self.feedback_time, self.feedback_stamp_ns
        )

    def _hold_side(self, side, reason, *, hard=False):
        if hard:
            self.motion_faults[side] = reason
            if side in self.joint_trajectories:
                self.joint_trajectories[side].clear()
            self.get_logger().error(side + " 手臂平滑暂停，请松握重新接管：" + reason)
        self.motion_status[side].update(mode="fault" if hard else "waiting_state", reason=reason)
        q = self.last_sent[side]
        if q is None:
            q = getattr(self, "current_" + side + "_q")
        return array(q, 7)

    def compute_target_pose(self, controller, record_pose):
        target = super().compute_target_pose(controller, record_pose)
        side = controller.name
        if side not in self.pose_smoothers:
            return target
        smoother = self.pose_smoothers[side]
        now = self.pose_sample_time
        if now is None:
            now = time.monotonic()
        reference = array(record_pose, 7)
        previous = self.pose_references[side]
        if previous is None or not np.allclose(reference, previous, rtol=0, atol=1e-10):
            # Vendor recovery can change record_pose while the grip stays held.
            # Start at its new reference rather than blending unrelated frames.
            smoother.reset(reference, now - 1.0 / self.arm_command_freq)
            self.pose_references[side] = reference
        try:
            return smoother.update(target, now)
        except ValueError as exc:
            self.motion_faults[side] = str(exc)
            return reference

    def publish_joint_angles(self, left_q, right_q):
        if not self.smoothing_enabled:
            return super().publish_joint_angles(left_q, right_q)
        # The original publisher gates BOTH arms on a force warning. Do not
        # advance a trajectory for a command that will never be sent.
        if self.left_wrench_warning or self.right_wrench_warning:
            for side in ("left", "right"):
                if side in self.joint_trajectories:
                    self.joint_trajectories[side].clear()
                self.motion_status[side] = dict(mode="force_block")
            return super().publish_joint_angles(left_q, right_q)
        if left_q is None or right_q is None:
            return
        now = time.monotonic()
        input_age, feedback_age = self._state_ages(now)
        config = self.smoothing_config["trajectory"]
        candidates = {}
        proposals = {}
        for index, (side, target) in enumerate((("left", left_q), ("right", right_q))):
            trajectory = self.joint_trajectories.get(side)
            gap = (
                None
                if trajectory is None or trajectory.state is None
                else now - trajectory.state.time
            )
            self.motion_status[side] = dict(
                mode="idle", elapsed_s=gap, input_age_s=input_age, feedback_age_s=feedback_age
            )
            try:
                if self.motion_faults[side]:
                    candidates[side] = self._hold_side(side, self.motion_faults[side])
                    self.motion_status[side]["mode"] = "fault"
                    continue
                candidates[side] = array(target, 7)
                if self._shaping(side):
                    if input_age is None or input_age > config["input_max_age_s"]:
                        raise RevalidationRequired("waiting for fresh VR input")
                    if feedback_age is None or feedback_age > config["feedback_max_age_s"]:
                        raise RevalidationRequired("waiting for fresh joint feedback")
                    if trajectory.state is None:
                        seed = self.last_sent[side]
                        if seed is None:
                            seed = getattr(self, "current_" + side + "_q")
                        trajectory.reset(seed, now - 1.0 / self.arm_command_freq)
                    sl = slice(index * 7, (index + 1) * 7)
                    velocity = (
                        None if self.feedback_velocity is None else self.feedback_velocity[sl]
                    )
                    proposals[side] = trajectory.propose(
                        target,
                        now,
                        measured_position=self.feedback_position[sl],
                        measured_velocity=velocity,
                    )
                    candidates[side] = proposals[side].position
                elif trajectory is not None:
                    trajectory.clear()
            except RevalidationRequired as exc:
                candidates[side] = self._hold_side(side, str(exc))
            except (ValueError, RuntimeError) as exc:
                try:
                    candidates[side] = self._hold_side(side, str(exc), hard=True)
                except (ValueError, TypeError):
                    return  # no finite hold position exists
        super().publish_joint_angles(candidates["left"], candidates["right"])
        for side, proposal in proposals.items():
            self.joint_trajectories[side].commit(proposal)
            self.motion_status[side].update(
                mode=proposal.mode, elapsed_s=proposal.elapsed_s, step_s=proposal.step_s
            )
            if proposal.mode in self.motion_counts[side]:
                self.motion_counts[side][proposal.mode] += 1
        self.last_sent = {s: q.copy() for s, q in candidates.items()}

    def vr_callback(self, data):
        if len(data.vr_controller_states) < 2:
            return
        raw = data
        data = copy.deepcopy(raw)
        # Left Y belongs to episode recording, not the vendor's left-arm waist clutch.
        data.vr_controller_states[0].key_two = False
        pressed = bool(raw.vr_controller_states[1].key_one)
        reset_edge = pressed and not self.a_down
        self.a_down = pressed
        resetting = self.left_arm_state == "resetting" or self.right_arm_state == "resetting"
        if self.reset_rebase and not resetting:
            for side, part in (
                ("left", ik_solver.RobotPart.LEFT_ARM),
                ("right", ik_solver.RobotPart.RIGHT_ARM),
            ):
                p, r = self.solver.get_current_target(part)
                pose = getattr(self, side + "_record_pose")
                pose[:3] = p
                pose[3:] = Rotation.from_matrix(r).as_quat()
            self.arm_origins = [copy.deepcopy(h) for h in raw.vr_controller_states[:2]]
            self.reset_rebase = False
        for i, h in enumerate(data.vr_controller_states[:2]):
            side = ("left", "right")[i]
            if (
                h.hand_trig <= self.TRIGGER_THRESHOLD
                or h.key_two
                or getattr(self, side + "_arm_state") == "resetting"
            ):
                self._clear_motion(side)
            if h.hand_trig <= self.TRIGGER_THRESHOLD or h.key_two:
                self.arm_origins[i] = None
            origin = self.arm_origins[i]
            if origin is not None:
                for axis in "xyz":
                    setattr(
                        h.position, axis, getattr(h.position, axis) - getattr(origin.position, axis)
                    )
                q = mul(
                    tuple(getattr(h.orientation, a) for a in "xyzw"),
                    inv(tuple(getattr(origin.orientation, a) for a in "xyzw")),
                )
                for a, v in zip("xyzw", q):
                    setattr(h.orientation, a, v)
        stamp = data.header.stamp
        self.input_stamp_ns = stamp.sec * 10**9 + stamp.nanosec
        self.input_delay_ms = (time.time_ns() - stamp.sec * 10**9 - stamp.nanosec) / 1e6
        self.pose_sample_time = time.monotonic()
        super().vr_callback(data)
        if reset_edge and self.has_hal_data and self.has_init_ik and not resetting:
            self.current_state = "takeover"
            self.pub_prepare_left_q = self.current_left_q.copy()
            self.pub_prepare_right_q = self.current_right_q.copy()
            self.start_reset("both")
            self.reset_rebase = True
            for side in ("left", "right"):
                self._clear_motion(side)

    def create_subscription(self, msg_type, topic, callback, qos_profile, **kwargs):
        if topic == "/remote/vr_data" or topic.startswith("/hal/"):
            qos_profile = QoSProfile(
                depth=1,
                reliability=ReliabilityPolicy.BEST_EFFORT,
                durability=DurabilityPolicy.VOLATILE,
            )
        return super().create_subscription(msg_type, topic, callback, qos_profile, **kwargs)

    def solve_and_publish(self):
        # The vendor timer logs every idle startup tick. Keep its existing
        # no-feedback behavior without filling the service log at 100 Hz.
        if self.has_hal_data and self.has_init_ik:
            start = time.perf_counter()
            super().solve_and_publish()
            for side in ("left", "right"):
                if (
                    getattr(self, side + "_operation_mode") != "operation"
                    or getattr(self, side + "_arm_state") == "resetting"
                ):
                    self._clear_motion(side)
            elapsed = (time.perf_counter() - start) * 1000
            if time.monotonic() - self.last_timing >= 0.2:
                self.last_timing = time.monotonic()
                self.timing.publish(
                    String(
                        data=json.dumps(
                            dict(
                                stamp_ns=time.time_ns(),
                                input_delay_ms=self.input_delay_ms,
                                solve_ms=elapsed,
                                smoothing=dict(
                                    enabled=self.smoothing_enabled,
                                    faults=self.motion_faults,
                                    status=self.motion_status,
                                    counts=self.motion_counts,
                                ),
                            )
                        )
                    )
                )

    def StateMachineTransition(self, event):
        # The current product is manual teleoperation. Model inference and episode
        # recording are connected in a later stage, outside the pose callback.
        if event == "侧键":
            self.current_state = "takeover"
        return self.current_state

    def Mapping(self, left, right):
        # A is handled above, X belongs to the panel. Never invoke task/record HTTP actions.
        if left.hand_trig > self.TRIGGER_THRESHOLD or right.hand_trig > self.TRIGGER_THRESHOLD:
            return "侧键" if self.current_state != "takeover" else "空"
        return "空"


def stick_velocity(axis, dead_zone, maximum):
    """Proportional speed outside the installed chassis dead zone."""
    if abs(axis) <= dead_zone:
        return 0.0
    return max(-1.0, min(1.0, axis)) * maximum


class QuestBody(VRBodyController):
    def __init__(self, arms):
        self.arms = arms
        super().__init__()
        config = yaml.safe_load(
            Path("/home/agi/app/share/teleop_it/config/devices/chassis.yaml").read_text()
        )
        self.chassis_config = config
        self.wheel_pub = self.create_publisher(TwistStamped, "/mbc/wheel_command", 1)
        self.controls_pub = self.create_publisher(String, "/quest/copilot/controls", 1)
        self.linear = self.angular = 0.0
        self.b_down = False
        self.head_moving = False
        self.waist_target = None
        self.create_timer(0.2, self.publish_controls)

    def create_subscription(self, msg_type, topic, callback, qos_profile, **kwargs):
        if topic == "/remote/vr_data" or topic.startswith("/hal/"):
            qos_profile = QoSProfile(
                depth=1,
                reliability=ReliabilityPolicy.BEST_EFFORT,
                durability=DurabilityPolicy.VOLATILE,
            )
        return super().create_subscription(msg_type, topic, callback, qos_profile, **kwargs)

    def vr_callback(self, data):
        if len(data.vr_controller_states) < 2:
            return
        data = copy.deepcopy(data)
        left, right = data.vr_controller_states[:2]
        c = self.chassis_config
        self.linear = (
            stick_velocity(left.axis_y, c["Bspline"]["linear"]["dead_zone"], c["max_linear_speed"])
            if left.axis_click
            else 0.0
        )
        self.angular = (
            stick_velocity(
                -left.axis_x, c["Bspline"]["angular"]["dead_zone"], c["max_angular_speed"]
            )
            if left.axis_click
            else 0.0
        )
        wheel = TwistStamped()
        wheel.header.stamp = self.get_clock().now().to_msg()
        wheel.header.frame_id = "base_link"
        wheel.twist.linear.x = self.linear
        wheel.twist.angular.z = self.angular
        self.wheel_pub.publish(wheel)
        # This is an internal copy for the vendor body API; raw grip/button data stays intact.
        right.axis_click = (
            abs(right.axis_x) > self.dead_zone_threshold
            or abs(right.axis_y) > self.dead_zone_threshold
        )
        right.hand_trig = 1.0 if right.key_two else 0.0
        if self.has_head_state and self.has_waist_state:
            if right.key_two and not self.b_down:
                self.record_waist_position = [self.waist_lift_value, self.waist_pitch_value]
            super().vr_callback(data)
            if self.enable_waist_control:
                self.waist_target = list(self.current_waist_position)
            self.b_down = bool(right.key_two)
            self.head_moving = bool(right.axis_click)

    def publish_controls(self):
        self.controls_pub.publish(
            String(
                data=json.dumps(
                    dict(
                        resetting=self.arms.left_arm_state == "resetting"
                        or self.arms.right_arm_state == "resetting",
                        linear=self.linear,
                        angular=self.angular,
                        head=list(self.current_head_position),
                        waist=self.waist_target or list(self.current_waist_position),
                        waist_active=self.b_down,
                        head_active=self.head_moving,
                        head_ready=self.has_head_state,
                        waist_ready=self.has_waist_state,
                    )
                )
            )
        )


class QuestGrippers(VRGripperController):
    def create_subscription(self, msg_type, topic, callback, qos_profile, **kwargs):
        if topic == "/remote/vr_data":
            qos_profile = QoSProfile(
                depth=1,
                reliability=ReliabilityPolicy.BEST_EFFORT,
                durability=DurabilityPolicy.VOLATILE,
            )
        return super().create_subscription(msg_type, topic, callback, qos_profile, **kwargs)

    def __init__(self):
        super().__init__()
        self.outputs = {
            s: self.create_publisher(JointState, f"/wbc/{s}_ee_command", 10)
            for s in ("left", "right")
        }

    def vr_callback(self, data):
        super().vr_callback(data)
        if self.state != "takeover":
            return
        for side, value in zip(("left", "right"), self.joint_state.position):
            msg = JointState()
            msg.header = self.joint_state.header
            msg.name = ["gripper"]
            msg.position = [value]
            self.outputs[side].publish(msg)


def main():
    rclpy.init()
    arms = grippers = body = None
    executor = SingleThreadedExecutor()
    try:
        arms = QuestArms()
        grippers = QuestGrippers()
        body = QuestBody(arms)
        executor.add_node(arms)
        executor.add_node(grippers)
        executor.add_node(body)
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        executor.shutdown()
        for node in (body, grippers, arms):
            if node is not None:
                node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
