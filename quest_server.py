"""Paired Quest input checking and native Copilot arm/gripper teleoperation."""

import argparse
import asyncio
import os
import secrets
import signal
import ssl
import subprocess
from pathlib import Path

from aiohttp import web

from lerobot_jobs import register as register_lerobot
from recording import RecordingManager
from recording_api import register as register_recording
from recording_management import receiver_inhibited
from ui_status import LobbyStatus

ROOT = Path(__file__).resolve().parent


async def monitor_controller(app):
    worker = app.get("ui_worker")
    if worker is None:
        yield
        return

    async def watch():
        from service_prepare import default_controllers

        while True:
            await asyncio.sleep(1)
            try:
                copilot = Path("/data/launcher/scene").read_text().strip().endswith("/copilot.json")
            except OSError:
                copilot = False
            if worker.poll() is not None or not copilot or default_controllers():
                print("原厂控制进程或 Copilot 场景已变化，重启接收服务", flush=True)
                os.kill(os.getpid(), signal.SIGTERM)
                return

    task = asyncio.create_task(watch())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def index(request):
    if request.path == "/g1-input":
        raise web.HTTPFound("/vrdata-check", headers={"Cache-Control": "no-store"})
    return web.FileResponse(ROOT / "quest.html", headers={"Cache-Control": "no-store"})


async def ui_asset(request):
    return web.FileResponse(
        ROOT / request.match_info["filename"], headers={"Cache-Control": "no-store"}
    )


async def connection_status(request):
    state = request.app["state"]
    authorization = request.headers.get("Authorization", "")
    if not authorization.isascii() or not secrets.compare_digest(
        authorization, "Bearer " + state["key"]
    ):
        raise web.HTTPForbidden()
    data = await request.app["lobby_status"].snapshot(state, request.app.get("ui_worker"))
    return web.json_response(data, headers={"Cache-Control": "no-store"})


async def session(request):
    state = request.app["state"]
    live = request.path == "/xr-factory-vr"
    if live and receiver_inhibited():
        raise web.HTTPServiceUnavailable(reason="receiver maintenance in progress")
    if live != (request.query.get("mode") == "factory-vr"):
        raise web.HTTPForbidden(reason="入口与连接模式不匹配")
    if live and (not state["live"] or "preview" in request.query or "probe" in request.query):
        raise web.HTTPForbidden(reason="实体入口未启用")
    if not live and ("mode" in request.query or "preview" in request.query):
        raise web.HTTPForbidden(reason="本入口用于输入检查")
    origin = request.headers.get("Origin")
    relay = request.host.partition(":")[0] == "127.0.0.1" and origin == "http://" + request.host
    if not relay and origin != request.scheme + "://" + request.host:
        raise web.HTTPForbidden()
    supplied = request.query.get("key", "")
    if (
        state["owner"]
        or not supplied.isascii()
        or not secrets.compare_digest(supplied, state["key"])
    ):
        raise web.HTTPForbidden()
    if live:
        from copilot_teleop import session as run
    else:
        from copilot_vr_input import check_session as run
    return await run(request, state)


def create_app(key, log_dir, *, live=False):
    app = web.Application()
    app["state"] = dict(key=key, owner=False, live=live, log_dir=str(log_dir))
    app["lobby_status"] = LobbyStatus()
    app["recorder"] = RecordingManager()
    app["state"]["recorder"] = app["recorder"]
    register_recording(app)
    register_lerobot(app)
    app.cleanup_ctx.append(monitor_controller)
    app.router.add_get("/api/ui/status", connection_status)
    app.router.add_get(r"/{filename:quest_ui\.js|ui_spatial\.js}", ui_asset)
    for path in ("/", "/g1-input", "/vrdata-check"):
        app.router.add_get(path, index)
    app.router.add_get("/xr", session)
    if live:
        app.router.add_get("/factory-vr-drive", index)
        app.router.add_get("/xr-factory-vr", session)
    return app


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=18766)
    p.add_argument("--cert", required=True, type=Path)
    p.add_argument("--key-file", required=True, type=Path)
    p.add_argument("--capture-key-file", required=True, type=Path)
    p.add_argument("--log-dir", type=Path, default=ROOT / "sessions")
    p.add_argument("--worker-log", type=Path, default=ROOT / "vr-control.log")
    p.add_argument("--copilot-input-check", action="store_true")
    p.add_argument("--copilot-teleop", action="store_true")
    a = p.parse_args()
    key = a.capture_key_file.read_text().strip()
    if len(key) < 24:
        p.error("配对密钥长度不足")
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(a.cert, a.key_file)
    app = create_app(key, a.log_dir, live=a.copilot_teleop)
    worker = log = None
    if a.copilot_teleop:
        if not Path("/data/launcher/scene").read_text().strip().endswith("/copilot.json"):
            p.error("实体入口需要 Copilot 场景")
        a.worker_log.parent.mkdir(parents=True, exist_ok=True)
        log = a.worker_log.open("a")
        worker = subprocess.Popen(
            [
                "/usr/bin/python3",
                "-B",
                str(ROOT / "quest_vr_control.py"),
                "--ros-args",
                "-r",
                "/remote/vr_data:=/quest/copilot/vr_data",
                "-r",
                "/copilot/state:=/quest/copilot/state",
                "-r",
                "/copilot/reward:=/quest/copilot/reward",
                "-r",
                "/wbc/arm_go_pose:=/quest/copilot/arm_go_pose",
            ],
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    app["ui_worker"] = worker
    try:
        web.run_app(app, host=a.host, port=a.port, ssl_context=tls, access_log=None)
    finally:
        if worker and worker.poll() is None:
            os.killpg(worker.pid, signal.SIGTERM)
            try:
                worker.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
                worker.wait()
        if log:
            log.close()


if __name__ == "__main__":
    main()
