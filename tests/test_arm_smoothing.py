"""Numerical contracts for motion stages 1/2; no ROS or hardware required."""

import copy
import math
import unittest

import numpy as np
from scipy.spatial.transform import Rotation

from arm_smoothing import (
    JointTrajectory,
    MotionFilter,
    PoseSmoother,
    RevalidationRequired,
    load_config,
)


class PoseTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config()
        self.seed = np.array([0.3, 0.2, 0.4, 0, 0, 0, 1.0])

    def test_stationary_noise_and_dynamic_lag(self):
        f = PoseSmoother(self.config["pose"])
        f.reset(self.seed, 0)
        raw = []
        out = []
        for i in range(1, 1001):
            t = i / 100
            p = self.seed.copy()
            p[0] += 0.001 * math.sin(2 * math.pi * 15 * t)
            raw.append(p[0])
            out.append(f.update(p, t)[0])
        self.assertLess(np.std(out[100:]), 0.45 * np.std(raw[100:]))
        f = PoseSmoother(self.config["pose"])
        f.reset(self.seed, 0)
        for i in range(1, 201):
            p = self.seed.copy()
            p[0] += 0.2 * i / 100
            q = f.update(p, i / 100)
        self.assertLess((p[0] - q[0]) / 0.2, 0.025)

    def test_quaternion_sign_shortest_arc_and_unit_length(self):
        f = PoseSmoother(self.config["pose"])
        f.reset(self.seed, 0)
        previous = f.q.copy()
        for i in range(1, 100):
            q = Rotation.from_rotvec([0, 0, 0.01 * i]).as_quat() * (-1 if i % 2 else 1)
            out = f.update(np.r_[self.seed[:3], q], i * 0.01)
            self.assertAlmostEqual(np.linalg.norm(out[3:]), 1.0)
            self.assertGreater(np.dot(previous, out[3:]), 0)
            previous = out[3:]
        a = Rotation.from_euler("z", 179, degrees=True).as_quat()
        b = Rotation.from_euler("z", -179, degrees=True).as_quat()
        f.reset(np.r_[self.seed[:3], a], 2.0)
        out = f.update(np.r_[self.seed[:3], b], 2.01)
        angle = (Rotation.from_quat(out[3:]) * Rotation.from_quat(a).inv()).magnitude()
        self.assertLess(angle, math.radians(2.01))

    def test_variable_dt_duplicate_invalid_and_gap(self):
        f = PoseSmoother(self.config["pose"])
        f.reset(self.seed, 0)
        p = self.seed.copy()
        p[0] += 0.1
        out = f.update(p, 0.012)
        np.testing.assert_array_equal(f.update(p, 0.012), out)
        np.testing.assert_array_equal(f.update(p, 0.011), out)
        np.testing.assert_allclose(f.update(p, 0.5), p)
        for value in (float("nan"), float("inf")):
            bad = p.copy()
            bad[0] = value
            with self.assertRaises(ValueError):
                f.update(bad, 0.51)
        f.clear()
        self.assertIsNone(f.time)

    def test_rotation_equivariance_and_independent_arms(self):
        a = PoseSmoother(self.config["pose"])
        b = PoseSmoother(self.config["pose"])
        transform = Rotation.from_euler("xyz", [0.3, 0.6, -0.4])
        for i in range(100):
            p = np.array([0.3, 0.2, 0.4]) + 0.03 * np.sin(i * 0.1) * np.array([1, 2, 3])
            q = Rotation.from_rotvec([0, 0, i * 0.01])
            x = a.update(np.r_[p, q.as_quat()], i * 0.01)
            y = b.update(np.r_[transform.apply(p), (transform * q).as_quat()], i * 0.01)
            np.testing.assert_allclose(y[:3], transform.apply(x[:3]), atol=1e-12)
            self.assertLess(
                (
                    Rotation.from_quat(y[3:]) * (transform * Rotation.from_quat(x[3:])).inv()
                ).magnitude(),
                1e-10,
            )
        old = b.p.copy()
        a.clear()
        np.testing.assert_array_equal(b.p, old)


class TrajectoryTests(unittest.TestCase):
    def setUp(self):
        self.c = load_config()
        self.q = np.array([0.0, 0.0, 0.0, -0.8, 0.0, 0.0, 0.0])
        self.f = JointTrajectory(self.c["trajectory"], self.c["limits"]["left"])
        self.f.reset(self.q, 0.0)

    def test_reversal_step_limits_and_settling(self):
        now = 0.0
        previous_a = np.zeros(7)
        for i in range(700):
            dt = (0.008, 0.01, 0.012)[i % 3]
            now += dt
            goal = self.q.copy()
            goal[0] = 0.4 if i < 150 else -0.3 if i < 350 else 0.0
            candidate = self.f.propose(goal, now)
            self.assertLessEqual(max(abs(candidate.velocity)), 1.5 + 1e-7)
            self.assertLessEqual(max(abs(candidate.acceleration)), 8.0 + 1e-7)
            self.assertTrue(
                np.all(abs(candidate.acceleration - previous_a) / dt <= self.f.jmax + 1e-5)
            )
            previous_a = candidate.acceleration.copy()
            self.f.commit(candidate)
        np.testing.assert_allclose(self.f.state.position, self.q, atol=1e-7)
        self.assertLess(max(abs(self.f.state.velocity)), 1e-5)

    def test_proposal_is_transactional_and_errors_never_advance(self):
        original = self.f.state
        target = self.q.copy()
        target[0] = 0.2
        candidate = self.f.propose(target, 0.01)
        self.assertIs(self.f.state, original)

        self.assertGreater(candidate.position[0], 0)
        for t in (0.0, float("nan")):
            with self.assertRaises(ValueError):
                self.f.propose(target, t)
            self.assertIs(self.f.state, original)
        for x in (float("nan"), float("inf")):
            bad = target.copy()
            bad[0] = x
            with self.assertRaises(ValueError):
                self.f.propose(bad, 0.01)
        self.assertIs(self.f.state, original)

    def test_smooth_motion_lag_does_not_exceed_four_control_cycles(self):
        for i in range(1, 201):
            target = self.q.copy()
            target[0] = 0.2 * i * 0.01
            proposal = self.f.propose(target, i * 0.01)
            self.f.commit(proposal)
        self.assertGreaterEqual(target[0] - proposal.position[0], 0.0)
        self.assertLess((target[0] - proposal.position[0]) / 0.2, 0.04)

    def test_former_position_bound_does_not_clip_or_wrap(self):
        q = self.q.copy()
        q[0] = 3.0
        self.f.reset(q, 0.0)
        for i in range(1, 201):
            target = q.copy()
            target[0] = 3.3 if i < 100 else 2.9
            candidate = self.f.propose(target, i * 0.01)
            self.f.commit(candidate)
            if i == 99:
                self.assertGreater(candidate.position[0], 3.1)
        self.assertGreater(self.f.state.position[0], 2.8)

    def test_old_seed_and_elbow_boundaries_are_accepted(self):
        q = self.q.copy()
        q[5] = 1.662147
        self.f.reset(q, 0)
        np.testing.assert_array_equal(self.f.state.position, q)
        right = JointTrajectory(self.c["trajectory"], self.c["limits"]["right"])
        q = np.zeros(7)
        q[3] = 0.06
        right.reset(q, 0)
        for i in range(1, 301):
            target = q.copy()
            target[3] = 0.049 if i < 150 else 0.06
            p = right.propose(target, i * 0.01)
            right.commit(p)
            if i == 149:
                self.assertAlmostEqual(p.position[3], 0.049, places=7)
        self.assertAlmostEqual(p.position[3], 0.06, places=7)
        self.assertNotIn("min_position", self.c["limits"]["right"])
        self.assertFalse(hasattr(right, "lower"))

    def test_late_cycles_resume_without_latching_or_replaying_gap(self):
        target = self.q.copy()
        target[0] = 0.8
        now = 0.0
        for dt in [0.01] * 10 + [0.061136, 0.01, 0.1, 0.01, 0.15, 0.01, 0.2, 0.01]:
            now += dt
            old = self.f.state
            p = self.f.propose(target, now)
            expected_step = 0.01 if dt > 0.05 else dt
            self.assertLessEqual(max(abs(p.position - old.position)), 1.5 * expected_step + 1e-8)
            self.assertTrue(
                np.all(abs(p.acceleration - old.acceleration) <= self.f.jmax * expected_step + 1e-7)
            )
            self.assertAlmostEqual(p.elapsed_s, dt)
            self.f.commit(p)
        self.assertEqual(self.f.state.mode, "following")

    def test_long_gap_waits_for_consistency_then_rebases_automatically(self):
        target = self.q.copy()
        target[0] = 0.2
        original = self.f.state
        for kw in (
            {},
            {"measured_position": self.q + 1.0, "measured_velocity": np.zeros(7)},
            {"measured_position": self.q, "measured_velocity": np.ones(7)},
        ):
            with self.assertRaises(RevalidationRequired):
                self.f.propose(target, 0.25, **kw)
            self.assertIs(self.f.state, original)
        p = self.f.propose(target, 0.5, measured_position=self.q, measured_velocity=np.zeros(7))
        self.assertEqual(p.mode, "resynced")
        self.assertAlmostEqual(p.step_s, 0.01)
        self.assertLessEqual(max(abs(p.position - self.q)), 0.015)
        self.f.commit(p)
        p = self.f.propose(target, 0.51)
        self.assertEqual(p.mode, "following")

    def test_factory_filter_is_only_bypassed_while_shaping(self):
        called = []
        active = [False]

        def original(t, q):
            called.append(t)
            return np.asarray(q) * 0.5

        f = MotionFilter(original, lambda: active[0])
        np.testing.assert_array_equal(f(1, [1, 2]), [0.5, 1])
        active[0] = True
        np.testing.assert_array_equal(f(2, [1, 2]), [1, 2])
        self.assertEqual(called, [1, 2])

    def test_invalid_configuration(self):
        bad = copy.deepcopy(self.c["limits"]["left"])
        bad["max_jerk"][0] = 0
        with self.assertRaises(ValueError):
            JointTrajectory(self.c["trajectory"], bad)
        bad = copy.deepcopy(self.c["pose"])
        bad["position"]["min_cutoff_hz"] = 0
        with self.assertRaises(ValueError):
            PoseSmoother(bad)


if __name__ == "__main__":
    unittest.main()
