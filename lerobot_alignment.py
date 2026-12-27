"""Dependency-free, explicit time alignment for the G01 arm/gripper dataset profile."""

import math
from bisect import bisect_right

FPS = 30
JOINTS = [f"{side}_arm_joint{i}" for side in ("left", "right") for i in range(1, 8)]
STATE_NAMES = JOINTS + ["left_gripper_opening_m", "right_gripper_opening_m"]
ACTION_NAMES = JOINTS + ["left_gripper_command", "right_gripper_command"]
CAMERAS = {"head": "head_color", "left_wrist": "hand_left", "right_wrist": "hand_right"}


class Series:
    def __init__(self, name, times, values, width):
        if not len(times) or len(times) != len(values):
            raise ValueError(name + " 缺少有效采样")
        self.name = name
        self.times = []
        self.values = []
        for t, row in zip(times, values):
            t = int(t)
            row = list(map(float, row))
            if len(row) != width or not all(math.isfinite(x) for x in row):
                raise ValueError(name + " 维度或数值无效")
            if not 10**17 < t < 10**20:
                raise ValueError(name + " 时间戳不是预期的 Unix 纳秒")
            if self.times and t < self.times[-1]:
                raise ValueError(name + " 时间戳倒序")
            if self.times and t == self.times[-1]:
                self.values[-1] = row
            else:
                self.times.append(t)
                self.values.append(row)

    def held(self, t):
        i = bisect_right(self.times, t) - 1
        if i < 0:
            raise ValueError(self.name + " 不能用未来指令回填")
        return self.values[i]

    def interpolated(self, t):
        i = bisect_right(self.times, t) - 1
        if i < 0 or t > self.times[-1]:
            raise ValueError(self.name + " 超出实测时间范围")
        if i == len(self.times) - 1:
            return self.values[i]
        fraction = (t - self.times[i]) / (self.times[i + 1] - self.times[i])
        return [a + (b - a) * fraction for a, b in zip(self.values[i], self.values[i + 1])]

    def summary(self):
        return dict(
            samples=len(self.times),
            first_ns=self.times[0],
            last_ns=self.times[-1],
            max_gap_ns=max((b - a for a, b in zip(self.times, self.times[1:])), default=0),
        )


def timeline(states, actions, cameras):
    """Commands stay in force after their last update; measurements/images do not extrapolate."""
    starts = [s.times[0] for s in [*states, *actions]] + [t[0] for t in cameras]
    ends = [s.times[-1] for s in states] + [t[-1] for t in cameras]
    first, last = max(starts), min(ends)
    if last <= first:
        raise ValueError("相机、实测和首条动作目标没有共同有效时段")
    count = (last - first) * FPS // 10**9 + 1
    if count < 2:
        raise ValueError("共同有效时段不足两帧")
    return [first + i * 10**9 // FPS for i in range(count)]


def vector_at(streams, t):
    state = (
        streams["state/joint"].interpolated(t)
        + [streams["state/left_effector"].interpolated(t)[0] / 1000.0]
        + [streams["state/right_effector"].interpolated(t)[0] / 1000.0]
    )
    action = (
        streams["action/joint"].held(t)
        + streams["action/left_effector"].held(t)
        + streams["action/right_effector"].held(t)
    )
    if any(not 0.0 <= x <= 1.0 for x in action[-2:]):
        raise ValueError("原厂夹爪目标不在 0–1 范围")
    return state, action
