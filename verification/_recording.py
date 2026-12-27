"""Helpers for explicit, idle-only tests of the G01 recorder."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from recording import DLB, RecordingManager
from recording_data import episode_path


def recording_args(description, *, deletion=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--live-record-and-delete" if deletion else "--live-record",
        required=True,
        action="store_true",
        help="Use the native G01 recorder on an idle robot. Requires exclusive access.",
    )
    parser.add_argument(
        "--out",
        required=True,
        type=Path,
        help="New directory for test state and reports. Native recordings use the G01 storage.",
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so all verification checks execute.")
    return args


def task_rows(root):
    """Take a read-only snapshot. Never create or update the native database."""
    uri = (root / "dlb.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return {row[0]: row[1:] for row in db.execute("SELECT uuid, * FROM tasks")}


class NewRecordingOnly(DLB):
    """Reject an existing task before RecordingManager writes any metadata."""

    def __init__(self, root, active):
        super().__init__()
        self.root = root
        self.active = active
        self.before = None
        self.created = None

    async def start(self, description):
        if self.before is not None or self.active.exists():
            raise RuntimeError("Refusing a second or concurrent recording")
        self.before = task_rows(self.root)
        existing = {path.name for path in self.root.iterdir()}
        result = await super().start(description)
        uid = result["record_uid"]
        folder = episode_path(self.root, uid)
        if uid in existing or uid in self.before or (folder / "quest").exists():
            raise RuntimeError("Recorder returned an existing episode. Refusing to modify it.")
        self.created = uid
        return result

    async def delete(self, uid):
        if not uid or uid != self.created or uid in self.before or self.active.exists():
            raise RuntimeError("Only the new test recording can be deleted")
        return await super().delete(uid)


def new_manager(out):
    default = RecordingManager()
    root = default.root.resolve()
    out = out.resolve()
    if out.is_relative_to(root):
        raise ValueError("Choose a report directory outside the recording tree")
    if default.state_path.exists():
        raise RuntimeError("An existing Quest recording needs attention first")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    return RecordingManager(
        root=root,
        state_path=out / "active.json",
        dlb=NewRecordingOnly(root, default.state_path),
    )
