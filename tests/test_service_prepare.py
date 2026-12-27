import hashlib
import json
import signal
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deploy import connection_manager_setup as manager
from deploy import install_service, publish_release
from deploy.build_release import build_release
from deploy.create_pairing import create_pairing, ipv4
from deploy.fix_data_permissions import selected_data
from deploy.install_service import FILES, verified_payloads
from service_prepare import prepare, stop_default_groups


class ReleaseManifestTests(unittest.TestCase):
    def test_clean_checkout_builds_a_repeatable_standalone_release(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "staging"
            digest = build_release(destination)
            self.assertEqual(build_release(Path(folder) / "copy"), digest)
            files = {
                p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()
            }
            self.assertEqual(files, FILES | {"manifest.json"})
            self.assertFalse(
                {"tls.key", "pair.txt", "receiver.crt"} & {Path(name).name for name in files}
            )
            raw, payloads = verified_payloads(destination, digest)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
            self.assertIn("deploy/create_pairing.py", payloads)
            self.assertNotIn(b"\r", payloads["deploy/start-quest.sh"])
            with self.assertRaises(FileExistsError):
                build_release(destination)
            with self.assertRaisesRegex(ValueError, "manifest changed"):
                verified_payloads(destination, "0" * 64)

    def test_only_allowlisted_runtime_files_are_copied(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source"
            build_release(source)
            for name in ("receiver.crt", "tls.key", "pair.txt", "recording.h5", "deploy/local.py"):
                (source / name).write_bytes(b"fixture")
            script = source / "deploy/start-quest.sh"
            script.write_bytes(script.read_bytes().replace(b"\n", b"\r\n"))
            dest = Path(folder) / "output"
            checksum = build_release(dest, source)
            raw, payloads = verified_payloads(dest, checksum)
            self.assertEqual(raw, (source / "manifest.json").read_bytes())
            self.assertNotIn(b"\r", payloads["deploy/start-quest.sh"])
            self.assertFalse((dest / "pair.txt").exists())
            self.assertFalse((dest / "deploy/local.py").exists())

    def test_complete_package_and_tampered_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = {}
            for name in FILES:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                data = b"pass\n" if name.endswith(".py") else b"fixture\n"
                p.write_bytes(data)
                manifest[name] = hashlib.sha256(data).hexdigest()
            raw = (json.dumps(manifest, sort_keys=True) + "\n").encode()
            (root / "manifest.json").write_bytes(raw)
            checksum = hashlib.sha256(raw).hexdigest()
            _, payloads = verified_payloads(root, checksum)
            self.assertEqual(set(payloads), FILES)
            self.assertNotIn("copilot_feedback.py", payloads)
            (root / "arm_smoothing.py").write_text("changed=True\n")
            with self.assertRaisesRegex(ValueError, "file changed"):
                verified_payloads(root, checksum)

    def test_stale_manifest_cannot_restore_removed_module(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = json.dumps(dict.fromkeys(FILES | {"copilot_feedback.py"}, "unused")).encode()
            (root / "manifest.json").write_bytes(raw)
            with self.assertRaisesRegex(ValueError, "unexpected deployment files"):
                verified_payloads(root, hashlib.sha256(raw).hexdigest())


class DeploymentGuardTests(unittest.TestCase):
    def test_permissions_only_consider_selected_completed_quest_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            uid = str(uuid.uuid4())
            metadata = root / uid / "quest/episode.json"
            metadata.parent.mkdir(parents=True)
            meta = dict(
                uid=uid, source="quest", task_mode="ODC", version="quest-recording-1", state="saved"
            )
            metadata.write_text(json.dumps(meta))
            archive = root / (uid + ".zip")
            with zipfile.ZipFile(archive, "w") as z:
                z.write(metadata, uid + "/quest/episode.json")
            self.assertEqual(selected_data(root, root, [uid], False), ([root / uid], []))
            self.assertEqual(selected_data(root, root, [uid, uid], True), ([root / uid], [archive]))
            for change in ({"source": "other"}, {"state": "recording"}):
                metadata.write_text(json.dumps({**meta, **change}))
                with self.assertRaises(ValueError):
                    selected_data(root, root, [uid], False)

    def test_pairing_rejects_invalid_hosts_and_will_not_replace_a_key(self):
        for address in ("", "999.1.1.1", "0.0.0.0", "127.0.0.1", "239.0.0.1", "192.0.2.4\nextra"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                ipv4(address)
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder) / "tls.key"
            key.write_text("fixture")
            with self.assertRaises(FileExistsError):
                create_pairing(Path(folder), "192.0.2.4")
            self.assertEqual(key.read_text(), "fixture")

    def test_receiver_must_be_idle_for_updates_and_maintenance(self):
        def responses():
            return {
                "/api/ui/status": {"session_active": False, "scene": "copilot"},
                "/api/recordings": {"current": {"state": "idle"}},
                "/api/recordings/lerobot": {"jobs": [{"state": "complete"}]},
            }

        self.assertEqual(manager.require_idle(responses().__getitem__)["scene"], "copilot")
        for path, change in (
            ("/api/ui/status", {"session_active": True}),
            ("/api/recordings", {"current": {"state": "processing"}}),
            ("/api/recordings", {"native_export_active": True}),
            ("/api/recordings", {"data_operation_active": True}),
            ("/api/recordings/lerobot", {"jobs": [{"state": "queued"}]}),
        ):
            data = responses()
            data[path].update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                manager.require_idle(data.__getitem__)

    def test_update_does_not_override_maintenance_or_disabled_service(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(manager, "MAINTENANCE", Path(folder) / "maintenance"),
            patch.object(
                publish_release.subprocess, "run", return_value=SimpleNamespace(returncode=1)
            ) as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "disabled"):
                publish_release.require_updatable()
            run.reset_mock()
            manager.MAINTENANCE.touch()
            with self.assertRaisesRegex(RuntimeError, "maintenance"):
                publish_release.require_updatable()
            run.assert_not_called()

    def test_maintenance_refuses_active_session_and_clears_temporary_lock(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(manager, "MAINTENANCE", Path(folder) / "maintenance"),
            patch.object(manager, "INHIBIT", Path(folder) / "inhibit"),
            patch.object(manager.os, "geteuid", return_value=0, create=True),
            patch.object(manager, "receiver_state", return_value="active"),
            patch.object(manager, "settings", return_value={}),
            patch.object(
                manager, "receiver_client", return_value=lambda path: {"session_active": True}
            ),
            patch.object(manager.subprocess, "run") as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "active headset"):
                manager.maintenance("on")
            run.assert_not_called()
            self.assertFalse(manager.INHIBIT.exists())
            self.assertFalse(manager.MAINTENANCE.exists())

    def test_first_install_failure_keeps_the_preexisting_environment_untouched(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(install_service, "ROOT", Path(folder) / "opt"),
            patch.object(manager, "ENVIRONMENT", Path(folder) / "environment"),
            patch.object(install_service, "validate_pairing"),
            patch.object(install_service.subprocess, "run") as run,
        ):
            stage = Path(folder) / "stage"
            checksum = build_release(stage)
            manager.ENVIRONMENT.write_text("previous configuration")
            with self.assertRaisesRegex(RuntimeError, "already installed"):
                install_service.first_install(
                    stage, checksum, "192.0.2.4", Path(folder).resolve() / "pair", "192.0.2.9"
                )
            self.assertEqual(manager.ENVIRONMENT.read_text(), "previous configuration")
            run.assert_not_called()

    def test_first_install_uses_verified_tree_and_rolls_back_failed_startup(self):
        def fake_link(path, target, **kwargs):
            path.write_text(str(target))

        def fake_atomic(path, data, mode):
            self.assertEqual(mode, 0o600)
            path.write_bytes(data)

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(install_service, "ROOT", Path(folder) / "opt"),
            patch.object(install_service, "DATA", Path(folder) / "data"),
            patch.object(manager, "MAINTENANCE", Path(folder) / "maintenance"),
            patch.object(manager, "ENVIRONMENT", Path(folder) / "environment"),
            patch.object(Path, "symlink_to", fake_link),
            patch.object(manager, "atomic", fake_atomic),
            patch.object(install_service, "validate_pairing"),
            patch.object(manager, "configuration", return_value={}),
            patch.object(manager, "snapshot", return_value={}),
            patch.object(manager, "install", side_effect=RuntimeError("fixture")) as install,
            patch.object(manager, "restore") as restore,
            patch.object(install_service.subprocess, "check_output", return_value=b""),
            patch.object(install_service.subprocess, "run") as run,
        ):
            stage = Path(folder) / "stage"
            checksum = build_release(stage)
            pair = Path(folder).resolve() / "pair"
            with self.assertRaisesRegex(RuntimeError, "fixture"):
                install_service.first_install(stage, checksum, "192.0.2.4", pair, "192.0.2.9")
            release, observed_pair = install.call_args.args
            self.assertEqual(observed_pair, pair)
            self.assertEqual(set(verified_payloads(release, checksum)[1]), FILES)
            self.assertFalse((install_service.ROOT / "current").exists())
            self.assertFalse(manager.ENVIRONMENT.exists())
            restore.assert_called_once_with({})
            run.assert_called_with(["systemctl", "disable", "--now", manager.RECEIVER], check=False)

    def test_update_failure_restores_the_link_units_and_previous_service_state(self):
        # Model the release symlink with a regular file so the test also runs on Windows.
        def fake_link(path, target, **kwargs):
            path.write_text(str(target))

        for active, action in ((True, "restart"), (False, "stop")):
            with (
                self.subTest(active=active),
                tempfile.TemporaryDirectory() as folder,
                patch.object(Path, "symlink_to", fake_link),
                patch.object(manager, "install", side_effect=RuntimeError("service setup failed")),
                patch.object(manager, "restore") as restore,
                patch.object(publish_release.subprocess, "run") as run,
            ):
                root = Path(folder)
                current = root / "current"
                current.write_text("before")
                with self.assertRaisesRegex(RuntimeError, "service setup failed"):
                    publish_release.switch_release(
                        current, root / "before", root / "after", {}, None, root / "pair", active
                    )
                self.assertEqual(current.read_text(), str(root / "before"))
                restore.assert_called_once_with({})
                run.assert_called_once_with(["systemctl", action, manager.RECEIVER], check=True)


class StartupTests(unittest.TestCase):
    def test_only_verified_default_ros_group_is_stopped(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for group, args in (
                (100, b"python\0ros2\0launch\0vr_control_py\0arm_body_ee.launch.py\0"),
                (200, b"python\0quest_vr_control.py\0"),
            ):
                (root / str(group)).mkdir()
                (root / str(group) / "cmdline").write_bytes(args)
            with (
                patch("service_prepare.default_controllers", return_value=["101", "102", "201"]),
                patch(
                    "service_prepare.os.getpgid",
                    side_effect=lambda p: 100 if p < 200 else 200,
                    create=True,
                ),
                patch("service_prepare.os.killpg", create=True) as kill,
            ):
                self.assertEqual(stop_default_groups(root), {100})
                kill.assert_called_once_with(100, signal.SIGINT)

    def test_waits_for_scene_and_network_before_handoff(self):
        with (
            patch("service_prepare.copilot", side_effect=[False, True, True, True]),
            patch("service_prepare.address_ready", side_effect=[False, True, True]),
            patch("service_prepare.default_controllers", return_value=[]),
            patch(
                "service_prepare.subprocess.run", return_value=SimpleNamespace(returncode=0)
            ) as command,
        ):
            waits = []
            prepare("robot", wait=waits.append, clock=lambda: 20.0)
        self.assertEqual(waits, [2, 2, 2])
        command.assert_called_once_with(
            ["/home/agi/app/bin/scene_control", "remove", "vr_control"], timeout=35, check=False
        )

    def test_requests_handoff_even_if_default_process_has_not_appeared_yet(self):
        with (
            patch("service_prepare.copilot", return_value=True),
            patch("service_prepare.address_ready", return_value=True),
            patch("service_prepare.default_controllers", return_value=[]),
            patch(
                "service_prepare.subprocess.run", return_value=SimpleNamespace(returncode=0)
            ) as command,
        ):
            prepare("robot", wait=lambda _: None)
        command.assert_called_once_with(
            ["/home/agi/app/bin/scene_control", "remove", "vr_control"], timeout=35, check=False
        )
