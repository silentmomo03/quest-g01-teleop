import unittest
from unittest.mock import patch

from aiohttp import WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

from quest_server import create_app


class PairedRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_authentication_and_explicit_live_entry(self):
        called = []

        def handler(name):
            async def run(request, state):
                called.append(name)
                ws = web.WebSocketResponse()
                await ws.prepare(request)
                await ws.send_json({"handler": name})
                await ws.close()
                return ws

            return run

        with (
            patch("copilot_teleop.session", handler("live")),
            patch("copilot_vr_input.check_session", handler("check")),
        ):
            async with TestClient(
                TestServer(create_app("test-key", "unused", live=True))
            ) as client:
                origin = str(client.make_url("/")).rstrip("/")
                for path in (
                    "/xr?key=bad",
                    "/xr?key=test-key&mode=factory-vr",
                    "/xr-factory-vr?key=test-key",
                    "/xr-factory-vr?key=test-key&mode=factory-vr&probe=1",
                ):
                    with self.assertRaises(WSServerHandshakeError):
                        await client.ws_connect(path, origin=origin)
                for path, label in (
                    ("/xr?key=test-key", "check"),
                    ("/xr-factory-vr?key=test-key&mode=factory-vr", "live"),
                ):
                    async with client.ws_connect(path, origin=origin) as ws:
                        self.assertEqual((await ws.receive_json())["handler"], label)
                self.assertEqual(called, ["check", "live"])
                r = await client.get("/g1-input?observe=1", allow_redirects=False)
                self.assertEqual(r.headers["Location"], "/vrdata-check")
