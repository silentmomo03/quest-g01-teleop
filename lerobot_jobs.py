"""Authenticated, single-worker LeRobot export jobs; no ML imports in the receiver."""

import asyncio
import json
import os
import re
import secrets
import signal
import time
import uuid
from pathlib import Path

from aiohttp import web

from lerobot_cache import fingerprint
from recording_api import authorize
from recording_data import episode_path, write_json
from recording_management import guarded, owned_sample

PYTHON = Path("/opt/quest-g01/lerobot-env/bin/python")
ACTIVE = {
    "queued",
    "starting",
    "preparing",
    "converting",
    "encoding",
    "finalizing",
    "validating",
    "packing",
}


class ExportJobs:
    def __init__(self, app):
        self.app = app
        self.lock = asyncio.Lock()
        self.tasks = {}
        self.processes = {}

    @property
    def root(self):
        return self.app["recorder"].export_root / "lerobot"

    def job_folder(self, job_id):
        if str(uuid.UUID(job_id)) != job_id:
            raise ValueError("导出任务编号无效")
        root = self.root.resolve()
        p = root / ".jobs" / job_id
        if p.resolve().parent != root / ".jobs":
            raise ValueError("导出任务路径无效")
        return p

    def rows(self):
        result = []
        for p in (self.root / ".jobs").glob("*/request.json"):
            try:
                job = json.loads(p.read_text(encoding="utf-8"))
                status = json.loads((p.parent / "progress.json").read_text(encoding="utf-8"))
                if (
                    job.get("fingerprint")
                    and status.get("state") == "complete"
                    and not status.get("cache_verified")
                ):
                    status["state"] = "validating"
                result.append(
                    dict(
                        id=job["id"],
                        name=job["name"],
                        uids=job["uids"],
                        created_ns=job["created_ns"],
                        **status,
                    )
                )
            except (OSError, ValueError, KeyError):
                continue
        return sorted(result, key=lambda x: x["created_ns"], reverse=True)

    def cached(self, key):
        for p in (self.root / ".jobs").glob("*/request.json"):
            try:
                job = json.loads(p.read_text(encoding="utf-8"))
                if job.get("fingerprint") != key:
                    continue
                status = json.loads((p.parent / "progress.json").read_text(encoding="utf-8"))
                if job["id"] in self.tasks and not self.tasks[job["id"]].done():
                    return job["id"]
                archive = Path(job["archive"])
                if archive.resolve().parent != self.root.resolve():
                    continue
                if (
                    status.get("state") == "complete"
                    and status.get("cache_verified")
                    and archive.is_file()
                ):
                    s = archive.stat()
                    if s.st_size == status["bytes"] and s.st_mtime_ns == status.get(
                        "archive_mtime_ns"
                    ):
                        return job["id"]
            except (OSError, ValueError, KeyError):
                continue
        return None

    async def start(self, name, uids):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
            raise ValueError("数据集名称使用 1–64 位字母、数字、下划线或短横线")
        if (
            not isinstance(uids, list)
            or not 1 <= len(uids) <= 100
            or any(not isinstance(u, str) for u in uids)
            or len(set(uids)) != len(uids)
        ):
            raise ValueError("请选择 1–100 条不重复的样本")
        for uid in uids:
            p = episode_path(self.app["recorder"].root, uid)
            p, meta = owned_sample(self.app["recorder"].root, uid)
            if meta.get("state") not in ("saved", "saved_with_warnings"):
                raise ValueError(uid + " 尚未保存完成")
            if not (p / "record/raw_joints.h5").is_file():
                raise ValueError(uid + " 缺少原厂 HDF5")
        if not PYTHON.is_file():
            raise ValueError("LeRobot 独立导出环境尚未安装")
        key = await asyncio.to_thread(fingerprint, self.app["recorder"].root, name, uids)
        cached = self.cached(key)
        if cached:
            return cached, True
        job_id = str(uuid.uuid4())
        folder = self.job_folder(job_id)
        folder.mkdir(parents=True)
        output = self.root / (name + "-" + job_id[:8])
        job = dict(
            id=job_id,
            name=name,
            uids=uids,
            source_root=str(self.app["recorder"].root),
            output=str(output),
            archive=str(output) + ".zip",
            created_ns=time.time_ns(),
            fingerprint=key,
            temp_root=str(self.root / ".tmp" / job_id),
            cache_root=str(self.root / ".episodes"),
            source="quest",
        )
        write_json(folder / "request.json", job)
        write_json(folder / "progress.json", dict(state="queued", updated_ns=time.time_ns()))
        task = asyncio.create_task(self.run(job))
        self.tasks[job_id] = task
        task.add_done_callback(lambda _: self.tasks.pop(job_id, None))
        return job_id, False

    async def run(self, job):
        folder = self.job_folder(job["id"])
        proc = None
        try:
            async with self.lock:
                job["fingerprint"] = await asyncio.to_thread(
                    fingerprint, job["source_root"], job["name"], job["uids"]
                )
                write_json(folder / "request.json", job)
                write_json(
                    folder / "progress.json", dict(state="starting", updated_ns=time.time_ns())
                )
                temp_root = Path(job["temp_root"])
                temp_root.mkdir(parents=True, exist_ok=True)
                temp_root.chmod(0o755)
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if k not in ("PYTHONPATH", "LD_LIBRARY_PATH", "LD_PRELOAD")
                }
                env.update(
                    PATH=str(PYTHON.parent) + ":/usr/bin:/bin",
                    HF_HUB_OFFLINE="1",
                    HF_DATASETS_OFFLINE="1",
                    HF_HOME=str(self.root / ".cache"),
                    OMP_NUM_THREADS="2",
                    OPENBLAS_NUM_THREADS="2",
                    MKL_NUM_THREADS="2",
                    TOKENIZERS_PARALLELISM="false",
                    PYTHONUNBUFFERED="1",
                    TMPDIR=str(temp_root),
                )
                with (folder / "worker.log").open("wb") as log:
                    proc = await asyncio.create_subprocess_exec(
                        str(PYTHON),
                        "-B",
                        str(Path(__file__).with_name("lerobot_export.py")),
                        str(folder / "request.json"),
                        env=env,
                        stdout=log,
                        stderr=log,
                        start_new_session=True,
                        umask=0o022,
                    )
                    self.processes[job["id"]] = proc
                    code = await proc.wait()
                status = json.loads((folder / "progress.json").read_text(encoding="utf-8"))
                if code or status.get("state") != "complete":
                    raise RuntimeError(status.get("error") or "导出进程退出，代码 " + str(code))
                after = await asyncio.to_thread(
                    fingerprint, job["source_root"], job["name"], job["uids"]
                )
                if after != job["fingerprint"]:
                    raise RuntimeError("源样本在导出期间发生变化，请重新导出")
                status.update(
                    cache_verified=True, archive_mtime_ns=Path(job["archive"]).stat().st_mtime_ns
                )
                write_json(folder / "progress.json", status)
        except asyncio.CancelledError:
            if proc and proc.returncode is None:
                os.killpg(proc.pid, signal.SIGTERM)
                await proc.wait()
            write_json(
                folder / "progress.json",
                dict(state="failed", error="服务重启，导出中断；原始样本未修改"),
            )
            raise
        except Exception as e:
            write_json(folder / "progress.json", dict(state="failed", error=str(e)))
        finally:
            self.processes.pop(job["id"], None)


@guarded
async def create(request):
    authorize(request)
    body = await request.json()
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="请求格式无效")
    try:
        job_id, reused = await request.app["lerobot_jobs"].start(body.get("name"), body.get("uids"))
    except (ValueError, OSError, KeyError) as e:
        raise web.HTTPBadRequest(text=str(e))
    return web.json_response(dict(id=job_id, reused=reused), status=200 if reused else 202)


async def listing(request):
    authorize(request)
    return web.json_response(
        dict(jobs=await asyncio.to_thread(request.app["lerobot_jobs"].rows)),
        headers={"Cache-Control": "no-store"},
    )


async def download(request):
    authorize(request)
    try:
        folder = request.app["lerobot_jobs"].job_folder(request.match_info["job_id"])
        job = json.loads((folder / "request.json").read_text(encoding="utf-8"))
        status = json.loads((folder / "progress.json").read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise web.HTTPNotFound()
    if status.get("state") != "complete" or (
        job.get("fingerprint") and not status.get("cache_verified")
    ):
        raise web.HTTPConflict(text="导出尚未完成")
    archive = Path(job["archive"])
    if (
        archive.resolve().parent != request.app["lerobot_jobs"].root.resolve()
        or not archive.is_file()
    ):
        raise web.HTTPNotFound()
    token = secrets.token_urlsafe(32)
    request.app["record_downloads"][token] = (archive, time.monotonic() + 900)
    return web.json_response(
        dict(url="/api/recordings/download?token=" + token, bytes=archive.stat().st_size)
    )


async def lifecycle(app):
    jobs = app["lerobot_jobs"]
    for row in jobs.rows():
        if row["state"] in ACTIVE:
            write_json(
                jobs.job_folder(row["id"]) / "progress.json",
                dict(state="failed", error="上次服务退出时导出未完成，请重新导出"),
            )
    yield
    tasks = list(jobs.tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def register(app):
    app["lerobot_jobs"] = ExportJobs(app)
    app.cleanup_ctx.append(lifecycle)
    app.router.add_get("/api/recordings/lerobot", listing)
    app.router.add_post("/api/recordings/lerobot", create)
    app.router.add_post("/api/recordings/lerobot/{job_id}/download", download)
