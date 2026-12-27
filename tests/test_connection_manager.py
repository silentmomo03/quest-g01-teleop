import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from deploy.connection_manager_setup import recovery_inhibit
from quest_connection_manager import Manager, create_app
from ui_status import FEEDBACK_TYPES, readiness


def healthy():
    return dict(
        authenticated=True,
        scene="copilot",
        controller="running",
        teleop_available=True,
        bridge={"state": "connected"},
        session_active=False,
        checked_ms_ago=0,
        feedback={t: {"state": "received", "age_ms": 10} for t in FEEDBACK_TYPES},
    )


class FakeBackend:
    def __init__(self):
        self.unit = {"ActiveState": "inactive", "SubState": "dead", "UnitFileState": "enabled"}
        self.blocked = False
        self.missing = None
        self.busy = None
        self.starts = 0
        self.data = None
        self.start_ok = True

    def maintenance(self):
        return self.blocked

    async def state(self):
        return self.unit.copy()

    async def prerequisites(self):
        return self.missing

    def occupied(self):
        return self.busy

    async def health(self):
        return self.data

    async def start(self):
        self.starts += 1
        await asyncio.sleep(0)
        if self.start_ok:
            self.unit["ActiveState"] = "activating"
        return self.start_ok

    async def close(self):
        pass


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_stopped_service_starts_once_then_requires_business_readiness(self):
        b = FakeBackend()
        m = Manager(b)
        self.assertEqual((await m.status())["state"], "stopped")
        self.assertEqual(b.starts, 0)
        responses = await asyncio.gather(*(m.ensure() for _ in range(12)))
        self.assertEqual(b.starts, 1)
        self.assertTrue(all(not r["ready"] for r in responses))
        b.unit["ActiveState"] = "active"
        b.data = healthy()
        self.assertTrue((await m.ensure())["ready"])
        self.assertEqual(b.starts, 1)
        b.data["feedback"]["/hal/right_arm_data"]["age_ms"] = 1500
        self.assertEqual((await m.ensure())["state"], "waiting_feedback")
        self.assertEqual(b.starts, 1)

    async def test_active_busy_service_is_never_restarted(self):
        b = FakeBackend()
        b.unit["ActiveState"] = "active"
        b.data = healthy()
        b.data["session_active"] = True
        r = await Manager(b).ensure()
        self.assertTrue(r["ready"])
        self.assertTrue(r["session_active"])
        self.assertEqual(b.starts, 0)

    async def test_maintenance_disabled_masked_prerequisites_and_occupancy(self):
        cases = [
            ("maintenance", "maintenance"),
            ("disabled", "disabled"),
            ("masked", "disabled"),
            ("scene", "waiting_scene"),
            ("robot", "waiting_robot"),
            ("bridge", "waiting_bridge"),
            ("busy", "busy"),
        ]
        for case, expected in cases:
            b = FakeBackend()
            if case == "maintenance":
                b.blocked = True
            elif case in ("disabled", "masked"):
                b.unit["UnitFileState"] = case
            elif case == "busy":
                b.busy = "active recording"
            else:
                b.missing = ("waiting_" + case, "waiting")
            self.assertEqual((await Manager(b).ensure())["state"], expected)
            self.assertEqual(b.starts, 0)

    async def test_start_failure_is_rate_limited_and_can_retry(self):
        now = [0.0]
        b = FakeBackend()
        b.start_ok = False
        m = Manager(b, lambda: now[0])
        self.assertEqual((await m.ensure())["state"], "start_failed")
        for _ in range(5):
            await m.ensure()
        self.assertEqual(b.starts, 1)
        now[0] = 11
        b.start_ok = True
        self.assertEqual((await m.ensure())["state"], "starting")
        self.assertEqual(b.starts, 2)

    async def test_http_authentication_and_read_only_status(self):
        b = FakeBackend()
        key = "fixture-key-12345678901234567890"
        async with TestClient(TestServer(create_app(key, b))) as c:
            self.assertEqual((await c.post("/v1/ensure-running")).status, 403)
            self.assertEqual(
                (
                    await c.post("/v1/ensure-running", headers={"Authorization": "Bearer wrong"})
                ).status,
                403,
            )
            self.assertEqual(b.starts, 0)
            headers = {"Authorization": "Bearer " + key}
            self.assertEqual(
                (
                    await c.post(
                        "/v1/ensure-running",
                        headers=headers,
                        json={"unit": "other.service", "action": "stop"},
                    )
                ).status,
                400,
            )
            self.assertEqual(b.starts, 0)
            r = await c.get("/v1/status", headers=headers)
            self.assertEqual((await r.json())["state"], "stopped")
            self.assertEqual(b.starts, 0)
            self.assertEqual((await c.post("/v1/stop", headers=headers)).status, 404)
            r = await c.post("/v1/ensure-running", headers=headers)
            self.assertEqual(r.status, 200)
            self.assertEqual(b.starts, 1)


class ReadinessTests(unittest.TestCase):
    def test_full_readiness_not_just_open_port(self):
        self.assertEqual(readiness(healthy())[0], "ready")
        for field, value in [
            ("authenticated", False),
            ("controller", "exited"),
            ("scene", "vr"),
            ("teleop_available", False),
        ]:
            data = healthy()
            data[field] = value
            self.assertNotEqual(readiness(data)[0], "ready")
        for age in [None, -1, float("nan"), 2000]:
            data = healthy()
            data["feedback"]["/hal/left_arm_data"]["age_ms"] = age
            self.assertEqual(readiness(data)[0], "waiting_feedback")

    def test_publication_inhibit_is_exclusive_and_removed_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "inhibit"
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                with recovery_inhibit(p):
                    self.assertTrue(p.exists())
                    with self.assertRaises(FileExistsError):
                        with recovery_inhibit(p):
                            pass
                    raise RuntimeError("fixture")
            self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main()
