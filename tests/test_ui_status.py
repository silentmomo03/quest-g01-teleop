import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from quest_server import create_app
from ui_status import FEEDBACK_TYPES, LobbyStatus, read_feedback


class LobbyReadOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_cold_feedback_probe_waits_for_all_channels_and_recomputes_age(self):
        topics = iter(FEEDBACK_TYPES)

        class Socket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def send_json(self, row):
                pass

            async def receive(self):
                await asyncio.sleep(0.2)
                sec, ns = divmod(time.time_ns(), 10**9)
                return SimpleNamespace(
                    type=WSMsgType.TEXT,
                    data=json.dumps(
                        dict(
                            op="publish",
                            topic=next(topics),
                            msg={"header": {"stamp": {"sec": sec, "nanosec": ns}}},
                        )
                    ),
                )

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def ws_connect(self, url):
                return Socket()

        with patch("ui_status.ClientSession", return_value=Client()):
            bridge, feedback = await read_feedback()
        self.assertEqual(bridge["state"], "connected")
        self.assertTrue(all(r["state"] == "received" for r in feedback.values()))
        self.assertGreaterEqual(feedback["/hal/left_arm_data"]["age_ms"], 500)

    async def test_status_requires_pairing_and_does_not_own_control(self):
        app = create_app("fixture-key", "unused", live=True)
        status = AsyncMock(return_value={"authenticated": True, "receiver": "connected"})
        with patch.object(app["lobby_status"], "snapshot", status):
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get("/api/ui/status")).status, 403)
                status.assert_not_awaited()
                response = await client.get(
                    "/api/ui/status", headers={"Authorization": "Bearer fixture-key"}
                )
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertTrue((await response.json())["authenticated"])
                self.assertFalse(app["state"]["owner"])
                for name in ("quest_ui.js", "ui_spatial.js"):
                    self.assertEqual((await client.get("/" + name)).status, 200)
                self.assertEqual((await client.get("/quest_uiXjs")).status, 404)

    async def test_snapshot_distinguishes_running_exited_and_unknown(self):
        with TemporaryDirectory() as folder:
            scene = Path(folder) / "scene"
            scene.write_text("/app/manifest.d/copilot.json")
            status = LobbyStatus(scene)
            read = AsyncMock(return_value=({"state": "connected"}, {}))
            with patch("ui_status.read_feedback", read):
                state = {"live": True, "owner": False}
                running = await status.snapshot(state, SimpleNamespace(poll=lambda: None))
                self.assertEqual(running["scene"], "copilot")
                self.assertEqual(running["controller"], "running")
                state["owner"] = True
                exited = await status.snapshot(state, SimpleNamespace(poll=lambda: 1))
                self.assertEqual(exited["controller"], "exited")
                self.assertTrue(exited["session_active"])
                self.assertEqual((await status.snapshot(state, None))["controller"], "unknown")
                self.assertEqual(read.await_count, 1)

    async def test_feedback_probe_only_subscribes(self):
        sent = []
        topics = iter(FEEDBACK_TYPES)

        class Socket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def send_json(self, row):
                sent.append(row)

            async def receive(self):
                sec, ns = divmod(time.time_ns(), 10**9)
                return SimpleNamespace(
                    type=WSMsgType.TEXT,
                    data=json.dumps(
                        {
                            "op": "publish",
                            "topic": next(topics),
                            "msg": {"header": {"stamp": {"sec": sec, "nanosec": ns}}},
                        }
                    ),
                )

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def ws_connect(self, url):
                return Socket()

        with patch("ui_status.ClientSession", return_value=Client()):
            bridge, feedback = await read_feedback()
        self.assertEqual(bridge["state"], "connected")
        self.assertEqual({row["op"] for row in sent}, {"subscribe"})
        self.assertEqual({row["topic"] for row in sent}, set(FEEDBACK_TYPES))
        self.assertTrue(all(row["state"] == "received" for row in feedback.values()))
