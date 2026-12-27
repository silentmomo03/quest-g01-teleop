"""Quest grip-space input -> G01 VR APP 2.0 message fields, without ROS or I/O.

Hands use independent clutch anchors. The viewer pose is absolute in the
heading-aligned XR reference space. Missing channels in old logs stay neutral.
"""

import math
import time

from quest_motion import inv, mul, rotate, unit, vector


def heading_alignment(sample, hand_keys=("left", "hand")):
    """Latch horizontal head direction only while both tracked grips are released."""
    head = sample.get("head")
    if not sample.get("pTracked") or not isinstance(head, dict) or head.get("emulated"):
        raise ValueError("标定需要头显定位正常")
    for key in hand_keys:
        hand = sample.get(key)
        if not isinstance(hand, dict) or not hand.get("tracked") or hand.get("emulated"):
            raise ValueError("标定需要控制侧手柄定位正常")
        vector(hand["p"], 3)
        unit(hand["q"])
        (grip,) = vector([hand["squeeze"]], 1)
        if not 0 <= grip <= 0.25:
            raise ValueError("请松开两侧侧握，建立工作区前向")
    forward = rotate(unit(head["q"]), (0.0, 0.0, -1.0))
    if math.hypot(forward[0], forward[2]) < 0.3:
        raise ValueError("请平视工作区前方，以便确定水平方向")
    yaw = math.atan2(-forward[0], -forward[2])
    return (0.0, -math.sin(yaw / 2), 0.0, math.cos(yaw / 2))


def pico_position(v):
    """WebXR right-handed coordinates -> PICO/Unity left-handed coordinates."""
    x, y, z = v
    return (x, y, -z)


def pico_rotation(q):
    x, y, z, w = q
    return (-x, -y, z, w)


def blank_controller(side, index, trigger=0.0):
    return {
        "name": side,
        "id": index,
        "key_one": False,
        "key_two": False,
        "hand_trig": 0.0,
        "index_trig": trigger,
        "axis_x": 0.0,
        "axis_y": 0.0,
        "axis_click": False,
        "position": dict(x=0.0, y=0.0, z=0.0),
        "orientation": dict(x=0.0, y=0.0, z=0.0, w=1.0),
    }


def touch_controls(hand):
    # xr-standard: stick press, X/A, Y/B. Preserve levels, including held keys.
    buttons = hand.get("buttons", [])
    axes = hand.get("axes", [])
    if not isinstance(buttons, (list, tuple)) or not isinstance(axes, (list, tuple)):
        raise ValueError("invalid_gamepad")
    keys = vector([buttons[i] if i < len(buttons) else 0.0 for i in (3, 4, 5)], 3)
    x, y = vector(axes[2:4] if len(axes) >= 3 else (0.0, 0.0), 2)
    if any(not 0 <= value <= 1 for value in keys) or max(abs(x), abs(y)) > 1:
        raise ValueError("invalid_gamepad_range")
    return dict(
        axis_click=keys[0] > 0.5, key_one=keys[1] > 0.5, key_two=keys[2] > 0.5, axis_x=x, axis_y=-y
    )


class NativeVRInput:
    def __init__(self, *, alignment_xyzw=(0.0, 0.0, 0.0, 1.0)):
        # A fixed, calibrated rotation from Quest local-floor to the operating frame.
        # Identity requires the operator's forward direction to be Quest -Z.
        self.alignment = unit(alignment_xyzw)
        self.anchors = {s: None for s in ("left", "right")}
        self.released = {s: False for s in self.anchors}
        self.triggers = {s: 0.0 for s in self.anchors}
        self.last = None
        self.sequence = None
        self.waist_anchor = None

    def packet(self, controllers=None, *, head=None, reason=None, wall_ns=None):
        stamp = time.time_ns() if wall_ns is None else wall_ns
        if controllers is None:
            controllers = [
                blank_controller(s, i, self.triggers[s]) for i, s in enumerate(self.anchors)
            ]
        controllers.append(head if head is not None else blank_controller("head", 2))
        return {
            "message": {
                "header": {
                    "stamp": {"sec": stamp // 10**9, "nanosec": stamp % 10**9},
                    "frame_id": "vr_frame",
                },
                "status": 0,
                "err_code": 0,
                "vr_controller_states": controllers,
            },
            "active": [s for s in self.anchors if self.anchors[s] is not None],
            "reason": reason,
        }

    def stop(self, reason="stop", *, wall_ns=None):
        self.waist_anchor = None
        for side in self.anchors:
            self.anchors[side] = None
            self.released[side] = False
        return self.packet(reason=reason, wall_ns=wall_ns)

    def update(self, sample, now, *, wall_ns=None):
        try:
            if not isinstance(sample, dict):
                raise ValueError("invalid_sample")
            if not math.isfinite(now) or (self.last is not None and now <= self.last):
                raise ValueError("non_monotonic_time")
            self.last = now
            seq = sample.get("seq")
            if seq is not None:
                if type(seq) is not int or (self.sequence is not None and seq <= self.sequence):
                    raise ValueError("non_monotonic_sequence")
                self.sequence = seq
            if not sample.get("pTracked"):
                raise ValueError("head_tracking_lost")
            head = blank_controller("head", 2)
            viewer = sample.get("head")
            if viewer is not None:
                if not isinstance(viewer, dict) or viewer.get("emulated"):
                    raise ValueError("head_tracking_lost")
                if "p" in viewer:
                    position = rotate(self.alignment, vector(viewer["p"], 3))
                    head["position"] = dict(zip("xyz", pico_position(position)))
                orientation = mul(self.alignment, unit(viewer["q"]))
                head["orientation"] = dict(zip("xyzw", pico_rotation(orientation)))
            hands = {}
            for side, key in [("left", "left"), ("right", "hand")]:
                hand = sample.get(key)
                if (
                    not isinstance(hand, dict)
                    or not hand.get("tracked")
                    or hand.get("emulated")
                    or (side == "right" and sample.get("tracked") is False)
                ):
                    if self.anchors[side] is not None:
                        raise ValueError(side + "_tracking_lost")
                    self.released[side] = False
                    hands[side] = None
                    continue
                p, q = vector(hand["p"], 3), unit(hand["q"])
                grip, trigger = vector([hand["squeeze"], hand["trigger"]], 2)
                if not (0 <= grip <= 1 and 0 <= trigger <= 1):
                    raise ValueError("invalid_trigger")
                hands[side] = (p, q, grip, trigger, touch_controls(hand))
            controllers = []
            for index, (side, values) in enumerate(hands.items()):
                if values is None:
                    if side == "right":
                        self.waist_anchor = None
                    controllers.append(blank_controller(side, index, self.triggers[side]))
                    continue
                p, q, grip, trigger, controls = values
                self.triggers[side] = trigger
                out = blank_controller(side, index, trigger)
                out.update(controls)
                if side == "right" and controls["key_two"]:
                    if self.waist_anchor is None:
                        self.waist_anchor = p
                    delta = rotate(
                        self.alignment, tuple(a - b for a, b in zip(p, self.waist_anchor))
                    )
                    out["position"] = dict(zip(("x", "y", "z"), pico_position(delta)))
                    out["hand_trig"] = grip
                    # B owns right-hand displacement; resume the arm from a fresh origin.
                    self.anchors[side] = None
                    self.released[side] = True
                    controllers.append(out)
                    continue
                if side == "right":
                    self.waist_anchor = None
                if grip <= 0.8:
                    self.anchors[side] = None
                    self.released[side] = True
                    out["hand_trig"] = grip
                elif self.released[side]:
                    if self.anchors[side] is None:
                        self.anchors[side] = (p, q)
                    origin, rotation = self.anchors[side]
                    delta = rotate(self.alignment, tuple(a - b for a, b in zip(p, origin)))
                    dq = mul(mul(self.alignment, mul(q, inv(rotation))), inv(self.alignment))
                    out["position"] = dict(zip(("x", "y", "z"), pico_position(delta)))
                    out["orientation"] = dict(zip(("x", "y", "z", "w"), pico_rotation(unit(dq))))
                    out["hand_trig"] = grip
                controllers.append(out)
            return self.packet(controllers, head=head, wall_ns=wall_ns)
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            return self.stop(str(exc), wall_ns=wall_ns)
