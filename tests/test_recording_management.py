import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from lerobot_episode_cache import EpisodeCache
from quest_server import create_app
from recording_data import export_episode, write_json


def sample(root, owned=True):
    uid = str(uuid.uuid4())
    p = root / uid
    (p / "quest").mkdir(parents=True)
    meta = dict(
        uid=uid,
        source="quest" if owned else "pico",
        version="quest-recording-1",
        task_mode="ODC",
        state="saved",
        description="test",
    )
    write_json(p / "quest/episode.json", meta)
    (p / "quest/input.jsonl").write_text("{}\n")
    (p / "record").mkdir()
    (p / "record/raw_joints.h5").write_bytes(b"untouched")
    return uid, p


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = create_app("test", "unused", live=True)
        m = self.app["recorder"]
        m.root = self.root / "samples"
        m.root.mkdir()
        m.export_root = self.root / "exports"
        m.export_root.mkdir()
        m.state_path = self.root / "active.json"
        self.uid, self.folder = sample(m.root)
        self.other, self.foreign = sample(m.root, False)
        self.native_calls = []
        parent = self

        class Native:
            async def delete(self, uid):
                parent.native_calls.append(uid)
                with closing(sqlite3.connect(m.root / "dlb.db")) as c, c:
                    c.execute("delete from tasks where uuid=?", (uid,))
                return {"status": 0}

        m.dlb = Native()
        with closing(sqlite3.connect(m.root / "dlb.db")) as c, c:
            c.execute(
                "create table tasks(uuid text,record_path text,task_mode integer,status integer default 3)"
            )
            for uid, p in [(self.uid, self.folder), (self.other, self.foreign)]:
                c.execute(
                    "insert into tasks(uuid,record_path,task_mode) values(?,?,3)", (uid, str(p))
                )
        self.headers = {"Authorization": "Bearer test"}
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def post(self, path, ids):
        return await self.client.post(
            "/api/recordings" + path, json={"ids": ids}, headers=self.headers
        )

    async def test_maintenance_blocks_new_writes_and_reports_running_archive(self):
        with patch("recording_management.receiver_inhibited", return_value=True):
            self.assertEqual((await self.post("/delete", [self.uid])).status, 503)
            self.assertFalse(self.native_calls)
            self.assertTrue(self.folder.exists())
        archive = asyncio.get_running_loop().create_future()
        self.app["record_exports"][self.uid] = archive
        try:
            request = await self.client.get("/api/recordings", headers=self.headers)
            self.assertTrue((await request.json())["native_export_active"])
        finally:
            archive.cancel()
        request = await self.client.get("/api/recordings", headers=self.headers)
        self.assertFalse((await request.json())["native_export_active"])

    async def test_auth_batch_partial_and_foreign_unchanged(self):
        self.assertEqual(
            (await self.client.post("/api/recordings/delete", json={"ids": [self.uid]})).status, 403
        )
        before = {str(p): p.read_bytes() for p in self.foreign.rglob("*") if p.is_file()}
        result = await (await self.post("/delete", [self.uid, self.other, "../../etc"])).json()
        self.assertEqual([r["deleted"] for r in result["results"]], [True, False, False])
        self.assertEqual(self.native_calls, [self.uid])
        self.assertFalse(self.folder.exists())
        self.assertEqual(
            before, {str(p): p.read_bytes() for p in self.foreign.rglob("*") if p.is_file()}
        )
        with closing(sqlite3.connect(self.app["recorder"].root / "dlb.db")) as c, c:
            self.assertEqual(c.execute("select uuid from tasks").fetchall(), [(self.other,)])

    async def test_busy_and_factory_path_mismatch_rejected(self):
        m = self.app["recorder"]
        m.uid = self.uid
        m.phase = "recording"
        r = await (await self.post("/delete", [self.uid])).json()
        self.assertFalse(r["results"][0]["deleted"])
        m.phase = "saved"
        with closing(sqlite3.connect(m.root / "dlb.db")) as c, c:
            c.execute("update tasks set record_path=? where uuid=?", (str(self.foreign), self.uid))
        r = await (await self.post("/delete", [self.uid])).json()
        self.assertFalse(r["results"][0]["deleted"])
        self.assertFalse(self.native_calls)
        self.assertTrue(self.folder.exists())

    async def test_native_export_deletion_is_independent(self):
        archive = self.app["recorder"].export_root / (self.uid + ".zip")
        export_episode(self.folder, archive)
        listing = await (
            await self.client.get("/api/recordings/exports", headers=self.headers)
        ).json()
        self.assertEqual(listing["jobs"][0]["delete_id"], "native:" + self.uid)
        result = await (await self.post("/exports/delete", ["native:" + self.uid])).json()
        self.assertTrue(result["results"][0]["deleted"])
        self.assertTrue(self.folder.exists())
        self.assertFalse(archive.exists())

    @unittest.skipIf(os.name == "nt", "Windows symlink creation requires extra privilege")
    async def test_symlink_to_foreign_data_is_rejected(self):
        (self.folder / "foreign-link").symlink_to(self.foreign, target_is_directory=True)
        result = await (await self.post("/delete", [self.uid])).json()
        self.assertFalse(result["results"][0]["deleted"])
        self.assertFalse(self.native_calls)
        self.assertEqual((self.foreign / "record/raw_joints.h5").read_bytes(), b"untouched")

    async def test_lerobot_export_paths_and_running_task(self):
        jobs = self.app["lerobot_jobs"]
        uid = str(uuid.uuid4())
        folder = jobs.job_folder(uid)
        folder.mkdir(parents=True)
        output = jobs.root / ("demo-" + uid[:8])
        output.mkdir()
        (output / "keep").write_text("data")
        archive = Path(str(output) + ".zip")
        archive.write_bytes(b"zip")
        request = dict(
            id=uid,
            name="demo",
            source="quest",
            uids=[self.uid],
            source_root=str(self.app["recorder"].root),
            output=str(output),
            archive=str(archive),
            created_ns=1,
        )
        write_json(folder / "request.json", request)
        write_json(folder / "progress.json", {"state": "complete"})
        request["output"] = str(self.foreign)
        write_json(folder / "request.json", request)
        result = await (await self.post("/exports/delete", ["lerobot:" + uid])).json()
        self.assertFalse(result["results"][0]["deleted"])
        request["output"] = str(output)
        write_json(folder / "request.json", request)
        gate = asyncio.Event()
        task = asyncio.create_task(gate.wait())
        jobs.tasks[uid] = task
        result = await (await self.post("/delete", [self.uid])).json()
        self.assertFalse(result["results"][0]["deleted"])
        result = await (await self.post("/exports/delete", ["lerobot:" + uid])).json()
        self.assertFalse(result["results"][0]["deleted"])
        gate.set()
        await task
        jobs.tasks.pop(uid)
        result = await (await self.post("/exports/delete", ["lerobot:" + uid])).json()
        self.assertTrue(result["results"][0]["deleted"])
        self.assertTrue(self.folder.exists())
        self.assertFalse(output.exists())
        self.assertFalse(archive.exists())
        self.assertFalse(folder.exists())


class EpisodeCacheTests(unittest.TestCase):
    def test_metadata_change_reuses_media_corruption_rebuilds_and_failure_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uid, p = sample(root / "sources")
            cache = EpisodeCache(root / "cache", root / "sources", "cpu")
            calls = []

            def build(work):
                calls.append(1)
                (work / "video.mp4").write_bytes(b"video")
                return {"report": {"frames": 2}}

            folder, entry, hit = cache.build(uid, build)
            self.assertFalse(hit)
            meta = json.loads((p / "quest/episode.json").read_text())
            meta["description"] = "new"
            meta["label"] = "success"
            write_json(p / "quest/episode.json", meta)
            self.assertTrue(cache.build(uid, build)[2])
            self.assertEqual(len(calls), 1)
            (folder / "video.mp4").write_bytes(b"corrupt")
            self.assertFalse(cache.build(uid, build)[2])
            (p / "record/raw_joints.h5").write_bytes(b"new data")

            def fail(work):
                (work / "partial").write_text("partial")
                raise RuntimeError("interrupted")

            with self.assertRaises(RuntimeError):
                cache.build(uid, fail)
            self.assertFalse(list((root / "cache" / uid).glob("building-*")))
            self.assertFalse(cache.build(uid, build)[2])


if __name__ == "__main__":
    unittest.main()
