"""Update an existing Quest installation from a complete manifest, with rollback.

Preserves pairing, data and native packages; manager units are updated with rollback.
Use install_service.py for first installation; this entry requires an existing one.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from . import connection_manager_setup as manager
    from .install_service import DATA, ROOT, ipv4, verified_payloads, write_release
else:
    import connection_manager_setup as manager
    from install_service import DATA, ROOT, ipv4, verified_payloads, write_release


def require_updatable():
    if manager.MAINTENANCE.exists():
        raise RuntimeError("leave maintenance before updating the receiver")
    if subprocess.run(["systemctl", "is-enabled", "--quiet", manager.RECEIVER]).returncode:
        raise RuntimeError("receiver is disabled or masked")


def check_idle(get):
    state = manager.receiver_state()
    if state == "active":
        if manager.require_idle(get)["scene"] != "copilot":
            raise RuntimeError("Copilot scene is required")
        return True
    if state != "inactive":
        raise RuntimeError("service is not in a stable state: " + state)
    if Path(Path("/data/launcher/scene").read_text().strip()).name != "copilot.json":
        raise RuntimeError("Copilot scene is required")
    if (DATA / "recording-active.json").exists():
        raise RuntimeError("recording recovery state exists")
    forbidden = {
        b"quest_server.py",
        b"quest_vr_control.py",
        b"lerobot_export.py",
        b"vr_arm_control",
        b"vr_body_control",
        b"vr_gripper_control",
        b"vr_hand_control",
    }
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = path.read_bytes().split(b"\0")
        except OSError:
            continue
        if any(a.rsplit(b"/", 1)[-1] in forbidden for a in argv):
            raise RuntimeError("controller/export process still exists: " + str(path))
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path)
    parser.add_argument("manifest_sha256")
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise ValueError("requires root")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", args.name):
        raise ValueError("invalid release name")
    os.umask(0o022)
    raw, payloads = verified_payloads(args.staging, args.manifest_sha256)
    with manager.recovery_inhibit():
        publish(args.name, raw, payloads)


def publish(name, raw, payloads):
    require_updatable()
    root = ROOT
    current = root / "current"
    if not current.is_symlink():
        raise ValueError("existing current release is required")
    previous = current.resolve(strict=True)
    if previous.parent != (root / "releases").resolve():
        raise ValueError("unexpected current release directory")
    old = json.loads((previous / "manifest.json").read_text())
    for filename, checksum in old.items():
        path = previous / filename
        if (
            not path.resolve().is_relative_to(previous)
            or hashlib.sha256(path.read_bytes()).hexdigest() != checksum
        ):
            raise ValueError("active release was modified: " + filename)
    env = manager.settings()
    if not env.get("LOCATOR_IP"):
        raise ValueError("set the vendor LOCATOR_IP in /etc/default/quest-g01 first")
    ipv4(env["LOCATOR_IP"])
    pair = Path(env["QUEST_PAIR_DIR"])
    get = manager.receiver_client(env)
    was_active = check_idle(get)
    dest = root / "releases" / name
    backup = root / "backups" / name
    if dest.exists() or backup.exists():
        raise ValueError("release name already exists")
    write_release(dest, raw, payloads)
    backup.mkdir(mode=0o700, parents=True)
    (backup / "previous-release.txt").write_text(str(previous) + "\n")
    shutil.copy2(previous / "manifest.json", backup / "manifest.json")
    require_updatable()
    if check_idle(get) != was_active:
        raise RuntimeError("receiver state changed during update")
    manager_before = manager.snapshot(dest, pair, backup / "manager-before.json")
    status = switch_release(current, previous, dest, manager_before, get, pair, was_active)
    new = json.loads(raw)
    result = dict(
        release=str(dest),
        previous=str(previous),
        backup=str(backup),
        manifest_sha256=hashlib.sha256(raw).hexdigest(),
        changed=sorted(n for n in new if old.get(n) != new[n]),
        removed=sorted(set(old) - set(new)),
        previous_service_active=was_active,
        status=status,
    )
    (backup / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


def switch_release(current, previous, dest, manager_before, get, pair, was_active):
    link = current.parent / "current.publish-new"
    if link.exists() or link.is_symlink():
        raise RuntimeError("another publication link exists")
    link.symlink_to(dest, target_is_directory=True)
    link.replace(current)
    try:
        manager.install(dest, pair)
        subprocess.run(["systemctl", "restart", manager.RECEIVER], check=True)
        deadline = time.monotonic() + 45
        last_readiness = None
        while True:
            try:
                status = get("/api/ui/status")
                observed = (
                    status.get("controller"),
                    status.get("readiness_state"),
                    status.get("ready_for_teleop"),
                )
                if observed != last_readiness:
                    print(
                        "receiver readiness: " + json.dumps(status, ensure_ascii=False),
                        file=sys.stderr,
                    )
                    last_readiness = observed
                if not status.get("ready_for_teleop"):
                    raise RuntimeError("controller/feedback is not ready")
                return status
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(1)
    except BaseException:
        link.symlink_to(previous, target_is_directory=True)
        link.replace(current)
        try:
            manager.restore(manager_before)
        finally:
            subprocess.run(
                ["systemctl", "restart" if was_active else "stop", manager.RECEIVER], check=True
            )
        raise


if __name__ == "__main__":
    main()
