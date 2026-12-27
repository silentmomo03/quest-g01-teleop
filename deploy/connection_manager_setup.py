"""Install the restricted connection manager; maintain receiver recovery locks."""

import argparse
import base64
import json
import os
import re
import secrets
import ssl
import subprocess
import tempfile
import urllib.request
from contextlib import contextmanager
from pathlib import Path

MAINTENANCE = Path("/var/lib/quest-g01/maintenance")
INHIBIT = Path("/run/quest-g01/recovery-inhibit")
SOCKET = "quest-g01-manager.socket"
SERVICE = "quest-g01-manager.service"
START_SOCKET = "quest-g01-start.socket"
USER = "quest-g01-manager"
RECEIVER = "quest-g01.service"
ENVIRONMENT = Path("/etc/default/quest-g01")


def atomic(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        except BaseException:
            Path(f.name).unlink(missing_ok=True)
            raise
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


@contextmanager
def recovery_inhibit(path=None):
    path = path or INHIBIT
    path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    identity = secrets.token_hex(16).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(identity)
    try:
        yield
    finally:
        if path.exists() and path.read_bytes() == identity:
            path.unlink()


def configuration(source, pair):
    if not pair.is_absolute() or not re.fullmatch(r"/[A-Za-z0-9._/-]+", pair.as_posix()):
        raise ValueError("use an absolute pairing path with ordinary filename characters")
    credentials = "[Service]\n" + "".join(
        f"LoadCredential={n}:{pair / n}\n" for n in ("receiver.crt", "tls.key", "pair.txt")
    )
    return {
        Path("/etc/systemd/system") / RECEIVER: (source / "deploy" / RECEIVER).read_bytes(),
        Path("/etc/logrotate.d/quest-g01"): (source / "deploy/quest-g01.logrotate").read_bytes(),
        Path("/etc/systemd/system") / SOCKET: (source / "deploy" / SOCKET).read_bytes(),
        Path("/etc/systemd/system") / SERVICE: (source / "deploy" / SERVICE).read_bytes(),
        Path("/etc/systemd/system") / (SERVICE + ".d") / "pairing.conf": credentials.encode(),
        Path("/etc/systemd/system") / START_SOCKET: (source / "deploy" / START_SOCKET).read_bytes(),
        Path("/etc/systemd/system/quest-g01-start@.service"): (
            source / "deploy/quest-g01-start@.service"
        ).read_bytes(),
    }


def snapshot(source, pair, backup):
    files = configuration(source, pair)
    state = {
        "files": {
            str(p): base64.b64encode(p.read_bytes()).decode() if p.exists() else None for p in files
        },
        "enabled": subprocess.run(["systemctl", "is-enabled", "--quiet", SOCKET]).returncode == 0,
        "active": subprocess.run(["systemctl", "is-active", "--quiet", SOCKET]).returncode == 0,
        "start_enabled": subprocess.run(
            ["systemctl", "is-enabled", "--quiet", START_SOCKET]
        ).returncode
        == 0,
        "start_active": subprocess.run(
            ["systemctl", "is-active", "--quiet", START_SOCKET]
        ).returncode
        == 0,
        "service_active": subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode
        == 0,
    }
    backup.write_text(json.dumps(state, indent=2) + "\n")
    return state


def install(source, pair):
    import pwd

    try:
        pwd.getpwnam(USER)
    except KeyError:
        subprocess.run(
            [
                "useradd",
                "--system",
                "--user-group",
                "--no-create-home",
                "--shell",
                "/usr/sbin/nologin",
                USER,
            ],
            check=True,
        )
    files = configuration(source, pair)
    for path, data in files.items():
        atomic(path, data)
    MAINTENANCE.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    subprocess.run(
        [
            "systemd-analyze",
            "verify",
            *[str(p) for p in files if p.suffix in (".service", ".socket")],
        ],
        check=True,
    )
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", START_SOCKET, SOCKET], check=True)
    subprocess.run(["systemctl", "try-restart", SERVICE], check=True)


def restore(state):
    subprocess.run(["systemctl", "stop", SERVICE, SOCKET, START_SOCKET], check=False)
    subprocess.run(["systemctl", "disable", SOCKET, START_SOCKET], check=False)
    for name, data in state["files"].items():
        p = Path(name)
        if data is None:
            p.unlink(missing_ok=True)
        else:
            atomic(p, base64.b64decode(data))
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    if state["enabled"]:
        subprocess.run(["systemctl", "enable", SOCKET], check=True)
    if state["start_enabled"]:
        subprocess.run(["systemctl", "enable", START_SOCKET], check=True)
    if state["start_active"]:
        subprocess.run(["systemctl", "start", START_SOCKET], check=True)
    if state["active"]:
        subprocess.run(["systemctl", "start", SOCKET], check=True)
    if state["service_active"]:
        subprocess.run(["systemctl", "start", SERVICE], check=True)


def settings():
    return dict(
        line.split("=", 1)
        for line in ENVIRONMENT.read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )


def receiver_client(env):
    pair = Path(env["QUEST_PAIR_DIR"])
    key = (pair / "pair.txt").read_text().strip()
    client = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(
            context=ssl.create_default_context(cafile=str(pair / "receiver.crt"))
        ),
    )
    base = "https://" + env["QUEST_ROBOT_HOST"] + ":18766"

    def get(path):
        request = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + key})
        with client.open(request, timeout=8) as response:
            return json.load(response)

    return get


def require_idle(get):
    status = get("/api/ui/status")
    if status["session_active"]:
        raise RuntimeError("active headset control session")
    recordings = get("/api/recordings")
    if recordings["current"]["state"] in ("starting", "recording", "stopping", "processing"):
        raise RuntimeError("active recording")
    if recordings.get("native_export_active") or recordings.get("data_operation_active"):
        raise RuntimeError("active data operation or native export")
    if any(
        j["state"] not in ("complete", "failed") for j in get("/api/recordings/lerobot")["jobs"]
    ):
        raise RuntimeError("active LeRobot export")
    return status


def receiver_state():
    return subprocess.check_output(
        ["systemctl", "show", RECEIVER, "-p", "ActiveState", "--value"], text=True
    ).strip()


def maintenance(mode):
    if os.geteuid() != 0:
        raise ValueError("requires root")
    with recovery_inhibit():
        if mode == "off":
            MAINTENANCE.unlink(missing_ok=True)
            print("Maintenance cleared; the next paired connection can start the receiver.")
            return
        state = receiver_state()
        if state == "active":
            require_idle(receiver_client(settings()))
        elif state not in ("inactive", "failed"):
            raise RuntimeError("wait for a stable service state: " + state)
        created = not MAINTENANCE.exists()
        if created:
            atomic(MAINTENANCE, b"maintenance\n", 0o600)
        try:
            subprocess.run(["systemctl", "stop", RECEIVER], check=True)
        except BaseException:
            if created:
                MAINTENANCE.unlink(missing_ok=True)
            raise
        print("Maintenance enabled; paired connection requests will not start the receiver.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maintenance", choices=("on", "off"), required=True)
    maintenance(parser.parse_args().maintenance)
