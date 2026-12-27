"""Fingerprint immutable recording inputs plus task metadata and exporter code."""

import hashlib
import json
from pathlib import Path

from recording_data import episode_path

EXPORT_REVISION = "episode-cache-jetson-g2-v2"


def file_digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def fingerprint(source_root, name, uids, media_only=False):
    sources = []
    for uid in uids:
        folder = episode_path(source_root, uid)
        meta = json.loads((folder / "quest/episode.json").read_text(encoding="utf-8"))
        files = []
        for p in sorted((folder / "camera").rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(folder).as_posix()
            if not rel.startswith(
                ("camera/head_color/", "camera/hand_left/", "camera/hand_right/")
            ):
                continue
            s = p.stat()
            files.append([rel, s.st_size, s.st_mtime_ns, s.st_ctime_ns])
        sources.append(
            dict(
                uid=uid,
                task="" if media_only else meta.get("description", ""),
                label="" if media_only else meta.get("label", "unmarked"),
                h5=file_digest(folder / "record/raw_joints.h5"),
                quest=file_digest(folder / "quest/input.jsonl")
                if (folder / "quest/input.jsonl").exists()
                else None,
                cameras=files,
            )
        )
    here = Path(__file__).parent
    code = {
        p: file_digest(here / p)
        for p in (
            "lerobot_export.py",
            "lerobot_alignment.py",
            "lerobot_streaming.py",
            "lerobot_cache.py",
            "lerobot_hardware.py",
            "lerobot_episode_cache.py",
        )
    }
    payload = dict(revision=EXPORT_REVISION, name=name, sources=sources, code=code)
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
