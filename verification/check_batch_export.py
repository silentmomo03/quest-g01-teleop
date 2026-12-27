"""Benchmark a first export and a renamed repeat in an isolated workspace.

Default input is synthetic. --episode accepts a saved Quest episode directory
and may be repeated. --api tests creation, reuse and deletion of test exports
on a local test server with synthetic inputs only. Use the LeRobot environment.
"""

import argparse
import asyncio
import json
import secrets
import sys
import time
from pathlib import Path
from unittest.mock import patch

from lerobot_cache import fingerprint
from lerobot_export import convert
from recording_data import write_json
from verification.check_lerobot import synthetic_samples, workspace


def export(root, source, uids, name, backend):
    folder = root / "jobs" / name
    folder.mkdir(parents=True, exist_ok=False)
    output = root / "exports" / name
    job = dict(
        name=name,
        created_ns=time.time_ns(),
        uids=uids,
        source_root=str(source),
        output=str(output),
        archive=str(output) + ".zip",
        temp_root=str(root / "tmp" / name),
        cache_root=str(root / "cache"),
        video_backend=backend,
    )
    write_json(folder / "request.json", job)

    def progress(state, **fields):
        write_json(folder / "progress.json", dict(state=state, updated_ns=time.time_ns(), **fields))

    start = time.perf_counter()
    result = convert(job, progress)
    summary = dict(
        name=name,
        seconds=round(time.perf_counter() - start, 3),
        cache_hits=result["cache_hits"],
        episodes=len(result["episodes"]),
        frames=result["validation"]["frames"],
        stages=result["stage_seconds_before_packing"],
        fallbacks=result["hardware_fallbacks"],
    )
    print(json.dumps(summary), flush=True)
    return job, summary


async def api_check(root, source, uids):
    from aiohttp.test_utils import TestClient, TestServer

    from quest_server import create_app

    key = secrets.token_urlsafe(32)
    app = create_app(key, root / "logs", live=False)
    manager = app["recorder"]
    manager.root = source
    manager.state_path = root / "active.json"
    manager.export_root = root / "exports"
    jobs = app["lerobot_jobs"]
    headers = {"Authorization": "Bearer " + key}
    report, ids = [], []
    endpoint = "/api/recordings/lerobot"
    async with TestClient(TestServer(app)) as client:
        for name in ("api_first", "api_rename"):
            start = time.perf_counter()
            response = await client.post(
                endpoint, headers=headers, json={"name": name, "uids": uids}
            )
            assert response.status == 202, await response.text()
            job_id = (await response.json())["id"]
            ids.append(job_id)
            task = jobs.tasks.get(job_id)
            if task is not None:
                await task
            path = jobs.job_folder(job_id) / "progress.json"
            status = json.loads(path.read_text(encoding="utf-8"))
            assert status["state"] == "complete" and status["cache_verified"], status
            report.append(
                dict(
                    name=name,
                    seconds=round(time.perf_counter() - start, 3),
                    cache_hits=status["cache_hits"],
                    validation=status["validation"],
                )
            )
        start = time.perf_counter()
        response = await client.post(
            endpoint, headers=headers, json={"name": "api_rename", "uids": uids}
        )
        assert response.status == 200 and (await response.json())["id"] == ids[-1]
        report.append(dict(exact_repeat_seconds=round(time.perf_counter() - start, 3)))
        response = await client.post(
            "/api/recordings/exports/delete",
            headers=headers,
            json={"ids": ["lerobot:" + job_id for job_id in ids]},
        )
        deleted = await response.json()
        assert len(deleted["results"]) == len(ids) and all(
            r["deleted"] for r in deleted["results"]
        ), deleted
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--count", type=int, help="Synthetic episode count, 1 to 100 (default 2)")
    inputs.add_argument("--episode", type=Path, action="append", help="Read-only episode directory")
    parser.add_argument(
        "--out", type=Path, help="Keep results in a new directory outside the input tree"
    )
    parser.add_argument(
        "--api", action="store_true", help="Exercise the local Linux export worker instead"
    )
    parser.add_argument(
        "--quality", action="store_true", help="Compare numerical arrays and image PSNR"
    )
    parser.add_argument("--backend", choices=("auto", "cpu"), default="auto")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without -O so all checks execute.")
    if args.api and (args.episode or args.quality or args.backend != "auto"):
        parser.error("--api uses synthetic data and the default export settings")
    if args.count is not None and not 1 <= args.count <= 100:
        parser.error("--count must be between 1 and 100")
    if args.episode:
        from recording_management import owned_sample

        source = args.episode[0].parent.resolve()
        uids = [p.name for p in args.episode]
        if len(set(uids)) != len(uids) or len(uids) > 100:
            parser.error("Choose 1 to 100 distinct episodes")
        if any(p.parent.resolve() != source for p in args.episode):
            parser.error("All episodes must share a recording root")
        if args.out and args.out.resolve().is_relative_to(source):
            parser.error("--out must be outside the input tree")
        for uid in uids:
            owned_sample(source, uid)
    with workspace(args.out) as root:
        if not args.episode:
            source = root / "samples"
            uids = synthetic_samples(source, count=args.count or 2)
        before = fingerprint(source, "inputs", uids)
        if args.api:
            with patch("lerobot_jobs.PYTHON", Path(sys.executable)):
                results = asyncio.run(api_check(root, source, uids))
        else:
            first, cold = export(root, source, uids, "first", args.backend)
            second, warm = export(root, source, uids, "renamed", args.backend)
            results = [cold, warm]
            if args.quality:
                from verification.check_lerobot_speed import compare

                write_json(root / "quality.json", compare(first, second))
        if fingerprint(source, "inputs", uids) != before:
            raise RuntimeError("Source fingerprint changed during the benchmark")
        report = dict(
            results=results, source_fingerprint_unchanged=True, test_exports_deleted=args.api
        )
        write_json(root / "benchmark.json", report)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
