"""G01-only test. Record three seconds, then delete only that fresh test episode.

For an offline test, run python -m unittest discover -s tests -p test_recording_management.py.
This live check never accepts a UUID, a receipt, or an existing recording as input.
"""

import asyncio
import json
import secrets
from types import SimpleNamespace

from recording_data import write_json
from recording_management import delete_sample, owned_sample, verify_factory_record
from verification._recording import new_manager, recording_args, task_rows


async def check(out):
    manager = new_manager(out)
    owner = secrets.token_hex(16)
    manager.description = "Quest deletion test " + owner
    try:
        manager.toggle()
        await manager.job
        if manager.phase != "recording":
            raise RuntimeError(manager.snapshot())
        manager.meta.update(test_only=True, test_owner=owner)
        await manager._persist()
        await asyncio.sleep(3)
        manager.request_stop("verification")
        await manager.job
        if manager.phase not in ("saved", "saved_with_warnings"):
            raise RuntimeError(manager.snapshot())
        uid = manager.uid
        folder, meta = owned_sample(manager.root, uid)
        before = manager.dlb.before
        if (
            not uid
            or uid != manager.dlb.created
            or uid in before
            or meta.get("test_only") is not True
            or meta.get("test_owner") != owner
            or meta.get("description") != manager.description
            or meta.get("started_ns") != manager.started_ns
            or not verify_factory_record(manager.root, uid)
        ):
            raise RuntimeError("Cannot verify ownership of the fresh test episode")
        rows = task_rows(manager.root)
        if rows.pop(uid, None) is None or rows != before or manager.dlb.active.exists():
            raise RuntimeError(
                "Task list changed during the test. Leaving the test episode intact."
            )
        # Never pass the service's real export or cache directories to the deletion path.
        app = dict(
            recorder=manager,
            record_exports={},
            lerobot_jobs=SimpleNamespace(tasks={}, root=manager.export_root / "lerobot"),
        )
        receipt = dict(uid=uid, deleted=False, test_only=True)
        write_json(out / "receipt.json", receipt)
        await delete_sample(app, uid)
        if folder.exists() or task_rows(manager.root) != before:
            raise RuntimeError("Post-deletion verification failed")
        receipt.update(deleted=True, foreign_rows_unchanged=True)
        write_json(out / "receipt.json", receipt)
        print(json.dumps(receipt))
    finally:
        await manager.close()


if __name__ == "__main__":
    args = recording_args(__doc__, deletion=True)
    asyncio.run(check(args.out))
