"""Paired recording status, local annotations, validation and native-format downloads."""

import asyncio
import json
import secrets
import time

from aiohttp import web

from recording_data import episode_path, export_episode, inspect_episode, write_json
from recording_management import guarded


def authorize(request):
    supplied = request.headers.get("Authorization", "")
    if not supplied.isascii() or not secrets.compare_digest(
        supplied, "Bearer " + request.app["state"]["key"]
    ):
        raise web.HTTPForbidden()


async def status(request):
    authorize(request)
    manager = request.app["recorder"]
    return web.json_response(
        dict(
            current=manager.snapshot(),
            native_export_active=any(
                not task.done() for task in request.app["record_exports"].values()
            ),
            data_operation_active=request.app["record_data_lock"].locked(),
            episodes=await asyncio.to_thread(manager.list_episodes),
        ),
        headers={"Cache-Control": "no-store"},
    )


@guarded
async def settings(request):
    authorize(request)
    manager = request.app["recorder"]
    data = await request.json()
    description = data.get("description", "")
    if not isinstance(description, str) or not description.strip() or len(description) > 1000:
        raise web.HTTPBadRequest(text="任务说明需为 1–1000 字符")
    manager.description = description.strip()
    return web.json_response(manager.snapshot())


async def stop(request):
    authorize(request)
    request.app["recorder"].request_stop("operator_page")
    return web.json_response(request.app["recorder"].snapshot())


def folder_for(request):
    try:
        folder = episode_path(request.app["recorder"].root, request.match_info["uid"])
        meta = json.loads((folder / "quest/episode.json").read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise web.HTTPNotFound()
    if meta.get("state") in ("starting", "recording", "stopping", "processing"):
        raise web.HTTPConflict(text="样本仍在录制或整理")
    return folder, meta


@guarded
async def annotate(request):
    authorize(request)
    folder_for(request)
    data = await request.json()
    try:
        r = await request.app["recorder"].annotate(
            request.match_info["uid"], data.get("label", "unmarked"), data.get("description", "")
        )
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e))
    return web.json_response(r)


@guarded
async def inspect(request):
    authorize(request)
    folder, meta = folder_for(request)
    # A failed finalization can be inspected again without restarting recording.
    if not (folder / "record/raw_joints.h5").exists():
        raise web.HTTPConflict(text="原厂 HDF5 尚未生成")
    result = await asyncio.to_thread(inspect_episode, folder)
    if meta.get("dropped"):
        result["warnings"].append("Quest 输入未写入帧数：" + str(meta["dropped"]))
    meta["validation"] = result
    meta["state"] = "saved_with_warnings" if result["warnings"] or meta.get("error") else "saved"
    await asyncio.to_thread(write_json, folder / "quest/episode.json", meta)
    return web.json_response(meta)


@guarded
async def export(request):
    authorize(request)
    folder, meta = folder_for(request)
    if not (folder / "quest/alignment.json").exists():
        raise web.HTTPConflict(text="请先完成数据检查")
    jobs = request.app["record_exports"]
    uid = folder.name
    if uid not in jobs or jobs[uid].done():
        destination = request.app["recorder"].export_root / (uid + ".zip")
        jobs[uid] = asyncio.create_task(asyncio.to_thread(export_episode, folder, destination))
    path = await asyncio.shield(jobs[uid])
    token = secrets.token_urlsafe(32)
    tokens = request.app["record_downloads"]
    now = time.monotonic()
    for old, (_, expiry) in list(tokens.items()):
        if expiry < now:
            del tokens[old]
    tokens[token] = (path, now + 900)
    return web.json_response(
        dict(url="/api/recordings/download?token=" + token, bytes=path.stat().st_size)
    )


async def download(request):
    entry = request.app["record_downloads"].get(request.query.get("token", ""))
    if not entry or entry[1] < time.monotonic():
        raise web.HTTPForbidden()
    return web.FileResponse(
        entry[0],
        headers={
            "Content-Disposition": 'attachment; filename="' + entry[0].name + '"',
            "Cache-Control": "no-store",
        },
    )


async def lifecycle(app):
    manager = app["recorder"]
    manager.job = asyncio.create_task(manager.recover())
    yield
    await manager.close()


def register(app):
    from recording_management import register as register_management

    register_management(app)
    app["record_exports"] = {}
    app["record_downloads"] = {}
    app.cleanup_ctx.append(lifecycle)
    app.router.add_get("/api/recordings", status)
    app.router.add_put("/api/recordings/settings", settings)
    app.router.add_post("/api/recordings/stop", stop)
    app.router.add_get("/api/recordings/download", download)
    app.router.add_put("/api/recordings/{uid}/annotation", annotate)
    app.router.add_post("/api/recordings/{uid}/inspect", inspect)
    app.router.add_post("/api/recordings/{uid}/export", export)
