"""Quaternion and coordinate operations for Quest VRData conversion."""

import math


def vector(values, n):
    if not isinstance(values, (list, tuple)) or len(values) != n:
        raise ValueError("invalid vector length")
    if any(type(x) not in (int, float) or not math.isfinite(x) for x in values):
        raise ValueError("invalid numeric input")
    return tuple(map(float, values))


def unit(q):
    q = vector(q, 4)
    length = math.sqrt(sum(x * x for x in q))
    if abs(length - 1) > 0.015:
        raise ValueError("invalid quaternion")
    return tuple(x / length for x in q)


def mul(a, b):
    x, y, z, w = a
    i, j, k, s = b
    return (
        w * i + x * s + y * k - z * j,
        w * j - x * k + y * s + z * i,
        w * k + x * j - y * i + z * s,
        w * s - x * i - y * j - z * k,
    )


def inv(q):
    return (-q[0], -q[1], -q[2], q[3])


def rotate(q, v):
    return mul(mul(q, (*v, 0.0)), inv(q))[:3]


def robot_axes(v):
    x, y, z = v
    return (-z, -x, y)


def robot_rotation(q):
    return (*robot_axes(q[:3]), q[3])
