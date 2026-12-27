"""Authenticated, socket-activated receiver startup. No robot command publishers."""

import argparse
import asyncio
import os
import secrets
import socket
import ssl
import time
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, web

from ui_status import readiness

UNIT = "quest-g01.service"
MAINTENANCE = Path("/var/lib/quest-g01/maintenance")
INHIBIT = Path("/run/quest-g01/recovery-inhibit")


class Backend:
    def __init__(self, host, credentials):
        self.host = host
        self.credentials = Path(credentials)
        self.key = (self.credentials / "pair.txt").read_text().strip()
        self.ssl = ssl.create_default_context(cafile=str(self.credentials / "receiver.crt"))
        self.client = None

    async def command(self, *args):
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 4)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise RuntimeError("system service query timed out")
        return proc.returncode, out.decode().strip(), err.decode().strip()

    async def state(self):
        code, out, _ = await self.command(
            "systemctl", "show", UNIT, "-p", "ActiveState", "-p", "SubState", "-p", "UnitFileState"
        )
        if code:
            raise RuntimeError("receiver unit unavailable")
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    async def prerequisites(self):
        code, out, _ = await self.command(
            "systemctl", "show", "genie_app.service", "-p", "ActiveState", "--value"
        )
        if code or out != "active":
            return "waiting_robot", "等待机器人主服务就绪"
        try:
            scene = Path("/data/launcher/scene").read_text().strip()
        except OSError:
            return "waiting_scene", "尚未读到机器人场景"
        if Path(scene).name != "copilot.json":
            return "waiting_scene", "请先将机器人切换到 Copilot 场景"
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 9090), 1)
            writer.close()
            await writer.wait_closed()
        except (OSError, asyncio.TimeoutError):
            return "waiting_bridge", "等待机器人 ROS 通信就绪"
        return None

    def maintenance(self):
        return MAINTENANCE.exists() or INHIBIT.exists()

    def occupied(self):
        if Path("/data/agi/quest-service/recording-active.json").exists():
            return "存在尚未处理的采集任务，请先检查采集状态"
        names = {b"quest_server.py", b"quest_vr_control.py", b"lerobot_export.py"}
        for p in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                args = p.read_bytes().split(b"\0")
            except OSError:
                continue
            if any(a.rsplit(b"/", 1)[-1] in names for a in args):
                return "已有控制或导出进程，请先检查运行状态"
        return None

    async def health(self):
        if self.client is None:
            self.client = ClientSession(timeout=ClientTimeout(total=2.5), trust_env=False)
        try:
            async with self.client.get(
                "https://" + self.host + ":18766/api/ui/status",
                ssl=self.ssl,
                headers={"Authorization": "Bearer " + self.key},
            ) as response:
                if response.status != 200:
                    return None
                return await response.json()
        except (ClientError, OSError, asyncio.TimeoutError, ValueError):
            return None

    async def start(self):
        # The local socket is owned by this account. Its root oneshot has exactly
        # one fixed command and accepts no command text or unit name from clients.
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection("/run/quest-g01/start.sock"), 2
            )
            try:
                await asyncio.wait_for(reader.read(1), 4)
            finally:
                writer.close()
                await writer.wait_closed()
            return (await self.state()).get("ActiveState") in ("active", "activating")
        except (OSError, asyncio.TimeoutError):
            return False

    async def close(self):
        if self.client is not None:
            await self.client.close()


class Manager:
    def __init__(self, backend, clock=time.monotonic):
        self.backend = backend
        self.clock = clock
        self.lock = asyncio.Lock()
        self.last_start = None

    @staticmethod
    def result(state, message, **extra):
        return dict(state=state, message=message, ready=state == "ready", **extra)

    async def status(self):
        b = self.backend
        if b.maintenance():
            return self.result("maintenance", "机器人正在维护，自动恢复已暂停")
        unit = await b.state()
        active = unit.get("ActiveState")
        if active in ("active", "activating"):
            if active == "active":
                health = await b.health()
                if health is not None:
                    state, message = readiness(health)
                    return self.result(
                        state, message, session_active=health.get("session_active", False)
                    )
            missing = await b.prerequisites()
            if missing:
                return self.result(*missing)
            return self.result("starting", "接收服务正在启动，请稍候")
        if unit.get("UnitFileState") != "enabled":
            return self.result("disabled", "接收服务已禁用或屏蔽，请由管理员恢复")
        if active not in ("inactive", "failed"):
            return self.result("starting", "接收服务正在切换状态，请稍候")
        missing = await b.prerequisites()
        if missing:
            return self.result(*missing)
        occupied = b.occupied()
        if occupied:
            return self.result("busy", occupied)
        return self.result("stopped", "接收服务未启动")

    async def ensure(self):
        async with self.lock:
            state = await self.status()
            if state["state"] != "stopped":
                return state
            now = self.clock()
            if self.last_start is not None and now - self.last_start < 10:
                return self.result("starting", "已请求启动，正在等待服务就绪")
            # Check the maintenance marker again immediately before the fixed action.
            if self.backend.maintenance():
                return self.result("maintenance", "机器人正在维护，自动恢复已暂停")
            self.last_start = now
            if not await self.backend.start():
                return self.result("start_failed", "接收服务启动请求失败，请重试或检查服务日志")
            return self.result("starting", "正在启动 G01 接收服务")


def create_app(key, backend):
    if len(key) < 24:
        raise ValueError("invalid pairing identity")
    manager = Manager(backend)

    @web.middleware
    async def authenticate(request, handler):
        authorization = request.headers.get("Authorization", "")
        if not authorization.isascii() or not secrets.compare_digest(
            authorization, "Bearer " + key
        ):
            raise web.HTTPForbidden()
        return await handler(request)

    app = web.Application(middlewares=[authenticate], client_max_size=1024)

    async def request_status(request):
        if request.method == "POST" and request.can_read_body:
            if (await request.read()).strip() not in (b"", b"{}"):
                raise web.HTTPBadRequest(reason="this endpoint accepts no action parameters")
        try:
            result = await (manager.ensure() if request.method == "POST" else manager.status())
            return web.json_response(result, headers={"Cache-Control": "no-store"})
        except (RuntimeError, OSError, asyncio.TimeoutError):
            return web.json_response(
                manager.result("unavailable", "连接管理暂不可用，请稍后重试"), status=503
            )

    async def cleanup(app):
        await backend.close()

    app.router.add_get("/v1/status", request_status)
    app.router.add_post("/v1/ensure-running", request_status)
    app.on_cleanup.append(cleanup)
    return app


def inherited_socket():
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("start this manager through quest-g01-manager.socket")
    listener = socket.socket(fileno=3)
    if listener.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM:
        raise RuntimeError("invalid inherited socket")
    listener.setblocking(False)
    return listener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-host", required=True)
    args = parser.parse_args()
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    backend = Backend(args.robot_host, credentials)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(credentials / "receiver.crt", credentials / "tls.key")
    web.run_app(
        create_app(backend.key, backend),
        sock=inherited_socket(),
        ssl_context=context,
        access_log=None,
    )


if __name__ == "__main__":
    main()
