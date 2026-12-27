"""Wait for the installed Copilot runtime and hand its default arm controller to Quest."""

import os
import signal
import socket
import subprocess
import time
from pathlib import Path

SCENE = Path("/data/launcher/scene")


def copilot():
    try:
        return Path(SCENE.read_text().strip()).name == "copilot.json"
    except OSError:
        return False


def default_controllers():
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            args = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(
            arg.endswith(b"/vr_arm_control")
            or arg.endswith(b"/vr_gripper_control")
            or arg.endswith(b"/vr_body_control")
            or arg.endswith(b"/vr_hand_control")
            for arg in args
        ):
            found.append(proc.name)
    return found


def address_ready(host):
    try:
        with socket.socket() as listener:
            listener.bind((host, 0))
        with socket.create_connection(("127.0.0.1", 9090), timeout=1):
            return True
    except OSError:
        return False


def stop_default_groups(proc_root=Path("/proc")):
    """Some scene switches remove the launcher entry but leave its ROS group alive."""
    groups = set()
    for pid in default_controllers():
        try:
            group = os.getpgid(int(pid))
            args = (proc_root / str(group) / "cmdline").read_bytes().split(b"\0")
            if (
                b"launch" not in args
                or b"vr_control_py" not in args
                or b"arm_body_ee.launch.py" not in args
                or os.getpgid(group) != group
            ):
                continue
            if group not in groups:
                os.killpg(group, signal.SIGINT)
                groups.add(group)
        except (OSError, ValueError):
            continue
    return groups


def prepare(host, *, wait=time.sleep, clock=time.monotonic):
    last_reason = None
    next_handoff = 0.0
    requested = False
    while True:
        if not copilot():
            reason = "等待 Copilot 场景"
        elif not address_ready(host):
            reason = "等待机器人无线地址和 ROS bridge"
        else:
            if requested and not default_controllers():
                print("Copilot 环境就绪，Quest 控制源已交接", flush=True)
                return
            reason = "交接 Copilot 默认控制进程"
            if clock() >= next_handoff:
                try:
                    result = subprocess.run(
                        ["/home/agi/app/bin/scene_control", "remove", "vr_control"],
                        timeout=35,
                        check=False,
                    )
                    print("原厂控制进程交接请求返回", result.returncode, flush=True)
                    requested = result.returncode == 0
                    if requested and default_controllers():
                        groups = stop_default_groups()
                        if groups:
                            print("请求默认 ROS 控制进程正常退出：", sorted(groups), flush=True)
                except subprocess.TimeoutExpired:
                    print("原厂交接请求仍未完成，将重新核对进程", flush=True)
                next_handoff = clock() + 10
        if reason != last_reason:
            print(reason, flush=True)
            last_reason = reason
        wait(2)


if __name__ == "__main__":
    prepare(os.environ["QUEST_ROBOT_HOST"])
