"""Local UI fixture. Control sessions use the pure input converter and synthetic feedback."""

import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiohttp import web

import copilot_teleop
import copilot_vr_input
import lerobot_jobs
from quest_native_input import NativeVRInput
from quest_server import create_app
from recording_data import write_json

messages = []
sockets = set()
statuses = {
    "authenticated": True,
    "receiver": "connected",
    "scene": "copilot",
    "controller": "running",
    "bridge": {"state": "connected"},
    "teleop_available": True,
    "ready_for_teleop": True,
    "session_active": False,
    "checked_ms_ago": 0,
    "feedback": {
        "/hal/" + side + "_" + channel: {"state": "received", "age_ms": 12}
        for side in ("left", "right")
        for channel in ("arm_data", "ee_data")
    },
}


class Status:
    async def snapshot(self, *args):
        return statuses


async def control(request, state):
    ws = web.WebSocketResponse()
    state["owner"] = True
    try:
        await ws.prepare(request)
        sockets.add(ws)
        messages.append(dict(op="socket_connected"))
        base = dict(mode="factory_vr_drive", preview=False, ticket="ui-session")
        await ws.send_json(dict(**base, state="原厂节点就绪，先松握再接管"))
        adapter = NativeVRInput()
        recording = False
        y_down = False
        async for event in ws:
            if event.type != web.WSMsgType.TEXT:
                break
            sample = json.loads(event.data)
            messages.append(sample)
            if sample.get("op") == "sample":
                converted = adapter.update(sample, time.monotonic())
                record = dict(value=[0.1, -0.2, 0.3, 0.4, -0.5, 0.6, 0.7], age_ms=15)
                route = dict(
                    commands={
                        "left": record,
                        "right": record,
                        "left_jaw": dict(value=0.3),
                        "right_jaw": dict(value=0.6),
                    },
                    actual={
                        "left": record,
                        "right": record,
                        "left_jaw": dict(value=36.0, age_ms=18),
                        "right_jaw": dict(value=72.0, age_ms=18),
                    },
                )
                route["controls"] = (
                    {}
                    if sample["seq"] == 1
                    else dict(
                        resetting=False,
                        linear=0.1,
                        angular=-0.1,
                        head=[0.2, -0.1],
                        waist=[0.3, 0.2],
                        head_ready=True,
                        waist_ready=True,
                        head_active=True,
                        waist_active=False,
                    )
                )
                y = converted["message"]["vr_controller_states"][0]["key_two"]
                if y and not y_down:
                    recording = not recording
                y_down = y
                await ws.send_json(
                    dict(
                        **base,
                        seq=sample["seq"],
                        state=converted["reason"] or "原厂遥操已接收输入",
                        vr_data=converted["message"],
                        hands={"left": True, "right": True},
                        factory_route=route,
                        recording=dict(
                            state="recording" if recording else "idle",
                            duration_s=3.0,
                            uid="ui-recording",
                            error="",
                        ),
                    )
                )
    finally:
        sockets.discard(ws)
        state["owner"] = False
    return ws


async def main():
    copilot_teleop.session = control
    copilot_vr_input.check_session = control
    app = create_app("ui-fixture-key", "unused", live=True)
    recording_override = {}
    original_snapshot = app["recorder"].snapshot
    app["recorder"].snapshot = lambda: {**original_snapshot(), **recording_override}
    fixture = tempfile.TemporaryDirectory()
    app["recorder"].root = Path(fixture.name)
    app["recorder"].state_path = Path(fixture.name) / "active.json"
    app["recorder"].export_root = Path(fixture.name) / "exports"
    uid = str(uuid.uuid4())
    folder = Path(fixture.name) / uid / "quest"
    folder.mkdir(parents=True)
    (folder / "episode.json").write_text(
        json.dumps(
            dict(
                uid=uid,
                source="quest",
                version="quest-recording-1",
                task_mode="ODC",
                state="saved",
                started_ns=time.time_ns(),
                description="界面测试样本",
                label="unmarked",
                frames=99,
                validation=dict(camera_count=7, warnings=[]),
            )
        ),
        encoding="utf-8",
    )
    (folder / "input.jsonl").write_text("{}\n")
    (folder / "alignment.json").write_text("{}")
    (folder.parent / "record").mkdir()
    (folder.parent / "record/raw_joints.h5").touch()
    for index, (description, label, warnings) in enumerate(
        [
            ("将物品放入托盘", "success", []),
            ("抓取与放置测试", "failed", []),
            ("手柄追踪检查", "unmarked", ["部分时段 Quest 输入暂停，G01 相机继续采集"]),
        ],
        1,
    ):
        sample_uid = str(uuid.uuid4())
        q = Path(fixture.name) / sample_uid / "quest"
        q.mkdir(parents=True)
        write_json(
            q / "episode.json",
            dict(
                uid=sample_uid,
                source="quest",
                version="quest-recording-1",
                task_mode="ODC",
                state="saved_with_warnings" if warnings else "saved",
                started_ns=time.time_ns() - index * 600 * 10**9,
                description=description,
                label=label,
                frames=1400 - index * 200,
                validation=dict(camera_count=7, warnings=warnings),
            ),
        )
        (q / "input.jsonl").write_text("{}\n")
        (q / "alignment.json").write_text("{}")
        (q.parent / "record").mkdir()
        (q.parent / "record/raw_joints.h5").touch()
    fake_python = Path(fixture.name) / "python"
    fake_python.touch()
    lerobot_jobs.PYTHON = fake_python

    async def fake_export(job):
        await asyncio.sleep(0.2)
        Path(job["archive"]).write_bytes(b"UI fixture LeRobot download")
        s = Path(job["archive"]).stat()
        write_json(
            app["lerobot_jobs"].job_folder(job["id"]) / "progress.json",
            dict(
                state="complete",
                frames=30,
                episodes=1,
                cache_verified=True,
                bytes=s.st_size,
                archive_mtime_ns=s.st_mtime_ns,
                elapsed_s=0.2,
                stage_seconds={"converting": 0.15, "packing": 0.05},
            ),
        )

    app["lerobot_jobs"].run = fake_export
    with closing(sqlite3.connect(Path(fixture.name) / "dlb.db")) as db, db:
        db.execute(
            "create table tasks(uuid text,record_path text,task_mode integer,status integer default 3)"
        )
        for q in Path(fixture.name).glob("*/quest/episode.json"):
            db.execute(
                "insert into tasks(uuid,record_path,task_mode) values(?,?,3)",
                (q.parent.parent.name, str(q.parent.parent)),
            )

    class NativeFixture:
        async def delete(self, uid):
            with closing(sqlite3.connect(Path(fixture.name) / "dlb.db")) as db, db:
                db.execute("delete from tasks where uuid=?", (uid,))
            return {"status": 0}

    app["recorder"].dlb = NativeFixture()

    async def many_samples(request):
        ids = []
        with closing(sqlite3.connect(Path(fixture.name) / "dlb.db")) as db, db:
            for index in range(23):
                uid = str(uuid.uuid4())
                q = Path(fixture.name) / uid / "quest"
                q.mkdir(parents=True)
                write_json(
                    q / "episode.json",
                    dict(
                        uid=uid,
                        source="quest",
                        version="quest-recording-1",
                        task_mode="ODC",
                        state="saved",
                        description="批量删除测试 " + str(index),
                        started_ns=time.time_ns(),
                        frames=1,
                    ),
                )
                (q / "input.jsonl").write_text("{}\n")
                ids.append(uid)
                db.execute(
                    "insert into tasks(uuid,record_path,task_mode) values(?,?,3)",
                    (uid, str(q.parent)),
                )
        return web.json_response({"ids": ids})

    app.router.add_post("/__test/many", many_samples)
    app["lobby_status"] = Status()

    async def history(request):
        return web.json_response(messages)

    async def set_status(request):
        statuses.update(await request.json())
        return web.json_response({"ok": True})

    app.router.add_get("/__test/messages", history)
    app.router.add_post("/__test/status", set_status)

    async def set_recording(request):
        recording_override.clear()
        recording_override.update(await request.json())
        return web.json_response({"ok": True})

    app.router.add_post("/__test/recording", set_recording)

    async def jobs_demo(request):
        data = await request.json()
        for name, state in [("ui-running", "converting"), ("ui-failed", "failed")]:
            job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, name))
            p = app["lerobot_jobs"].job_folder(job_id)
            p.mkdir(parents=True, exist_ok=True)
            write_json(
                p / "request.json",
                dict(
                    id=job_id,
                    name="示例：整理收纳盒" if state == "converting" else "示例：检查未完成样本",
                    uids=[uid],
                    created_ns=time.time_ns(),
                ),
            )
            write_json(
                p / "progress.json",
                dict(
                    state=state,
                    episode=1,
                    episodes=2,
                    frame=data.get("frame", 320),
                    frames=653,
                    elapsed_s=48.2,
                    stage_seconds={"preparing": 12.4, "converting": 35.8},
                    error="源样本的相机文件不完整，请检查后重试。" if state == "failed" else "",
                    cameras={
                        "observation.images.head": dict(
                            encoded=318, submitted=320, encode_seconds=19.2, statistics_seconds=0.3
                        )
                    },
                ),
            )
        return web.json_response({"ok": True})

    app.router.add_post("/__test/jobs-demo", jobs_demo)

    async def disconnect(request):
        for ws in list(sockets):
            await ws.close()
        return web.json_response({"ok": True})

    app.router.add_post("/__test/disconnect", disconnect)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    print("http://127.0.0.1:" + str(port) + "/#ui-fixture-key", flush=True)
    print("Local demo with synthetic data. Press Ctrl+C to quit.", file=sys.stderr, flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        fixture.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
