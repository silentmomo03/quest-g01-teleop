"""First installation only. Install a verified release and enable receiver and manager."""

import argparse
import hashlib
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

if __package__:
    from . import connection_manager_setup as manager
    from .create_pairing import ipv4, validate_pairing
else:
    import connection_manager_setup as manager
    from create_pairing import ipv4, validate_pairing

ROOT = Path("/opt/quest-g01")
DATA = Path("/data/agi/quest-service")


FILES = {
    "quest_server.py",
    "quest.html",
    "quest_ui.js",
    "ui_spatial.js",
    "ui_status.py",
    "service_prepare.py",
    "copilot_teleop.py",
    "copilot_vr_input.py",
    "quest_native_input.py",
    "quest_motion.py",
    "quest_vr_control.py",
    "arm_smoothing.py",
    "configs/arm_smoothing.json",
    "deploy/requirements-motion.txt",
    "quest_connection_manager.py",
    "deploy/connection_manager_setup.py",
    "deploy/quest-g01-manager.service",
    "deploy/quest-g01-manager.socket",
    "deploy/quest-g01-start.socket",
    "deploy/quest-g01-start@.service",
    "deploy/install_service.py",
    "deploy/publish_release.py",
    "deploy/create_pairing.py",
    "requirements.txt",
    "deploy/requirements-lerobot.txt",
    "deploy/install_lerobot.sh",
    "deploy/start-quest.sh",
    "deploy/quest-g01.service",
    "deploy/quest-g01.logrotate",
    "recording.py",
    "recording_api.py",
    "recording_data.py",
    "lerobot_alignment.py",
    "lerobot_export.py",
    "lerobot_jobs.py",
    "lerobot_streaming.py",
    "lerobot_cache.py",
    "lerobot_hardware.py",
    "lerobot_episode_cache.py",
    "recording_management.py",
}


def read_regular(staging, name):
    path = staging / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("expected a regular deployment file: " + name)
    return path.read_bytes()


def verified_payloads(staging, checksum):
    staging = staging.resolve(strict=True)
    raw = read_regular(staging, "manifest.json")
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError("manifest changed")
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or set(manifest) != FILES:
        raise ValueError("unexpected deployment files")
    payloads = {}
    for name, checksum in manifest.items():
        data = read_regular(staging, name)
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError("file changed: " + name)
        if name.endswith(".py"):
            compile(data, name, "exec")
        payloads[name] = data
    return raw, payloads


def verify_motion_runtime(staging):
    # Validate in the controller interpreter before touching the active release.
    # Dependency installation is explicit; this installer never upgrades vendor libraries.
    motion_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("QUEST_ARM_SMOOTHING", "QUEST_ARM_SMOOTHING_CONFIG")
    }
    motion_env["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT / "python-deps"), str(DATA / "python-motion"))
    )
    subprocess.run(
        [
            "/usr/bin/python3",
            "-B",
            "-c",
            "import aiohttp, sys, yaml; sys.path.insert(0, sys.argv[1]); "
            "from arm_smoothing import load_config, PoseSmoother, JointTrajectory; "
            "c=load_config(sys.argv[2]); "
            '[PoseSmoother(c["pose"]) for _ in [0] if c["enabled"] and c["pose"]["enabled"]]; '
            '[JointTrajectory(c["trajectory"], c["limits"][s]) for s in ("left","right") '
            'if c["enabled"] and c["trajectory"]["enabled"]]',
            str(staging.resolve()),
            str((staging / "configs/arm_smoothing.json").resolve()),
        ],
        check=True,
        env=motion_env,
        cwd="/",
    )


def write_release(release, raw, payloads):
    """Create a fresh tree readable by the unprivileged connection manager."""
    release.mkdir(parents=True, mode=0o755)
    for name, data in payloads.items():
        dest = release / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if name.endswith(".sh") else 0o644)
    (release / "manifest.json").write_bytes(raw)
    subprocess.run(["bash", "-n", str(release / "deploy/start-quest.sh")], check=True)
    verify_motion_runtime(release)


def first_install(staging, checksum, host, pair, locator_ip):
    raw, payloads = verified_payloads(staging, checksum)
    host, locator_ip = ipv4(host), ipv4(locator_ip)
    if not pair.is_absolute() or pair.resolve() != pair or pair.is_relative_to(staging.resolve()):
        raise ValueError("use an absolute pairing path outside the staging directory")
    validate_pairing(pair, host)
    current = ROOT / "current"
    if current.exists() or current.is_symlink() or manager.ENVIRONMENT.exists():
        raise RuntimeError("already installed; use publish_release.py")
    if manager.MAINTENANCE.exists() or (DATA / "recording-active.json").exists():
        raise RuntimeError("maintenance or recording recovery in progress")
    for path in manager.configuration(staging, pair):
        if path.exists() or path.is_symlink():
            raise RuntimeError("refusing to overwrite existing configuration: " + str(path))
    for port in (18766, 18767):
        for flags in ("-nt", "-lnt"):
            if subprocess.check_output(["ss", "-H", flags, f"sport = :{port}"]).strip():
                raise RuntimeError(f"port {port} is already in use")

    ROOT.mkdir(mode=0o755, exist_ok=True)
    release = ROOT / "releases" / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + checksum[:8])
    write_release(release, raw, payloads)
    backup = ROOT / "backups" / release.name
    backup.mkdir(parents=True, mode=0o700)
    before = manager.snapshot(release, pair, backup / "manager-before.json")
    logdir = DATA / "logs"
    logdir.mkdir(parents=True, mode=0o700, exist_ok=True)
    env = (
        f"QUEST_ROBOT_HOST={host}\nQUEST_PAIR_DIR={pair}\n"
        f"QUEST_LOG_DIR={logdir}\nLOCATOR_IP={locator_ip}\n"
    )
    current.symlink_to(release, target_is_directory=True)
    try:
        manager.atomic(manager.ENVIRONMENT, env.encode(), 0o600)
        manager.install(release, pair)
        subprocess.run(["systemctl", "enable", "--now", manager.RECEIVER], check=True)
        subprocess.run(["systemctl", "is-enabled", manager.RECEIVER], check=True)
    except BaseException:
        subprocess.run(["systemctl", "disable", "--now", manager.RECEIVER], check=False)
        current.unlink()
        manager.ENVIRONMENT.unlink(missing_ok=True)
        manager.restore(before)
        raise
    print("release", release)
    print("backup", backup)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("staging", type=Path)
    p.add_argument("manifest_sha256")
    p.add_argument(
        "--host", required=True, type=ipv4, help="Receiver IPv4 address used for Quest pairing"
    )
    p.add_argument(
        "--locator-ip",
        required=True,
        type=ipv4,
        help="Internal discovery IPv4 from G01 vendor configuration",
    )
    p.add_argument("--pair-dir", required=True, type=Path)
    a = p.parse_args()
    if os.geteuid() != 0:
        raise ValueError("requires root")
    os.umask(0o022)
    with manager.recovery_inhibit():
        first_install(a.staging, a.manifest_sha256, a.host, a.pair_dir, a.locator_ip)


if __name__ == "__main__":
    main()
