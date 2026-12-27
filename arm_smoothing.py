"""ROS-free pose filtering and transactional, jerk-limited joint trajectories.

Positions use metres, rotations xyzw, joint angles radians, time seconds.
No prediction, joint wrapping, hardware I/O, or clutch policy lives here.
"""

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation


def array(value, size):
    result = np.asarray(value, dtype=float)
    if result.shape != (size,) or not np.isfinite(result).all():
        raise ValueError(f"expected {size} finite values")
    return result.copy()


def coefficient(cutoff, dt):
    return 1.0 / (1.0 + 1.0 / (2.0 * math.pi * cutoff * dt))


def load_config(path=None):
    path = path or os.environ.get("QUEST_ARM_SMOOTHING_CONFIG")
    path = Path(path) if path else Path(__file__).with_name("configs") / "arm_smoothing.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("version") != 2:
        raise ValueError("unsupported arm smoothing configuration")
    if os.environ.get("QUEST_ARM_SMOOTHING") == "0":
        config["enabled"] = False
    for field in ("enabled",):
        if type(config.get(field)) is not bool:
            raise ValueError(f"{field} must be boolean")
    for field in ("pose", "trajectory"):
        if type(config[field].get("enabled")) is not bool:
            raise ValueError(f"{field}.enabled must be boolean")
    return config


class PoseSmoother:
    """One Euro vector filter and its SO(3) shortest-arc counterpart.

    The derivative is computed only when a NEW input arrives. A single vector
    speed sets all three position coefficients, avoiding axis-dependent bends.
    """

    def __init__(self, config):
        self.config = config
        for name in ("position", "rotation"):
            c = config[name]
            for key in ("min_cutoff_hz", "max_cutoff_hz", "derivative_cutoff_hz"):
                if not math.isfinite(c[key]) or c[key] <= 0:
                    raise ValueError(f"invalid {name}.{key}")
            if (
                c["max_cutoff_hz"] < c["min_cutoff_hz"]
                or not math.isfinite(c["beta"])
                or c["beta"] < 0
            ):
                raise ValueError("invalid adaptive filter range")
        if not 0 < config["max_gap_s"] <= 1:
            raise ValueError("invalid pose max_gap_s")
        self.clear()

    def clear(self):
        self.time = self.raw_p = self.raw_q = self.p = self.q = None
        self.dp = np.zeros(3)
        self.dq = np.zeros(3)

    def reset(self, pose, now):
        pose = array(pose, 7)
        if not math.isfinite(now) or np.linalg.norm(pose[3:]) < 1e-9:
            raise ValueError("invalid pose seed")
        self.p = self.raw_p = pose[:3].copy()
        self.q = self.raw_q = Rotation.from_quat(pose[3:]).as_quat()
        self.dp = np.zeros(3)
        self.dq = np.zeros(3)
        self.time = now

    def _alpha(self, name, velocity, dt):
        c = self.config[name]
        cutoff = min(c["max_cutoff_hz"], c["min_cutoff_hz"] + c["beta"] * np.linalg.norm(velocity))
        return coefficient(cutoff, dt)

    def update(self, pose, now):
        pose = array(pose, 7)
        if not math.isfinite(now) or np.linalg.norm(pose[3:]) < 1e-9:
            raise ValueError("invalid pose")
        p, q = pose[:3], Rotation.from_quat(pose[3:]).as_quat()
        if self.time is None:
            self.reset(pose, now)
            return np.r_[self.p, self.q]
        dt = now - self.time
        if dt <= 0:
            return np.r_[self.p, self.q]  # duplicates do not advance the filter
        if dt > self.config["max_gap_s"]:
            self.reset(pose, now)
            return np.r_[self.p, self.q]
        # Rotation vectors express shortest-arc world-frame increments, including q/-q.
        angular = (Rotation.from_quat(q) * Rotation.from_quat(self.raw_q).inv()).as_rotvec() / dt
        for name, current, raw in (
            ("position", "dp", (p - self.raw_p) / dt),
            ("rotation", "dq", angular),
        ):
            a = coefficient(self.config[name]["derivative_cutoff_hz"], dt)
            setattr(self, current, getattr(self, current) + a * (raw - getattr(self, current)))
        self.p = self.p + self._alpha("position", self.dp, dt) * (p - self.p)
        previous_q = self.q.copy()
        rotation = Rotation.from_quat(previous_q)
        delta = (Rotation.from_quat(q) * rotation.inv()).as_rotvec()
        self.q = (
            Rotation.from_rotvec(self._alpha("rotation", self.dq, dt) * delta) * rotation
        ).as_quat()
        if np.dot(self.q, previous_q) < 0:
            self.q = -self.q
        self.raw_p, self.raw_q, self.time = p.copy(), q.copy(), now
        return np.r_[self.p, self.q]


@dataclass
class JointState:
    position: np.ndarray
    velocity: np.ndarray
    acceleration: np.ndarray
    time: float
    mode: str = "following"
    elapsed_s: float = 0.0
    step_s: float = 0.0


class RevalidationRequired(ValueError):
    """Recoverable: wait for fresh, consistent feedback; never latch this fault."""


class JointTrajectory:
    """Seven-DoF local Ruckig replanning, committed only after publication.

    Carries the last SENT q/v/a. Normal ticks use elapsed time; late ticks advance
    one nominal motion tick rather than replaying elapsed wall time. Long gaps
    require fresh, settled feedback before rebuilding the motion state. No joint
    position limits, position clipping, or cloud waypoints are used here.
    """

    def __init__(self, config, limits):
        from ruckig import InputParameter, Ruckig, RuckigError, Synchronization, Trajectory

        self.error_type = RuckigError
        self.config = config
        self.vmax = array(limits["max_velocity"], 7)
        self.amax = array(limits["max_acceleration"], 7)
        self.jmax = array(limits["max_jerk"], 7)
        if any(np.any(v <= 0) for v in (self.vmax, self.amax, self.jmax)):
            raise ValueError("invalid motion derivative limits")
        for key in (
            "nominal_step_s",
            "late_after_s",
            "revalidate_after_s",
            "input_max_age_s",
            "feedback_max_age_s",
            "settled_velocity_rad_s",
        ):
            if not math.isfinite(config[key]) or config[key] <= 0:
                raise ValueError("invalid trajectory " + key)
        if not config["nominal_step_s"] <= config["late_after_s"] < config["revalidate_after_s"]:
            raise ValueError("invalid trajectory timing")
        self.otg, self.input, self.trajectory = Ruckig(7), InputParameter(7), Trajectory(7)
        self.input.max_velocity = self.vmax.tolist()
        self.input.max_acceleration = self.amax.tolist()
        self.input.max_jerk = self.jmax.tolist()
        self.input.target_acceleration = [0.0] * 7
        self.input.target_velocity = [0.0] * 7
        # Teleoperation continually replaces the endpoint. Forcing all joints
        # to arrive together makes small noisy joints delay otherwise smooth ones.
        # They share publication times, but each joint has its own bounded profile.
        self.input.synchronization = Synchronization.No
        self.state = None

    def clear(self):
        self.state = None

    def reset(self, position, now):
        position = array(position, 7)
        if not math.isfinite(now):
            raise ValueError("invalid trajectory clock")
        self.state = JointState(position, np.zeros(7), np.zeros(7), now)

    def propose(self, target, now, *, measured_position=None, measured_velocity=None):
        target = array(target, 7)
        previous = self.state
        if previous is None:
            raise ValueError("trajectory requires an explicit published-position seed")
        dt = now - previous.time
        if not math.isfinite(dt) or dt <= 0:
            raise ValueError("non-monotonic trajectory clock")
        mode = "following"
        step = dt
        if dt > self.config["late_after_s"] + 1e-9:
            mode = "late"
            step = self.config["nominal_step_s"]
        if dt > self.config["revalidate_after_s"] + 1e-9:
            if measured_position is None or measured_velocity is None:
                raise RevalidationRequired("waiting for fresh position and velocity after gap")
            measured_position = array(measured_position, 7)
            measured_velocity = array(measured_velocity, 7)
            # Relative consistency check, NOT an absolute joint angle range.
            # Keep the last command position to prevent a discontinuous target jump.
            if np.any(abs(measured_position - previous.position) > self.vmax * step):
                raise RevalidationRequired("waiting for measured state to settle near last command")
            if np.any(abs(measured_velocity) > self.config["settled_velocity_rad_s"]):
                raise RevalidationRequired("waiting for settled measured velocity after gap")
            previous = JointState(previous.position, np.zeros(7), np.zeros(7), previous.time)
            mode = "resynced"
        self.input.current_position = previous.position.tolist()
        self.input.current_velocity = previous.velocity.tolist()
        self.input.current_acceleration = previous.acceleration.tolist()
        self.input.target_position = target.tolist()
        try:
            result = self.otg.calculate(self.input, self.trajectory)
        except self.error_type as exc:
            raise ValueError("Ruckig could not construct a bounded trajectory") from exc
        if int(result) < 0:
            raise ValueError(f"Ruckig calculation failed: {result}")
        p, v, a = (array(x, 7) for x in self.trajectory.at_time(step))
        if np.any(np.abs(v) > self.vmax + 1e-7) or np.any(np.abs(a) > self.amax + 1e-7):
            raise ValueError("trajectory output exceeds configured limits")
        return JointState(p, v, a, now, mode, dt, step)

    def commit(self, proposal):
        self.state = proposal


class MotionFilter:
    """Keep the vendor filter warm, bypass its output only during shaped motion."""

    def __init__(self, original, enabled):
        self.original, self.enabled = original, enabled

    def __call__(self, now, target):
        filtered = self.original(now, target)
        return target if self.enabled() else filtered
