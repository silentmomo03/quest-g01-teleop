import asyncio
import json
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from quest_native_input import NativeVRInput
from quest_server import create_app
from recording import DLB, RecordingManager
from recording_data import episode_path, inspect_episode


class RecordingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.uid = str(uuid.uuid4())
        self.stops = []
        self.starts = 0
        self.gate = asyncio.Event()
        parent = self

        class Factory:
            async def start(self, description):
                parent.starts += 1
                await parent.gate.wait()
                p = parent.root / parent.uid
                (p / "record").mkdir(parents=True)
                (p / "record/raw_joints.h5").touch()
                (p / "meta_info.json").write_text(
                    json.dumps(dict(data_validate={"validate": True}))
                )
                return {"record_uid": parent.uid, "status": 0}

            async def query(self, uid):
                return {"status": "RECORDING"}

            async def stop(self, uid):
                parent.stops.append(uid)
                return {"status": 0}

            async def finalize_offline(self, uid):
                return {"status": 0}

        self.manager = RecordingManager(self.root, self.root / "active.json", Factory())

    async def asyncTearDown(self):
        await self.manager.close()
        self.tmp.cleanup()

    def packet(self, y):
        return {"message": {"vr_controller_states": [{"key_two": y}, {}, {}]}, "reason": None}

    async def test_y_edge_async_start_input_and_stop(self):
        m = self.manager
        m.attach("session")
        m.observe("session", {"seq": 1, "ticket": "must-not-export"}, self.packet(True), 10**18)
        await asyncio.sleep(0)
        self.assertEqual(m.phase, "starting")
        for i in range(2, 20):
            m.observe("session", {"seq": i}, self.packet(True), 10**18 + i)
        self.assertEqual(self.starts, 1)
        self.gate.set()
        await m.job
        self.assertEqual(m.phase, "recording")
        m.observe("session", {"seq": 20}, self.packet(False), 10**18 + 20)
        with patch("recording.inspect_episode", return_value={"warnings": [], "camera_count": 7}):
            m.observe("session", {"seq": 21}, self.packet(True), 10**18 + 21)
            await m.job
        self.assertEqual(m.phase, "saved")
        self.assertEqual(self.stops, [self.uid])
        records = [
            json.loads(line)
            for line in (self.root / self.uid / "quest/input.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual(len(records), 20)
        self.assertNotIn("ticket", records[0]["input"])
        self.assertFalse(m.state_path.exists())

    async def test_disconnect_during_start_keeps_created_task(self):
        m = self.manager
        m.attach("session")
        m.toggle()
        await m.detach("session")
        self.gate.set()
        await m.job
        self.assertEqual(self.stops, [])
        self.assertEqual(m.phase, "recording")
        self.assertTrue(m.snapshot()["input_paused"])
        with patch("recording.inspect_episode", return_value={"warnings": ["没有输入"]}):
            m.request_stop()
            await m.job

    async def test_pause_reconnect_same_episode_and_held_y_does_not_stop(self):
        m = self.manager
        m.attach("first")
        self.gate.set()
        m.observe("first", {"seq": 1}, self.packet(True), 10**18)
        await m.job
        m.observe("first", {"seq": 2}, self.packet(False), 10**18 + 20)
        m.pause_input("first", "visibility", 10**18 + 30)
        m.pause_input("first", "visibility", 10**18 + 31)
        await m.detach("first")
        self.assertEqual(self.stops, [])
        self.assertEqual(m.uid, self.uid)
        m.attach("second")
        m.observe("second", {"seq": 1}, self.packet(True), 10**18 + 100)
        self.assertEqual(m.phase, "recording")
        self.assertEqual(self.starts, 1)
        self.assertFalse(m.snapshot()["input_paused"])
        m.observe("second", {"seq": 2}, self.packet(False), 10**18 + 110)
        with patch("recording.inspect_episode", return_value={"warnings": []}):
            m.observe("second", {"seq": 3}, self.packet(True), 10**18 + 120)
            await m.job
        self.assertEqual(self.stops, [self.uid])
        events = [
            json.loads(line)
            for line in (self.root / self.uid / "quest/input_events.jsonl").read_text().splitlines()
        ]
        self.assertEqual([e["event"] for e in events], ["resume", "pause", "resume"])
        self.assertEqual(events[1]["last_input_ns"], 10**18 + 20)
        records = [
            json.loads(line)
            for line in (self.root / self.uid / "quest/input.jsonl").read_text().splitlines()
        ]
        self.assertEqual(len(records), 4)

    async def test_invalid_input_does_not_resume_or_toggle_recording(self):
        m = self.manager
        self.gate.set()
        m.attach("session")
        m.observe("session", {"seq": 1}, self.packet(True), 10**18)
        await m.job
        bad = self.packet(False)
        bad["reason"] = "head_tracking_lost"
        m.observe("session", {"seq": 2}, bad, 10**18 + 10)
        self.assertTrue(m.input_paused)
        self.assertEqual(self.stops, [])
        bad = self.packet(True)
        bad["reason"] = "head_tracking_lost"
        m.observe("session", {"seq": 3}, bad, 10**18 + 20)
        self.assertTrue(m.input_paused)
        self.assertEqual(self.stops, [])
        with patch("recording.inspect_episode", return_value={"warnings": []}):
            m.request_stop("operator_page")
            await m.job

    async def test_failed_start_never_claims_recording(self):
        async def fail(_):
            raise RuntimeError("factory unavailable")

        self.manager.dlb.start = fail
        self.manager.toggle()
        await self.manager.job
        self.assertEqual(self.manager.phase, "error")
        self.assertIsNone(self.manager.uid)

    async def test_real_websocket_idle_and_reconnect_keep_recording(self):
        m = self.manager
        self.gate.set()
        closed = []

        class Native:
            def __init__(self, *args, **kwargs):
                self.relay = SimpleNamespace(adapter=NativeVRInput())

            async def start(self):
                pass

            async def close(self):
                closed.append(self.relay.adapter.stop())

            async def sample(self, sample):
                return self.relay.adapter.update(sample, sample["seq"])

            def snapshot(self):
                return dict(commands={}, actual={}, errors=[], timing={}, controls={})

        app = create_app("fixture", "unused", live=True)
        app["recorder"] = m
        app["state"].update(recorder=m, log_dir=str(self.root / "sessions"))
        with (
            patch("copilot_teleop.CopilotTeleop", Native),
            patch("recording.inspect_episode", return_value={"warnings": []}),
        ):
            async with TestClient(TestServer(app)) as client:

                async def connect():
                    ws = await client.ws_connect(
                        "/xr-factory-vr?mode=factory-vr&key=fixture",
                        headers={"Origin": str(client.make_url("")).rstrip("/")},
                    )
                    return ws, await ws.receive_json()

                async def send(ws, reply, seq, y=False):
                    h = dict(
                        p=[0.0, 1.0, -0.3],
                        q=[0.0, 0.0, 0.0, 1.0],
                        tracked=True,
                        squeeze=0.0,
                        trigger=0.0,
                        buttons=[0.0] * 6,
                        axes=[0.0] * 4,
                    )
                    await ws.send_json(
                        dict(
                            op="sample",
                            ticket=reply["ticket"],
                            seq=seq,
                            pTracked=True,
                            tracked=True,
                            head=dict(p=[0.0, 1.6, 0.0], q=[0.0, 0.0, 0.0, 1.0]),
                            left=dict(h, buttons=[0.0, 0.0, 0.0, 0.0, 0.0, float(y)]),
                            hand=h,
                        )
                    )
                    r = await ws.receive_json()
                    if r["state"] == "正在恢复遥操输入，请保持松握":
                        r = await ws.receive_json()
                    return r

                ws, r = await connect()
                r = await send(ws, r, 1)
                r = await send(ws, r, 2, True)
                await m.job
                r = await send(ws, r, 3)
                self.assertEqual(r["recording"]["uid"], self.uid)
                await ws.send_json(dict(op="idle", ticket=r["ticket"], reason="visibility"))
                r = await ws.receive_json()
                self.assertTrue(r["recording"]["input_paused"])
                self.assertEqual(r["recording"]["state"], "recording")
                self.assertFalse(self.stops)
                self.assertTrue(closed)
                self.assertFalse(
                    any(
                        h["axis_click"] or h["axis_x"] or h["axis_y"]
                        for h in closed[-1]["message"]["vr_controller_states"]
                    )
                )
                await ws.close()
                for _ in range(50):
                    if m.owner is None:
                        break
                    await asyncio.sleep(0.01)
                ws, r = await connect()
                self.assertEqual(r["recording"]["uid"], self.uid)
                r = await send(ws, r, 1)
                r = await send(ws, r, 2, True)
                self.assertEqual(r["recording"]["state"], "recording")
                self.assertEqual(self.starts, 1)
                r = await send(ws, r, 3)
                r = await send(ws, r, 4, True)
                await m.job
                self.assertEqual(self.stops, [self.uid])
                await ws.close()
        logs = list((self.root / "sessions").glob("*/session.jsonl"))
        self.assertEqual(len(logs), 2)
        for path in logs:
            entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(entries)
            for row in entries:
                self.assertNotIn("ticket", row["input"])
                self.assertNotIn("ticket", row["result"])
                self.assertIn("vr_data", row["result"])

    async def test_recovery_closes_owned_native_episode(self):
        m = self.manager
        self.gate.set()
        m.toggle()
        await m.job
        await m.queue.put(None)
        await m.writer
        recovered = RecordingManager(self.root, self.root / "active.json", m.dlb)
        with patch("recording.inspect_episode", return_value={"warnings": [], "input_frames": 12}):
            await recovered.recover()
        self.assertEqual(self.stops, [self.uid])
        self.assertEqual(recovered.phase, "saved_with_warnings")
        self.assertEqual(recovered.frames, 12)
        self.assertEqual(recovered.meta["stop_reason"], "service_restart")
        m.phase = "saved"
        m.uid = None

    async def test_stop_failure_retains_uid_for_retry(self):
        m = self.manager
        self.gate.set()
        m.toggle()
        await m.job
        original = m.dlb.stop

        async def fail(uid):
            raise RuntimeError("stop unavailable")

        m.dlb.stop = fail
        m.request_stop()
        await m.job
        self.assertEqual(m.phase, "error")
        self.assertTrue(m.state_path.exists())
        self.assertEqual(m.uid, self.uid)
        m.dlb.stop = original
        with patch("recording.inspect_episode", return_value={"warnings": []}):
            m.request_stop()
            await m.job
        self.assertEqual(self.stops, [self.uid])
        self.assertFalse(m.state_path.exists())

    async def test_dlb_offline_and_no_upload_request(self):
        requests = []

        async def handle(request):
            requests.append((request.method, await request.json()))
            return web.json_response(dict(record_uid=self.uid, status=0))

        app = web.Application()
        app.router.add_route("*", "/record_task", handle)
        async with TestServer(app) as server:
            dlb = DLB(str(server.make_url("")).rstrip("/"))
            await dlb.start("pick")
            await dlb.stop(self.uid)
        self.assertEqual(requests[0][1]["task_info"]["task_mode"], "ODC")
        self.assertEqual(requests[0][1]["task_info"]["episode_token"], "")
        self.assertFalse(requests[1][1]["auto_upload"])

    async def test_finalize_rejects_non_offline_tasks(self):
        calls = []
        dlb = DLB()

        async def request(method, path, body=None):
            calls.append((method, body))
            return dict(status="STOPPED", meta_info={"task_mode": "TDC"})

        dlb.request = request
        with self.assertRaises(RuntimeError):
            await dlb.finalize_offline(self.uid)
        self.assertEqual(calls, [("GET", None)])

    async def test_finalize_retry_never_touches_another_task(self):
        calls = []
        dlb = DLB()

        async def request(method, path, body=None):
            calls.append(method)
            raise RuntimeError("task not recording: recording_uuid=another, req_uuid=" + self.uid)

        dlb.request = request
        self.assertEqual(await dlb.finalize_offline(self.uid), {"already_released": True})
        self.assertEqual(calls, ["GET"])

    async def test_api_auth_annotation_export_and_paths(self):
        p = self.root / self.uid / "quest"
        p.mkdir(parents=True)
        (p / "episode.json").write_text(
            json.dumps(dict(uid=self.uid, state="saved", started_ns=10**18, label="unmarked"))
        )
        (p / "input.jsonl").write_text('{"received_ns":1000000000000000000}\n')
        (p / "alignment.json").write_text("{}")
        app = create_app("test-secret", "unused", live=True)
        app["recorder"] = self.manager
        app["state"]["recorder"] = self.manager
        headers = {"Authorization": "Bearer test-secret"}
        async with TestClient(TestServer(app)) as client:
            self.assertEqual((await client.get("/api/recordings")).status, 403)
            self.assertEqual(
                len(
                    (await (await client.get("/api/recordings", headers=headers)).json())[
                        "episodes"
                    ]
                ),
                1,
            )
            self.assertEqual(
                (
                    await client.put(
                        "/api/recordings/" + self.uid + "/annotation",
                        json={"label": "success", "description": "取放"},
                        headers=headers,
                    )
                ).status,
                200,
            )
            self.assertEqual(
                (await client.post("/api/recordings/bad/export", headers=headers)).status, 404
            )
            self.assertEqual((await client.get("/api/recordings/download?token=bad")).status, 403)
            response = await client.post("/api/recordings/" + self.uid + "/export", headers=headers)
            self.assertEqual(response.status, 200)
            export = await response.json()
            download = await client.get(export["url"])
            self.assertEqual(download.status, 200)
            archive = self.root / "result.zip"
            archive.write_bytes(await download.read())
            with zipfile.ZipFile(archive) as z:
                meta = json.loads(z.read(self.uid + "/quest/episode.json"))
                self.assertEqual(meta["label"], "success")
                self.assertEqual(meta["description"], "取放")
        with self.assertRaises(ValueError):
            episode_path(self.root, "../../etc")

    async def test_time_index_is_causal_and_missing_is_explicit(self):
        p = self.root / self.uid
        q = p / "quest"
        q.mkdir(parents=True)
        (q / "input.jsonl").write_text(
            "".join(json.dumps({"received_ns": t}) + "\n" for t in [10**18 + 20, 10**18 + 40])
        )
        c = p / "camera/head_color"
        c.mkdir(parents=True)
        (c / "head_color.txt").write_text("".join(str(10**18 + t) + " I\n" for t in [10, 30, 50]))
        (p / "meta_info.json").write_text("{}")
        result = inspect_episode(p)
        index = json.loads((q / "alignment.json").read_text(encoding="utf-8"))
        self.assertEqual(index["indices"]["quest/received_ns"], [-1, 0, 1])
        self.assertFalse(index["resampled"])
        self.assertTrue(result["warnings"])

    async def test_time_index_does_not_extend_old_input_across_pause(self):
        p = self.root / self.uid
        q = p / "quest"
        q.mkdir(parents=True)
        base = 10**18
        (q / "input.jsonl").write_text(
            "".join(
                json.dumps({"received_ns": base + t, "input_error": error}) + "\n"
                for t, error in [(10, None), (40, "head_tracking_lost"), (80, None)]
            )
        )
        (q / "input_events.jsonl").write_text(
            "".join(
                json.dumps(e) + "\n"
                for e in [
                    dict(
                        event="pause",
                        time_ns=base + 30,
                        last_input_ns=base + 10,
                        reason="visibility",
                    ),
                    dict(event="resume", time_ns=base + 80, last_input_ns=base + 10),
                ]
            )
        )
        c = p / "camera/head_color"
        c.mkdir(parents=True)
        (c / "head_color.txt").write_text(
            "".join(str(base + t) + " I\n" for t in [10, 20, 50, 80, 90])
        )
        (p / "meta_info.json").write_text("{}")
        inspect_episode(p)
        index = json.loads((q / "alignment.json").read_text(encoding="utf-8"))
        self.assertEqual(index["indices"]["quest/received_ns"], [0, -1, -1, 2, 2])
        self.assertEqual(index["input_pauses"][0]["end_ns"], base + 80)


if __name__ == "__main__":
    unittest.main()
