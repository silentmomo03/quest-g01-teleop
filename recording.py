"""Quest episode control over the installed DLB offline recorder."""

import asyncio
import json
import time
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout

from recording_data import episode_path, inspect_episode, write_json


class DLB:
    def __init__(self, url="http://127.0.0.1:12345"):
        self.url = url

    async def request(self, method, path, body=None):
        async with ClientSession(timeout=ClientTimeout(total=15)) as c:
            async with c.request(method, self.url + path, json=body) as r:
                data = await r.json(content_type=None)
                if (
                    r.status != 200
                    or data.get("error")
                    or (isinstance(data.get("status"), int) and data["status"] != 0)
                ):
                    raise RuntimeError("原厂录制：" + str(data.get("error") or r.status))
                return data

    async def start(self, description):
        return await self.request(
            "POST",
            "/record_task",
            dict(
                task_info=dict(
                    task_mode="ODC",
                    task_id=0,
                    countdown=0,
                    duration=32767,
                    episode_token="",
                    text=json.dumps(
                        dict(description=description, extra=["quest-local"]), ensure_ascii=False
                    ),
                )
            ),
        )

    async def query(self, uid):
        return await self.request("GET", "/record_task?uuid=" + uid)

    async def stop(self, uid):
        return await self.request(
            "PUT", "/record_task?uuid=" + uid, dict(action="stop", auto_upload=False)
        )

    async def delete(self, uid):
        return await self.request("DELETE", "/offline_instance?uuid=" + uid)

    async def finalize_offline(self, uid):
        try:
            status = await self.query(uid)
        except RuntimeError as e:
            # A previous confirmation may have succeeded before the HTTP reply was lost.
            # Never change another task when this UUID is no longer current.
            if "task not recording:" in str(e):
                return {"already_released": True}
            raise
        if (
            status.get("status") != "STOPPED"
            or status.get("meta_info", {}).get("task_mode") != "ODC"
        ):
            raise RuntimeError("仅支持已停止的 ODC 本地任务结束确认")
        # G01 2.3.4 UpdateTask: ODC skips UploadTask here, retaining files and clearing
        # recording_task_. This is distinct from upload2cloud. Never use for TDC/IDC.
        return await self.request(
            "PUT", "/record_task?uuid=" + uid, dict(action="upload", data_type=0)
        )


class RecordingManager:
    def __init__(
        self,
        root=Path("/data/record"),
        state_path=Path("/data/agi/quest-service/recording-active.json"),
        dlb=None,
    ):
        self.root = Path(root)
        self.state_path = Path(state_path)
        self.dlb = dlb or DLB()
        self.export_root = self.state_path.parent / "exports"
        self.phase = "idle"
        self.uid = None
        self.error = ""
        self.description = "Quest 遥操采集"
        self.started_ns = None
        self.ended_ns = None
        self.frames = 0
        self.dropped = 0
        self.job = None
        self.writer = None
        self.queue = None
        self.owner = None
        self.y_down = False
        self.stop_requested = False
        self.stop_reason = "operator"
        self.meta = {}
        self.input_paused = True
        self.input_reason = "awaiting_input"
        self.last_input_ns = None
        self.y_rearm = False

    def snapshot(self):
        end = self.ended_ns or time.time_ns()
        return dict(
            state=self.phase,
            uid=self.uid,
            error=self.error,
            frames=self.frames,
            dropped=self.dropped,
            duration_s=round((end - self.started_ns) / 1e9, 1) if self.started_ns else 0.0,
            description=self.description,
            input_paused=self.input_paused,
            input_reason=self.input_reason,
        )

    def attach(self, owner):
        if self.owner is not None and self.owner != owner:
            raise ValueError("采集会话仍在结束")
        self.owner = owner
        self.y_down = False
        self.y_rearm = self.phase in ("starting", "recording")

    def _input_event(self, event, reason, stamp):
        if self.phase in ("starting", "recording") and self.queue is not None:
            row = dict(
                event=event,
                reason=str(reason)[:100],
                time_ns=stamp,
                last_input_ns=self.last_input_ns,
            )
            try:
                self.queue.put_nowait({"_input_event": row})
            except asyncio.QueueFull:
                self.dropped += 1

    def pause_input(self, owner, reason="input_paused", stamp=None):
        if owner != self.owner:
            return
        if not self.input_paused:
            self._input_event("pause", reason, time.time_ns() if stamp is None else stamp)
        self.input_paused = True
        self.input_reason = reason
        self.y_rearm = self.phase in ("starting", "recording")

    def observe(self, owner, sample, packet, received_ns):
        if owner != self.owner:
            return
        if packet["reason"]:
            self.pause_input(owner, packet["reason"], received_ns)
        else:
            if self.input_paused:
                self._input_event("resume", "valid_input", received_ns)
            self.input_paused = False
            self.input_reason = ""
            self.last_input_ns = received_ns
        left = packet["message"]["vr_controller_states"][0]
        y = bool(left["key_two"])
        if not packet["reason"]:
            if self.y_rearm:
                if not y:
                    self.y_rearm = False
            elif y and not self.y_down:
                self.toggle()
        self.y_down = y
        if self.phase in ("starting", "recording") and self.queue is not None:
            # Never persist authentication/session tickets in an exported dataset.
            row = dict(
                received_ns=received_ns,
                input={k: v for k, v in sample.items() if k not in ("ticket", "key")},
                vr_data=packet["message"],
                input_error=packet["reason"],
            )
            try:
                self.queue.put_nowait(row)
            except asyncio.QueueFull:
                self.dropped += 1

    def toggle(self):
        if self.phase in ("starting", "recording", "error") and self.uid:
            self.request_stop()
            return
        if self.phase == "starting":
            self.stop_requested = True
            return
        if self.phase in ("stopping", "processing"):
            return
        self.phase = "starting"
        self.error = ""
        self.uid = None
        self.frames = self.dropped = 0
        self.started_ns = time.time_ns()
        self.ended_ns = None
        self.stop_requested = False
        self.stop_reason = "operator"
        self.queue = asyncio.Queue(maxsize=4096)
        self._input_event(
            "pause" if self.input_paused else "resume",
            self.input_reason or "recording_started",
            self.started_ns,
        )
        self.job = asyncio.create_task(self._start())

    async def _persist(self):
        self.meta.update(
            state=self.phase,
            ended_ns=self.ended_ns,
            frames=self.frames,
            dropped=self.dropped,
            error=self.error,
        )
        await asyncio.to_thread(
            write_json, episode_path(self.root, self.uid) / "quest/episode.json", self.meta
        )

    async def _start(self):
        try:
            result = await self.dlb.start(self.description)
            uid = result["record_uid"]
            folder = episode_path(self.root, uid)
            self.uid = uid
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(
                write_json, self.state_path, dict(uid=uid, started_ns=self.started_ns)
            )
            (folder / "quest").mkdir(parents=True, exist_ok=True)
            self.meta = dict(
                uid=uid,
                description=self.description,
                label="unmarked",
                source="quest",
                task_mode="ODC",
                auto_upload=False,
                started_ns=self.started_ns,
                version="quest-recording-1",
                input_topic="/quest/copilot/vr_data",
                clock="received_ns uses G01 Unix nanoseconds; browser clocks are retained separately",
            )
            self.writer = asyncio.create_task(self._write_inputs(folder / "quest/input.jsonl"))
            status = await self.dlb.query(uid)
            if status.get("status") != "RECORDING":
                raise RuntimeError("原厂未确认 RECORDING 状态")
            self.phase = "recording"
            await self._persist()
            if self.stop_requested:
                self.phase = "stopping"
                await self._stop()
        except Exception as e:
            self.phase = "error"
            self.error = str(e)
            if self.uid:
                try:
                    await self._persist()
                except OSError:
                    pass
                self.request_stop("start_confirmation_failed")

    async def _write_inputs(self, path):
        def append(batch):
            count = 0
            with (
                path.open("a", encoding="utf-8") as f,
                path.with_name("input_events.jsonl").open("a", encoding="utf-8") as events,
            ):
                for row in batch:
                    event = row.get("_input_event")
                    target = events if event is not None else f
                    target.write(
                        json.dumps(
                            event if event is not None else row,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
                    count += event is None
            return count

        try:
            path.touch(exist_ok=True)
            while True:
                row = await self.queue.get()
                if row is None:
                    break
                batch = [row]
                finished = False
                while len(batch) < 64 and not self.queue.empty():
                    row = self.queue.get_nowait()
                    if row is None:
                        finished = True
                        break
                    batch.append(row)
                self.frames += await asyncio.to_thread(append, batch)
                if finished:
                    break
        except Exception as e:
            self.error = "Quest 输入写入失败：" + str(e)
            self.dropped += len(batch) if "batch" in locals() else 0
            self.request_stop("input_write_error")

    def request_stop(self, reason="operator"):
        self.stop_requested = True
        self.stop_reason = reason
        if self.phase == "starting":
            return
        if self.uid and self.phase in ("recording", "error"):
            self.phase = "stopping"
            self.job = asyncio.create_task(self._stop())

    async def _stop(self):
        try:
            try:
                status = await self.dlb.query(self.uid)
                if status.get("status") != "STOPPED":
                    await self.dlb.stop(self.uid)
            except RuntimeError as e:
                if "task not recording:" not in str(e):
                    raise
            self.ended_ns = time.time_ns()
            self.phase = "processing"
            if self.writer and not self.writer.done():
                await self.queue.put(None)
                await self.writer
            self.meta["stop_reason"] = self.stop_reason
            await self._persist()
            await self._finish()
        except Exception as e:
            self.phase = "error"
            self.error = str(e)
            try:
                await self._persist()
            except OSError:
                pass

    async def _finish(self):
        folder = episode_path(self.root, self.uid)
        # DLB stops capture first, then converts and validates asynchronously.
        for _ in range(180):
            meta = folder / "meta_info.json"
            try:
                native = await asyncio.to_thread(
                    lambda: json.loads(meta.read_text(encoding="utf-8"))
                )
                if "data_validate" in native and (folder / "record/raw_joints.h5").exists():
                    break
            except (OSError, ValueError):
                pass
            await asyncio.sleep(1)
        else:
            raise RuntimeError("原厂文件整理尚未完成，可在列表重新检查")
        result = await asyncio.to_thread(inspect_episode, folder)
        self.frames = result.get("input_frames", self.frames)
        self.meta["validation"] = result
        if self.dropped:
            result["warnings"].append("Quest 输入未写入帧数：" + str(self.dropped))
        await self.dlb.finalize_offline(self.uid)
        self.meta["native_finalized"] = True
        self.phase = "saved_with_warnings" if result["warnings"] or self.error else "saved"
        await self._persist()
        self.state_path.unlink(missing_ok=True)

    async def detach(self, owner):
        if owner == self.owner:
            self.pause_input(owner, "session_closed")
            self.owner = None
            self.y_down = False

    async def recover(self):
        if not self.state_path.exists():
            return
        self.phase = "processing"
        try:
            previous = json.loads(self.state_path.read_text(encoding="utf-8"))
            self.uid = previous["uid"]
            folder = episode_path(self.root, self.uid)
            self.meta = json.loads((folder / "quest/episode.json").read_text(encoding="utf-8"))
            self.started_ns = self.meta["started_ns"]
            self.ended_ns = self.meta.get("ended_ns")
            self.frames = self.meta.get("frames", 0)
            self.dropped = self.meta.get("dropped", 0)
            if self.meta.get("state") not in ("processing", "saved", "saved_with_warnings"):
                try:
                    status = await self.dlb.query(self.uid)
                    if status.get("status") != "STOPPED":
                        await self.dlb.stop(self.uid)
                except RuntimeError as e:
                    if "not recording" not in str(e):
                        raise
                self.error = "服务重启，输入可能不完整"
                self.meta["stop_reason"] = "service_restart"
            self.phase = "processing"
            self.ended_ns = self.ended_ns or time.time_ns()
            await self._persist()
            await self._finish()
        except Exception as e:
            self.phase = "error"
            self.error = str(e)

    async def close(self):
        self.request_stop("service_shutdown")
        if self.job and not self.job.done():
            try:
                await asyncio.wait_for(asyncio.shield(self.job), 8)
            except asyncio.TimeoutError:
                self.job.cancel()
                try:
                    await self.job
                except asyncio.CancelledError:
                    pass

    def list_episodes(self):
        rows = []
        if not self.root.exists():
            return rows
        for p in self.root.glob("*/quest/episode.json"):
            try:
                row = json.loads(p.read_text(encoding="utf-8"))
                episode_path(self.root, row["uid"])
                rows.append(row)
            except (OSError, ValueError, KeyError):
                continue
        return sorted(rows, key=lambda r: r.get("started_ns", 0), reverse=True)

    async def annotate(self, uid, label, description):
        if label not in ("unmarked", "success", "failed"):
            raise ValueError("标注无效")
        p = episode_path(self.root, uid) / "quest/episode.json"
        row = json.loads(await asyncio.to_thread(p.read_text, encoding="utf-8"))
        if row["state"] in ("starting", "recording", "stopping", "processing"):
            raise ValueError("请等待样本保存完成")
        row.update(label=label, description=str(description)[:1000])
        await asyncio.to_thread(write_json, p, row)
        return row
