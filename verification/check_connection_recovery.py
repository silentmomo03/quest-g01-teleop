"""Idle-only integration check: stops/starts Quest services, never sends motion input."""

import argparse
import json
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def check(output):
    if not __debug__:
        raise RuntimeError("This integration test needs assertions enabled.")
    env = dict(
        line.split("=", 1)
        for line in Path("/etc/default/quest-g01").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    pair = Path(env["QUEST_PAIR_DIR"])
    key = (pair / "pair.txt").read_text().strip()
    context = ssl.create_default_context(cafile=str(pair / "receiver.crt"))

    def request(port, path, method="GET", authenticated=True):
        client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
        )
        headers = {"Authorization": "Bearer " + (key if authenticated else "invalid-test-key")}
        req = urllib.request.Request(
            f"https://{env['QUEST_ROBOT_HOST']}:{port}" + path,
            headers=headers,
            data=b"" if method == "POST" else None,
            method=method,
        )
        try:
            with client.open(req, timeout=8) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, None

    def manager(method="GET", authenticated=True):
        return request(
            18767, "/v1/ensure-running" if method == "POST" else "/v1/status", method, authenticated
        )

    def run(*args):
        return subprocess.run(args, check=True, capture_output=True, text=True)

    def state(unit, prop):
        return run("systemctl", "show", unit, "-p", prop, "--value").stdout.strip()

    def wait_ready():
        end = time.monotonic() + 45
        while time.monotonic() < end:
            code, r = manager("POST")
            if code == 200 and r["ready"]:
                return r
            time.sleep(0.5)
        raise RuntimeError("receiver did not become ready")

    root = Path("/opt/quest-g01/current").resolve()
    maintenance = root / "deploy/connection_manager_setup.py"
    marker = Path("/var/lib/quest-g01/maintenance")
    assert not marker.exists() and not Path("/run/quest-g01/recovery-inhibit").exists(), (
        "maintenance already active"
    )
    assert state("quest-g01.service", "UnitFileState") == "enabled"
    code, status = request(18766, "/api/ui/status")
    assert code == 200 and not status["session_active"]
    _, record = request(18766, "/api/recordings")
    if record.get("native_export_active") or record.get("data_operation_active"):
        raise RuntimeError("Wait for the current recording data operation to finish.")
    assert record["current"]["state"] not in ("starting", "recording", "stopping", "processing")
    _, jobs = request(18766, "/api/recordings/lerobot")
    assert not any(j["state"] not in ("complete", "failed") for j in jobs["jobs"])
    result = {}
    start_pid = state("quest-g01.service", "MainPID")
    try:
        wait_ready()
        result["manager_user"] = state("quest-g01-manager.service", "User")
        assert result["manager_user"] == "quest-g01-manager"
        forbidden = subprocess.run(
            [
                "runuser",
                "-u",
                "nobody",
                "--",
                "/usr/bin/python3",
                "-c",
                "import socket; s=socket.socket(socket.AF_UNIX); s.connect('/run/quest-g01/start.sock')",
            ],
            capture_output=True,
            text=True,
        )
        assert forbidden.returncode != 0 and "PermissionError" in forbidden.stderr
        result["other_local_user_cannot_trigger_start_socket"] = True
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: manager("POST"), range(8)))
        assert all(
            code == 200 and r["state"] in ("ready", "waiting_feedback") for code, r in responses
        )
        wait_ready()
        assert state("quest-g01.service", "MainPID") == start_pid
        result["repeated_connect_keeps_receiver_pid"] = True
        denied = subprocess.run(
            [
                "runuser",
                "-u",
                "quest-g01-manager",
                "--",
                "systemctl",
                "--no-ask-password",
                "stop",
                "quest-g01.service",
            ],
            capture_output=True,
        )
        assert denied.returncode != 0 and state("quest-g01.service", "MainPID") == start_pid
        result["manager_cannot_stop_receiver"] = True
        run("systemctl", "stop", "quest-g01.service")
        assert manager()[1]["state"] == "stopped"
        assert state("quest-g01.service", "ActiveState") == "inactive"
        assert manager("POST", False)[0] == 403
        assert state("quest-g01.service", "ActiveState") == "inactive"
        result["status_and_bad_auth_do_not_start"] = True
        begin = time.monotonic()
        wait_ready()
        result["paired_recovery_seconds"] = round(time.monotonic() - begin, 3)
        pid = state("quest-g01.service", "MainPID")
        assert pid != start_pid
        manager_pid = state("quest-g01-manager.service", "MainPID")
        run("systemctl", "stop", "quest-g01-manager.service")
        wait_ready()
        assert state("quest-g01-manager.service", "MainPID") != manager_pid
        assert state("quest-g01.service", "MainPID") == pid
        result["socket_reactivates_manager_without_receiver_restart"] = True
        run("/usr/bin/python3", str(maintenance), "--maintenance", "on")
        assert manager("POST")[1]["state"] == "maintenance"
        assert state("quest-g01.service", "ActiveState") == "inactive"
        result["maintenance_blocks_start"] = True
        run("/usr/bin/python3", str(maintenance), "--maintenance", "off")
        run("systemctl", "disable", "quest-g01.service")
        assert manager("POST")[1]["state"] == "disabled"
        assert state("quest-g01.service", "ActiveState") == "inactive"
        result["disabled_autostart_is_respected"] = True
        run("systemctl", "enable", "quest-g01.service")
        wait_ready()
        result["restored_ready"] = True
    finally:
        if marker.exists():
            run("/usr/bin/python3", str(maintenance), "--maintenance", "off")
        run("systemctl", "enable", "quest-g01.service")
        run("systemctl", "start", "quest-g01.service")
    output.write(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-service-check", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so all service and idle-state checks execute")
    with args.out.open("x", encoding="utf-8") as report:
        check(report)
