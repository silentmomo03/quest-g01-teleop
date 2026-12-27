import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from lerobot_alignment import FPS, Series, timeline, vector_at
from quest_server import create_app
from recording_data import write_json

T = 1_800_000_000_000_000_000


class AlignmentTests(unittest.TestCase):
    def test_no_future_action_and_measured_interpolation(self):
        s = Series("joint", [T, T + 10], [[0.0], [10.0]], 1)
        self.assertEqual(s.held(T + 9), [0.0])
        self.assertEqual(s.interpolated(T + 5), [5.0])
        self.assertEqual(s.held(T + 100), [10.0])
        with self.assertRaises(ValueError):
            s.held(T - 1)
        with self.assertRaises(ValueError):
            s.interpolated(T + 11)

    def test_common_start_trims_until_first_command(self):
        state = Series("state", [T, T + 2_000_000_000], [[0.0], [1.0]], 1)
        action = Series("action", [T + 1_000_000_000], [[0.4]], 1)
        ts = timeline([state], [action], [[T + 600_000_000, T + 1_900_000_000]])
        self.assertEqual(ts[0], T + 1_000_000_000)
        self.assertEqual(ts[3] - ts[0], 100_000_000)
        self.assertEqual(len(ts), 28)
        self.assertEqual(FPS, 30)

    def test_units_and_order_are_explicit(self):
        streams = {}
        for kind in ("state", "action"):
            streams[kind + "/joint"] = Series("j", [T, T + 100], [list(range(14))] * 2, 14)
            for side, v in [("left", 120.0), ("right", 60.0)]:
                if kind == "action":
                    v = 0.25 if side == "left" else 0.75
                streams[kind + "/" + side + "_effector"] = Series(side, [T, T + 100], [[v], [v]], 1)
        state, action = vector_at(streams, T + 50)
        self.assertEqual(state, list(range(14)) + [0.12, 0.06])
        self.assertEqual(action, list(range(14)) + [0.25, 0.75])

    def test_invalid_data_is_not_silently_filled(self):
        for times, values in [
            ([], []),
            ([T + 1, T], [[0.0], [1.0]]),
            ([T], [[float("nan")]]),
            ([T], [[1.0, 2.0]]),
        ]:
            with self.assertRaises(ValueError):
                Series("bad", times, values, 1)


class ExportApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_selection_job_and_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app("export-test", "unused", live=True)
            app["recorder"].root = root / "samples"
            app["recorder"].export_root = root / "exports"
            app["recorder"].state_path = root / "active.json"
            uid = str(uuid.uuid4())
            p = app["recorder"].root / uid
            (p / "quest").mkdir(parents=True)
            (p / "record").mkdir()
            write_json(
                p / "quest/episode.json",
                dict(
                    uid=uid,
                    source="quest",
                    version="quest-recording-1",
                    task_mode="ODC",
                    state="saved",
                    description="test",
                ),
            )
            (p / "record/raw_joints.h5").touch()
            (p / "quest/input.jsonl").write_text("{}\n")
            fake_python = root / "python"
            fake_python.touch()

            async def run(job):
                Path(job["archive"]).write_bytes(b"test zip")
                s = Path(job["archive"]).stat()
                write_json(
                    app["lerobot_jobs"].job_folder(job["id"]) / "progress.json",
                    dict(
                        state="complete",
                        frames=3,
                        episodes=1,
                        cache_verified=True,
                        bytes=s.st_size,
                        archive_mtime_ns=s.st_mtime_ns,
                    ),
                )

            headers = {"Authorization": "Bearer export-test"}
            with (
                patch("lerobot_jobs.PYTHON", fake_python),
                patch.object(app["lerobot_jobs"], "run", run),
            ):
                async with TestClient(TestServer(app)) as client:
                    self.assertEqual(
                        (await client.post("/api/recordings/lerobot", json={})).status, 403
                    )
                    for name, uids in [
                        ("../bad", [uid]),
                        ("valid", [uid, uid]),
                        ("valid", ["bad"]),
                        ("valid", []),
                    ]:
                        self.assertEqual(
                            (
                                await client.post(
                                    "/api/recordings/lerobot",
                                    json=dict(name=name, uids=uids),
                                    headers=headers,
                                )
                            ).status,
                            400,
                        )
                    r = await client.post(
                        "/api/recordings/lerobot", json=dict(name="qu", uids=[uid]), headers=headers
                    )
                    self.assertEqual(r.status, 202)
                    job_id = (await r.json())["id"]
                    await asyncio.sleep(0.02)
                    rows = await (
                        await client.get("/api/recordings/lerobot", headers=headers)
                    ).json()
                    self.assertEqual(rows["jobs"][0]["state"], "complete")
                    reused = await client.post(
                        "/api/recordings/lerobot", json=dict(name="qu", uids=[uid]), headers=headers
                    )
                    self.assertEqual(reused.status, 200)
                    self.assertEqual((await reused.json())["id"], job_id)
                    meta = json.loads((p / "quest/episode.json").read_text())
                    meta["description"] = "changed task"
                    write_json(p / "quest/episode.json", meta)
                    changed = await client.post(
                        "/api/recordings/lerobot", json=dict(name="qu", uids=[uid]), headers=headers
                    )
                    self.assertEqual(changed.status, 202)
                    self.assertNotEqual((await changed.json())["id"], job_id)
                    link = await (
                        await client.post(
                            "/api/recordings/lerobot/" + job_id + "/download", headers=headers
                        )
                    ).json()
                    self.assertEqual((await client.get(link["url"])).status, 200)
                    self.assertEqual(
                        (
                            await client.post(
                                "/api/recordings/lerobot/bad/download", headers=headers
                            )
                        ).status,
                        404,
                    )


if __name__ == "__main__":
    unittest.main()
