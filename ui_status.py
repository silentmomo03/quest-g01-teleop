"""Read-only connection details for the lobby. Never acquire the control session."""

import asyncio
import json
import math
import time
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType

FEEDBACK_TYPES = {
    "/hal/left_arm_data": "genie_msgs/msg/ArmState",
    "/hal/right_arm_data": "genie_msgs/msg/ArmState",
    "/hal/left_ee_data": "genie_msgs/msg/EndState",
    "/hal/right_ee_data": "genie_msgs/msg/EndState",
}


def readiness(data):
    """Business readiness, separate from a successful TCP/TLS connection."""
    if not data.get("authenticated"):
        return "unauthorized", "配对认证未通过"
    if data.get("scene") != "copilot":
        return "waiting_scene", "请先将机器人切换到 Copilot 场景"
    if data.get("controller") != "running":
        return "waiting_controller", "等待遥操控制器就绪"
    if data.get("bridge", {}).get("state") != "connected":
        return "waiting_bridge", "等待机器人 ROS 通信就绪"
    if not data.get("teleop_available"):
        return "waiting_controller", "接收器尚未启用遥操入口"
    checked = data.get("checked_ms_ago", 0)
    if not isinstance(checked, (int, float)) or not math.isfinite(checked) or checked < 0:
        return "waiting_feedback", "等待有效反馈时间"
    for topic in FEEDBACK_TYPES:
        row = data.get("feedback", {}).get(topic, {})
        age = row.get("age_ms")
        if (
            row.get("state") != "received"
            or not isinstance(age, (int, float))
            or not math.isfinite(age)
            or not 0 <= age + checked < 1000
        ):
            return "waiting_feedback", "等待双臂和夹爪反馈就绪"
    return "ready", "G01 已就绪" if not data.get(
        "session_active"
    ) else "G01 已就绪，已有遥操会话正在使用"


async def read_feedback():
    feedback = {topic: {"state": "waiting", "age_ms": None} for topic in FEEDBACK_TYPES}
    try:
        async with ClientSession(timeout=ClientTimeout(total=2)) as client:
            async with client.ws_connect("ws://127.0.0.1:9090") as ws:
                for topic, typ in FEEDBACK_TYPES.items():
                    await ws.send_json(
                        dict(
                            op="subscribe", topic=topic, type=typ, queue_length=1, throttle_rate=250
                        )
                    )
                end = time.monotonic() + 1.5
                while time.monotonic() < end:
                    try:
                        event = await asyncio.wait_for(ws.receive(), end - time.monotonic())
                    except asyncio.TimeoutError:
                        break
                    if event.type != WSMsgType.TEXT:
                        break
                    row = json.loads(event.data)
                    if row.get("op") != "publish" or row.get("topic") not in feedback:
                        continue
                    stamp = row["msg"]["header"]["stamp"]
                    ns = stamp.get("sec", 0) * 10**9 + stamp.get("nanosec", 0)
                    feedback[row["topic"]] = {
                        "state": "received",
                        "stamp_ns": ns,
                        "age_ms": round((time.time_ns() - ns) / 1e6),
                    }
                    if all(value["state"] == "received" for value in feedback.values()):
                        break
        now = time.time_ns()
        for value in feedback.values():
            if value["state"] == "received":
                value["age_ms"] = round((now - value["stamp_ns"]) / 1e6)
        return {"state": "connected"}, feedback
    except (ClientError, OSError, asyncio.TimeoutError, ValueError, KeyError) as exc:
        return {"state": "unavailable", "detail": type(exc).__name__}, feedback


class LobbyStatus:
    def __init__(self, scene=Path("/data/launcher/scene")):
        self.scene = scene
        self.lock = asyncio.Lock()
        self.cached = None
        self.checked_at = 0.0

    async def snapshot(self, state, worker):
        async with self.lock:
            if self.cached is None or time.monotonic() - self.checked_at >= 1.0:
                bridge, feedback = await read_feedback()
                try:
                    scene = Path(self.scene.read_text().strip()).stem
                except OSError:
                    scene = None
                self.cached = dict(bridge=bridge, feedback=feedback, scene=scene)
                self.checked_at = time.monotonic()
        controller = "disabled" if not state["live"] else "unknown"
        if worker is not None:
            controller = "running" if worker.poll() is None else "exited"
        result = {
            **self.cached,
            "checked_ms_ago": round((time.monotonic() - self.checked_at) * 1000),
            "receiver": "connected",
            "authenticated": True,
            "controller": controller,
            "teleop_available": state["live"],
            "session_active": state["owner"],
        }
        result["readiness_state"], result["readiness_message"] = readiness(result)
        result["ready_for_teleop"] = result["readiness_state"] == "ready"
        return result
