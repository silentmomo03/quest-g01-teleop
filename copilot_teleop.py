"""Use the installed vr_control_py classes for manual Quest teleoperation."""

import asyncio
import json
import math
import os
import re
import secrets
import signal
import time
from pathlib import Path

from aiohttp import ClientError, ClientSession, WSMsgType, web

from copilot_vr_input import CopilotVRInput
from quest_native_input import heading_alignment

NAMES = {
    side: tuple(f"idx{start + i:02d}_{side}_arm_joint{i + 1}" for i in range(7))
    for side, start in (("left", 5), ("right", 12))
}


class CopilotTeleop:
    def __init__(self, folder, *, live=False, external=False):
        self.folder = Path(folder)
        self.live = live
        self.external = external
        identity = "session_" + re.sub(r"[^A-Za-z0-9_]", "_", self.folder.name)
        self.input = "/quest/copilot/" + identity + "/vr_data"
        self.output = "/wbc/" if live else "/quest/verification/" + identity + "/"
        if external:
            self.input = (
                "/quest/copilot/vr_data" if live else "/quest/verification/persistent/vr_data"
            )
            self.output = "/wbc/" if live else "/quest/verification/persistent/"
        self.proc = self.socket = self.client = self.reader = self.log = None
        self.relay = None
        self.commands = {}
        self.actual = {}
        self.errors = []
        self.timing = {}
        self.controls = {}
        self.input_subscribed = asyncio.Event()

    async def start(self):
        if not Path("/data/launcher/scene").read_text().strip().endswith("/copilot.json"):
            raise ValueError("需要 Copilot 场景")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.client = ClientSession()
        try:
            self.socket = await self.client.ws_connect("ws://127.0.0.1:9090")
            self.relay = CopilotVRInput(self.socket, self.input)
            await self.relay.advertise()
            observed_topics = {
                self.output + key: "sensor_msgs/msg/JointState"
                for key in ("arm_command", "left_ee_command", "right_ee_command")
            }
            observed_topics.update(
                {
                    "/hal/arm_joint_state": "sensor_msgs/msg/JointState",
                    "/hal/left_ee_data": "genie_msgs/msg/EndState",
                    "/hal/right_ee_data": "genie_msgs/msg/EndState",
                }
            )
            if self.live:
                observed_topics.update(
                    {
                        self.output + "head_command": "sensor_msgs/msg/JointState",
                        self.output + "waist_command": "sensor_msgs/msg/JointState",
                        "/hal/neck_state": "genie_msgs/msg/HeadState",
                        "/hal/waist_state": "genie_msgs/msg/WaistState",
                    }
                )
            for topic, typ in observed_topics.items():
                # Bound telemetry rate and retain only the most recent sample.
                # The input publication rate is unchanged.
                await self.socket.send_json(
                    dict(op="subscribe", topic=topic, type=typ, queue_length=1, throttle_rate=20)
                )
            await self.socket.send_json(
                dict(
                    op="subscribe",
                    topic="/quest/copilot/timing",
                    type="std_msgs/msg/String",
                    queue_length=1,
                )
            )
            await self.socket.send_json(
                dict(
                    op="subscribe",
                    topic=self.input.rsplit("/", 1)[0] + "/controls",
                    type="std_msgs/msg/String",
                    queue_length=1,
                )
            )
            self.reader = asyncio.create_task(self.receive())
            args = [
                "/usr/bin/python3",
                "-B",
                str(Path(__file__).with_name("quest_vr_control.py")),
                "--ros-args",
                "-r",
                "/remote/vr_data:=" + self.input,
                "-r",
                "/copilot/state:=" + self.input.rsplit("/", 1)[0] + "/state",
                "-r",
                "/copilot/reward:=" + self.input.rsplit("/", 1)[0] + "/reward",
                "-r",
                "/wbc/arm_go_pose:=" + self.input.rsplit("/", 1)[0] + "/arm_go_pose",
                "-r",
                "/quest/copilot/controls:=" + self.input.rsplit("/", 1)[0] + "/controls",
            ]
            if not self.live:
                for key in (
                    "arm_command",
                    "gripper_command",
                    "left_ee_command",
                    "right_ee_command",
                    "head_command",
                    "waist_command",
                ):
                    args += ["-r", "/wbc/" + key + ":=" + self.output + key]
                args += ["-r", "/mbc/wheel_command:=" + self.output + "wheel_command"]
            self.log = (self.folder / "native.log").open("a")
            env = dict(
                os.environ,
                ROS_LOCALHOST_ONLY="1",
                RMW_IMPLEMENTATION="rmw_fastrtps_cpp",
                OPENBLAS_NUM_THREADS="1",
                OMP_NUM_THREADS="1",
            )
            if not self.external:
                self.proc = await asyncio.create_subprocess_exec(
                    *args, stdout=self.log, stderr=self.log, env=env, start_new_session=True
                )
            for attempt in range(40):
                if self.proc and self.proc.returncode is not None:
                    raise ValueError("原厂节点启动失败")
                await self.socket.send_json(
                    dict(
                        op="call_service",
                        id="native-input",
                        service="/rosapi/subscribers",
                        args=dict(topic=self.input),
                    )
                )
                try:
                    await asyncio.wait_for(self.input_subscribed.wait(), 0.25)
                    break
                except asyncio.TimeoutError:
                    pass
            else:
                raise ValueError("等待原厂输入订阅，请稍后重试")
        except BaseException:
            await self.close()
            raise

    async def receive(self):
        async for event in self.socket:
            if event.type != WSMsgType.TEXT:
                break
            row = json.loads(event.data)
            if row.get("op") == "service_response" and row.get("id") == "native-input":
                if row.get("result") and row.get("values", {}).get("subscribers"):
                    self.input_subscribed.set()
                continue
            if row.get("op") == "status" and row.get("level") == "error":
                self.errors.append(row.get("msg", "ROS bridge error"))
                continue
            if row.get("op") != "publish":
                continue
            if row.get("topic") == "/quest/copilot/timing":
                self.timing = json.loads(row["msg"]["data"])
                continue
            if row.get("topic") == self.input.rsplit("/", 1)[0] + "/controls":
                self.controls = json.loads(row["msg"]["data"])
                continue
            topic = row["topic"]
            msg = row["msg"]
            clock = msg["header"]["stamp"]
            ns = clock.get("sec", 0) * 10**9 + clock.get("nanosec", 0)
            values = {}
            if topic.endswith("/arm_command"):
                joint = dict(zip(msg["name"], msg["position"]))
                joint.update(
                    {
                        name: joint[alias]
                        for side, names in NAMES.items()
                        for i, name in enumerate(names)
                        if (alias := f"Joint{i + 1}_{side[0]}") in joint
                    }
                )
                values = {
                    s: [joint[k] for k in names]
                    for s, names in NAMES.items()
                    if all(k in joint for k in names)
                }
            elif topic.endswith("/arm_joint_state"):
                joint = dict(zip(msg["name"], msg["position"]))
                values = {
                    s: [joint[f"{s}_arm_joint{i}"] for i in range(1, 8)]
                    for s in NAMES
                    if all(f"{s}_arm_joint{i}" in joint for i in range(1, 8))
                }
            elif topic.endswith(("/head_command", "/waist_command")):
                key = "head" if topic.endswith("/head_command") else "waist"
                if len(msg.get("position", [])) == 2:
                    values[key] = msg["position"]
            elif topic in ("/hal/neck_state", "/hal/waist_state"):
                key = "head" if topic.endswith("/neck_state") else "waist"
                motors = msg.get("motor_states", [])
                if len(motors) == 2:
                    values[key] = [m["position"] for m in motors]
            else:
                side = "left" if "/left_" in topic else "right"
                positions = (
                    msg.get("position")
                    if topic.endswith("_command")
                    else [m["position"] for m in msg.get("end_state", [])]
                )
                if len(positions) == 1:
                    values[side + "_jaw"] = positions[0]
            dest = self.actual if topic.startswith("/hal/") else self.commands
            for k, v in values.items():
                items = v if isinstance(v, list) else [v]
                # A delayed/reordered feedback sample must not replace newer state.
                if all(math.isfinite(x) for x in items) and ns > dest.get(k, {}).get(
                    "stamp_ns", -1
                ):
                    dest[k] = dict(value=v, stamp_ns=ns)

    def snapshot(self):
        now = time.time_ns()

        def age(rows):
            return {
                k: {**v, "age_ms": round((now - v["stamp_ns"]) / 1e6, 1)} for k, v in rows.items()
            }

        return dict(
            commands=age(self.commands),
            actual=age(self.actual),
            errors=self.errors[-2:],
            timing=self.timing,
            controls=self.controls,
        )

    async def sample(self, sample):
        if self.proc and self.proc.returncode is not None:
            raise ValueError("原厂节点退出：" + str(self.proc.returncode))
        if self.socket.closed or self.reader.done():
            raise ValueError("原厂 ROS 连接中断")
        return await self.relay.sample(sample)

    async def close(self):
        try:
            if self.relay and self.socket and not self.socket.closed:
                try:
                    await self.relay.release()
                except (ClientError, OSError):
                    pass
            if self.proc and self.proc.returncode is None:
                try:
                    os.killpg(self.proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(self.proc.wait(), 3)
                except asyncio.TimeoutError:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                    await self.proc.wait()
        finally:
            if self.reader:
                self.reader.cancel()
                try:
                    await self.reader
                except (asyncio.CancelledError, ClientError, ValueError, KeyError, TypeError):
                    pass
            if self.client:
                await self.client.close()
            if self.log:
                self.log.close()


async def session(request, state):
    ws = web.WebSocketResponse(max_msg_size=8192, heartbeat=3)
    ticket = secrets.token_hex(12)
    base = dict(
        mode="factory_vr_drive", preview=False, capture=True, ticket=ticket, copilot_teleop=True
    )
    state["owner"] = True
    folder = Path(state["log_dir"]) / ("native-" + str(time.time_ns()))
    native = None
    log = None
    recorder = state.get("recorder")
    recording_owner = str(folder)

    def reply_state(message):
        return dict(
            **base, state=message, **({"recording": recorder.snapshot()} if recorder else {})
        )

    try:
        folder.mkdir(parents=True)
        log = (folder / "session.jsonl").open("x", buffering=1)
        await ws.prepare(request)
        if recorder:
            recorder.attach(recording_owner)
        await ws.send_json(reply_state("面对工作区，松开双侧握键；已有录制会继续"))
        async for event in ws:
            if event.type != WSMsgType.TEXT:
                break
            packet = None
            try:
                sample = json.loads(event.data)
                if not isinstance(sample, dict) or sample.get("ticket") != ticket:
                    continue
                if sample.get("op") == "idle":
                    if recorder:
                        recorder.pause_input(
                            recording_owner, str(sample.get("reason", "session_idle"))[:100]
                        )
                    if native:
                        await native.close()
                    native = None
                    await ws.send_json(
                        reply_state("遥操输入已暂停；已有录制继续，恢复追踪后可继续操作")
                    )
                    continue
                if sample.get("op") != "sample":
                    continue
                if native is None:
                    alignment = heading_alignment(sample)
                    native = CopilotTeleop(folder, live=True, external=True)
                    await ws.send_json(reply_state("正在恢复遥操输入，请保持松握"))
                    await native.start()
                    native.relay.adapter.alignment = alignment
                    ticket = secrets.token_hex(12)
                    base["ticket"] = ticket
                    await ws.send_json(reply_state("原厂节点就绪，先松握再接管"))
                    continue
                received_ns = time.time_ns()
                packet = await native.sample(sample)
                if packet is None:
                    continue
                if recorder:
                    recorder.observe(recording_owner, sample, packet, received_ns)
                observed = native.snapshot()
                result = dict(
                    **base,
                    seq=sample["seq"],
                    vr_data=packet["message"],
                    hands={
                        s: bool((sample.get(k) or {}).get("tracked"))
                        for s, k in (("left", "left"), ("right", "hand"))
                    },
                    factory_route=dict(
                        commands=observed["commands"],
                        actual=observed["actual"],
                        feedback_source="rosbridge_hal",
                        command_source="ros_controller",
                        native_commands=observed["commands"],
                        errors=observed["errors"],
                        timing=observed["timing"],
                        controls=observed["controls"],
                        native=True,
                        forwarded=packet["reason"] is None,
                        jaw_pickup=packet["active"],
                    ),
                    state=packet["reason"] or "原厂遥操已接收输入",
                )
                if recorder:
                    result["recording"] = recorder.snapshot()
                # Credentials stay on the connection, never in a replay file.
                log.write(
                    json.dumps(
                        dict(
                            time_ns=time.time_ns(),
                            input={k: v for k, v in sample.items() if k not in ("ticket", "key")},
                            result={k: v for k, v in result.items() if k != "ticket"},
                        ),
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                await ws.send_json(result)
            except (ValueError, TypeError, KeyError, ClientError, OSError) as exc:
                if recorder:
                    recorder.pause_input(recording_owner, "input_unavailable")
                if native:
                    await native.close()
                native = None
                reason = str(exc) if not isinstance(exc, ClientError) else type(exc).__name__
                log.write(
                    json.dumps(dict(time_ns=time.time_ns(), error=reason), ensure_ascii=False)
                    + "\n"
                )
                await ws.send_json(reply_state(reason + "；松握后可继续，已有录制独立运行"))
    finally:
        try:
            if native:
                await native.close()
        finally:
            if recorder:
                await recorder.detach(recording_owner)
            if log:
                log.close()
            state["owner"] = False
    return ws
