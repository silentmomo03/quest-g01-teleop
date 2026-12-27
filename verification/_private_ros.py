"""Shared ROS isolation for tests that launch the vendor controllers."""

import asyncio
import re
from pathlib import Path
from unittest.mock import patch

TOPICS = (
    "/remote/vr_data",
    "/copilot/state",
    "/copilot/reward",
    "/quest/copilot/controls",
    "/quest/copilot/timing",
    "/mbc/wheel_command",
    "/wbc/arm_command",
    "/wbc/gripper_command",
    "/wbc/left_ee_command",
    "/wbc/right_ee_command",
    "/wbc/head_command",
    "/wbc/waist_command",
    "/wbc/set_control_mode",
    "/wbc/arm_go_pose",
)


def private_args(prefix):
    if not re.fullmatch(r"/quest/verification/[A-Za-z_][A-Za-z_0-9]*/", prefix):
        raise ValueError("Invalid private ROS namespace")
    args = ["--ros-args"]
    for topic in TOPICS:
        args.extend(["-r", topic + ":=" + prefix + topic.rsplit("/", 1)[1]])
    for node in ("vr_arm_controller", "vr_gripper_controller", "vr_body_controller"):
        args.extend(["-r", node + ":__node:=quest_verify_" + node])
    return args


async def start_private(native, *, inject_gaps=False):
    """Use the same private namespace for input, every actuator and telemetry."""
    if native.live:
        raise ValueError("Live controls are forbidden during verification")
    routes = private_args(native.output)
    native.input = native.output + "vr_data"
    launch = asyncio.create_subprocess_exec

    async def isolated_launch(*args, **kwargs):
        if Path(args[2]).name != "quest_vr_control.py" or args[3] != "--ros-args":
            raise ValueError("Unexpected worker launch")
        # Do not silently discard a new control route added to the worker in future.
        for option in args[4:]:
            if option != "-r" and option.partition(":=")[0] not in TOPICS:
                raise ValueError(f"Unexpected ROS remapping: {option}")
        command = list(args[:3])
        if inject_gaps:
            command[2:] = ["-m", "verification.check_recovery_runtime", "--node", native.output]
            kwargs["cwd"] = Path(__file__).resolve().parents[1]
        return await launch(*command, *routes, **kwargs)

    with patch("asyncio.create_subprocess_exec", isolated_launch):
        await native.start()
