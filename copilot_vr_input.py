"""Publish converted Quest input through the robot's installed ROS bridge, in sample order."""

import json
import secrets
import time

from aiohttp import ClientError, ClientSession, WSMsgType, web

from quest_native_input import NativeVRInput


class CopilotVRInput:
    def __init__(self, ros_socket, topic):
        self.socket = ros_socket
        self.topic = topic
        self.adapter = NativeVRInput()
        self.last_seq = None
        self.has_input = False

    async def advertise(self):
        await self.socket.send_json(
            dict(
                op="advertise",
                topic=self.topic,
                type="genie_msgs/msg/VRData",
                queue_size=1,
                latch=False,
            )
        )

    async def sample(self, sample, *, now=None, wall_ns=None):
        seq = sample.get("seq")
        if type(seq) is not int:
            raise ValueError("缺少 Quest 输入序号")
        if self.last_seq is not None and seq <= self.last_seq:
            return None
        self.last_seq = seq
        converted = self.adapter.update(
            sample, time.monotonic() if now is None else now, wall_ns=wall_ns
        )
        if converted["reason"] and not self.has_input:
            return converted
        await self.socket.send_json(dict(op="publish", topic=self.topic, msg=converted["message"]))
        self.has_input = converted["reason"] is None
        return converted

    async def release(self):
        neutral = self.adapter.stop()
        if self.has_input:
            await self.socket.send_json(
                dict(op="publish", topic=self.topic, msg=neutral["message"])
            )
        self.has_input = False


async def check_session(request, state):
    """Authenticated, read-only headset route. The ROS destination has no actuator consumers."""
    ws = web.WebSocketResponse(max_msg_size=8192, heartbeat=3)
    ticket = secrets.token_hex(8)
    base = dict(mode="input_check", preview=True, capture=True, ticket=ticket, copilot_input=True)
    topic = "/quest/verification/vr_data"
    relay = None
    state["owner"] = True
    try:
        await ws.prepare(request)
        await ws.send_json(base)
        async with ClientSession() as ros:
            try:
                async for event in ws:
                    if event.type != WSMsgType.TEXT:
                        break
                    try:
                        sample = json.loads(event.data)
                        if not isinstance(sample, dict) or sample.get("ticket") != ticket:
                            continue
                        if sample.get("op") == "idle":
                            if relay:
                                await relay.release()
                            await ws.send_json(dict(**base, state="已松开"))
                            continue
                        if sample.get("op") != "sample":
                            continue
                        if relay is None:
                            sock = await ros.ws_connect("ws://127.0.0.1:9090")
                            relay = CopilotVRInput(sock, topic)
                            await relay.advertise()
                        result = await relay.sample(sample)
                        if result is None:
                            continue
                        reply = dict(**base, seq=sample["seq"])
                        if result["reason"]:
                            reply["state"] = result["reason"]
                        else:
                            reply.update(
                                vr_data=result["message"],
                                state="Copilot 输入检查",
                                hands={
                                    side: bool((sample.get(k) or {}).get("tracked"))
                                    for side, k in (("left", "left"), ("right", "hand"))
                                },
                            )
                        await ws.send_json(reply)
                    except (ValueError, TypeError) as exc:
                        if relay:
                            await relay.release()
                        await ws.send_json(dict(**base, state=str(exc)))
                    except (ClientError, OSError) as exc:
                        if relay:
                            await relay.socket.close()
                        relay = None
                        await ws.send_json(
                            dict(**base, state="等待 G01 ROS 连接：" + type(exc).__name__)
                        )
            finally:
                if relay:
                    try:
                        await relay.release()
                    finally:
                        await relay.socket.close()
    finally:
        state["owner"] = False
    return ws
