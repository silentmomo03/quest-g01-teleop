"""Deletion of explicitly owned Quest samples and exports, with shared operation locks."""

import asyncio
import json
import re
import secrets
import shutil
import sqlite3
import time
import uuid
import zipfile
from contextlib import closing
from functools import wraps
from pathlib import Path

from aiohttp import web

from recording_data import episode_path, write_json

BUSY = {"starting", "recording", "stopping", "processing"}


def receiver_inhibited():
    return (
        Path("/var/lib/quest-g01/maintenance").exists()
        or Path("/run/quest-g01/recovery-inhibit").exists()
    )


def guarded(handler):
    @wraps(handler)
    async def run(request):
        async with request.app["record_data_lock"]:
            if receiver_inhibited():
                raise web.HTTPServiceUnavailable(reason="receiver maintenance in progress")
            task = asyncio.create_task(handler(request))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # Keep the lock until thread/HTTP side effects finish even if the client leaves.
                await task
                raise

    return run


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def owned_sample(root, uid):
    p = episode_path(root, uid)
    meta = read(p / "quest/episode.json")
    if (
        meta.get("uid") != uid
        or meta.get("source") != "quest"
        or meta.get("version") != "quest-recording-1"
        or meta.get("task_mode") != "ODC"
    ):
        raise ValueError("不是本项目确认的 Quest 采集数据，拒绝删除")
    if not (p / "quest/input.jsonl").is_file():
        raise ValueError("缺少 Quest 来源记录")
    return p, meta


def no_links(p):
    if p.is_symlink() or any(x.is_symlink() for x in p.rglob("*")):
        raise ValueError("目录包含符号链接，不能作为本项目数据删除")


def native_archive(root, uid):
    if str(uuid.UUID(uid)) != uid:
        raise ValueError("样本编号无效")
    p = root / (uid + ".zip")
    if p.is_symlink() or p.resolve().parent != root.resolve():
        raise ValueError("导出路径无效")
    with zipfile.ZipFile(p) as archive:
        info = archive.getinfo(uid + "/quest/episode.json")
        if info.file_size > 1024 * 1024:
            raise ValueError("来源信息异常")
        meta = json.loads(archive.read(info))
    if (
        meta.get("uid") != uid
        or meta.get("source") != "quest"
        or meta.get("version") != "quest-recording-1"
    ):
        raise ValueError("不是本项目的 Quest 原厂导出包")
    return p, meta


def export_paths(app, job_id):
    jobs = app["lerobot_jobs"]
    folder = jobs.job_folder(job_id)
    job = read(folder / "request.json")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", job["name"]):
        raise ValueError("导出名称无效")
    root = jobs.root.resolve()
    output = root / (job["name"] + "-" + job_id[:8])
    archive = output.with_name(output.name + ".zip")
    if (
        Path(job["source_root"]).resolve() != app["recorder"].root.resolve()
        or Path(job["output"]) != output
        or Path(job["archive"]) != archive
        or job["id"] != job_id
    ):
        raise ValueError("导出路径或来源不属于当前 Quest 项目")
    for p in (folder, output, archive):
        if p.is_symlink() or p.resolve().parent not in (root, root / ".jobs"):
            raise ValueError("导出路径异常")
    # New requests carry explicit ownership; older completed exports carry our writer's metadata.
    if job.get("source") != "quest":
        try:
            info = read(output / "meta/info.json")
            sources = read(output / "source_manifest.json")["sources"]
            if (
                info.get("robot_type") != "agibot_g01_quest_arms_grippers"
                or [s["uid"] for s in sources] != job["uids"]
            ):
                raise ValueError("无法确认旧导出属于 Quest")
        except FileNotFoundError:
            for uid in job["uids"]:
                owned_sample(app["recorder"].root, uid)
    return job, folder, output, archive


def occupied(app, uid):
    m = app["recorder"]
    if m.uid == uid and m.phase in BUSY:
        return "样本正在录制或整理"
    native = app["record_exports"].get(uid)
    if native and not native.done():
        return "样本正在打包"
    for job_id, task in app["lerobot_jobs"].tasks.items():
        if (
            not task.done()
            and uid in read(app["lerobot_jobs"].job_folder(job_id) / "request.json")["uids"]
        ):
            return "样本被排队或运行中的导出任务使用"
    return None


def invalidate(app, paths):
    targets = {p.resolve() for p in paths}
    for token, (p, _) in list(app["record_downloads"].items()):
        if p.resolve() in targets:
            app["record_downloads"].pop(token, None)


def verify_factory_record(root, uid):
    """Read-only DB check before invoking native DELETE; never edit its database ourselves."""
    db = root / "dlb.db"
    if not db.exists():
        raise ValueError("原厂任务数据库不可用")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "select record_path,task_mode,status from tasks where uuid=?", (uid,)
        ).fetchone()
    if row is None:
        return False
    if Path(row[0]).resolve() != root.resolve() / uid or row[1] != 3:
        raise ValueError("原厂任务目录或 ODC 模式不匹配")
    if row[2] != 3:
        raise ValueError("原厂任务尚未处于已停止状态")
    return True


async def delete_sample(app, uid):
    manager = app["recorder"]
    folder, meta = await asyncio.to_thread(owned_sample, manager.root, uid)
    reason = occupied(app, uid)
    if reason or meta.get("state") in BUSY:
        raise ValueError(reason or "样本仍在整理")
    if meta.get("state") not in ("saved", "saved_with_warnings"):
        raise ValueError("请先完成样本保存或重新检查")
    await asyncio.to_thread(no_links, folder)
    exists = await asyncio.to_thread(verify_factory_record, manager.root, uid)
    if exists:
        await manager.dlb.delete(uid)
        if await asyncio.to_thread(verify_factory_record, manager.root, uid):
            raise RuntimeError("原厂任务记录未删除")
    # Some factory builds remove only the task entry; the exact owned directory is still ours.
    if folder.exists():
        await asyncio.to_thread(shutil.rmtree, folder)
    if manager.uid == uid:
        manager.uid = None
        manager.phase = "idle"
        manager.started_ns = None
        manager.ended_ns = None
        manager.frames = 0
        manager.error = ""
        manager.meta = {}
    cache = app["lerobot_jobs"].root / ".episodes" / uid
    if cache.exists():
        if cache.is_symlink() or cache.parent.is_symlink():
            raise ValueError("样本已删除，但缓存路径异常")
        await asyncio.to_thread(shutil.rmtree, cache)


async def delete_export(app, identifier):
    kind, uid = identifier.split(":", 1)
    if kind == "native":
        path, _ = await asyncio.to_thread(native_archive, app["recorder"].export_root, uid)
        task = app["record_exports"].get(uid)
        if task and not task.done():
            raise ValueError("原厂包正在生成")
        path.unlink()
        invalidate(app, [path])
        app["record_exports"].pop(uid, None)
    elif kind == "lerobot":
        job, folder, output, archive = await asyncio.to_thread(export_paths, app, uid)
        task = app["lerobot_jobs"].tasks.get(uid)
        if task and not task.done():
            raise ValueError("导出任务尚在运行或排队")
        for p in (output, folder):
            if p.exists():
                await asyncio.to_thread(no_links, p)
        job["source"] = "quest"
        write_json(folder / "request.json", job)
        # Leave provenance until all payload deletion succeeds, so failures can be retried.
        if output.exists():
            await asyncio.to_thread(shutil.rmtree, output)
        archive.unlink(missing_ok=True)
        archive.with_suffix(".partial").unlink(missing_ok=True)
        temp = app["lerobot_jobs"].root / ".tmp" / uid
        if temp.exists():
            if temp.parent.is_symlink():
                raise ValueError("临时目录路径异常")
            await asyncio.to_thread(no_links, temp)
            await asyncio.to_thread(shutil.rmtree, temp)
        await asyncio.to_thread(shutil.rmtree, folder)
        invalidate(app, [archive])
    else:
        raise ValueError("导出类型无效")


@guarded
async def remove(request):
    from recording_api import authorize

    authorize(request)
    body = await request.json()
    ids = body.get("ids") if isinstance(body, dict) else None
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 100
        or any(not isinstance(x, str) for x in ids)
        or len(set(ids)) != len(ids)
    ):
        raise web.HTTPBadRequest(text="请选择 1–100 条不重复的数据")
    result = []
    for item in ids:
        try:
            if request.path.endswith("/exports/delete"):
                await delete_export(request.app, item)
            else:
                await delete_sample(request.app, item)
            result.append(dict(id=item, deleted=True))
        except (
            ValueError,
            KeyError,
            OSError,
            RuntimeError,
            sqlite3.Error,
            zipfile.BadZipFile,
        ) as error:
            result.append(dict(id=item, deleted=False, error=str(error)))
    return web.json_response(dict(results=result))


async def exports(request):
    from recording_api import authorize

    authorize(request)
    app = request.app

    def listing():
        rows = app["lerobot_jobs"].rows()
        for row in rows:
            row["kind"] = "lerobot"
            row["delete_id"] = "lerobot:" + row["id"]
            try:
                export_paths(app, row["id"])
                row["deletable"] = row["state"] in ("complete", "failed")
            except (ValueError, KeyError, OSError):
                row["deletable"] = False
        for p in app["recorder"].export_root.glob("*.zip"):
            try:
                _, meta = native_archive(app["recorder"].export_root, p.stem)
                rows.append(
                    dict(
                        id=p.stem,
                        delete_id="native:" + p.stem,
                        kind="native",
                        name=meta.get("description") or p.stem,
                        uids=[p.stem],
                        state="complete",
                        created_ns=p.stat().st_mtime_ns,
                        bytes=p.stat().st_size,
                        deletable=True,
                    )
                )
            except (ValueError, KeyError, OSError, zipfile.BadZipFile):
                continue
        return sorted(rows, key=lambda r: r["created_ns"], reverse=True)

    return web.json_response(
        dict(jobs=await asyncio.to_thread(listing)), headers={"Cache-Control": "no-store"}
    )


@guarded
async def native_download(request):
    from recording_api import authorize

    authorize(request)
    try:
        p, _ = await asyncio.to_thread(
            native_archive, request.app["recorder"].export_root, request.match_info["uid"]
        )
    except (ValueError, KeyError, OSError, zipfile.BadZipFile):
        raise web.HTTPNotFound()
    token = secrets.token_urlsafe(32)
    request.app["record_downloads"][token] = (p, time.monotonic() + 900)
    return web.json_response(
        dict(url="/api/recordings/download?token=" + token, bytes=p.stat().st_size)
    )


def register(app):
    app["record_data_lock"] = asyncio.Lock()
    app.router.add_post("/api/recordings/delete", remove)
    app.router.add_post("/api/recordings/exports/delete", remove)
    app.router.add_get("/api/recordings/exports", exports)
    app.router.add_post("/api/recordings/exports/native/{uid}/download", native_download)
