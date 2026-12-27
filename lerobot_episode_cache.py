"""Verified per-episode cache. Writer consumes private copies, never cached originals."""

import json
import os
import shutil
import tempfile
from pathlib import Path

from lerobot_cache import file_digest, fingerprint
from recording_data import write_json


class EpisodeCache:
    def __init__(self, root, source_root, backend):
        self.root = Path(root)
        self.source_root = source_root
        self.backend = backend
        self.root.mkdir(parents=True, exist_ok=True)

    def key(self, uid):
        return fingerprint(self.source_root, self.backend, [uid], media_only=True)

    def load(self, uid, key):
        folder = self.root / uid / key
        try:
            meta = json.loads((folder / "complete.json").read_text())
            if meta["uid"] != uid or meta["key"] != key:
                return None
            for name, checksum in meta["files"].items():
                if Path(name).name != name or (folder / name).is_symlink():
                    return None
                if file_digest(folder / name) != checksum:
                    return None
            return folder, meta
        except (OSError, ValueError, KeyError):
            return None

    def build(self, uid, builder):
        key = self.key(uid)
        hit = self.load(uid, key)
        if hit:
            return *hit, True
        parent = self.root / uid
        parent.mkdir(exist_ok=True)
        if self.root.is_symlink() or parent.is_symlink():
            raise ValueError("缓存目录路径异常")
        work = Path(tempfile.mkdtemp(prefix="building-", dir=parent))
        work.chmod(0o755)
        try:
            result = builder(work)
            if self.key(uid) != key:
                raise RuntimeError("源样本在转换期间变化")
            result.update(
                uid=uid,
                key=key,
                backend=self.backend,
                files={p.name: file_digest(p) for p in work.iterdir() if p.is_file()},
            )
            write_json(work / "complete.json", result)
            for p in work.iterdir():
                p.chmod(0o644)
            dest = parent / key
            if dest.exists():
                shutil.rmtree(dest)  # only this project's invalid cache entry
            os.replace(work, dest)
            return dest, result, False
        finally:
            if work.exists():
                shutil.rmtree(work)


class CachedEncoder:
    """Official save_episode interface for videos already encoded and checked."""

    def __init__(self, folder, meta, temp_root):
        self.folder = folder
        self.meta = meta
        self.temp_root = temp_root
        self.copies = []

    def finish_episode(self):
        import numpy as np

        output = {}
        for key, stats in self.meta["video_stats"].items():
            name = key.split(".")[-1] + ".mp4"
            folder = Path(tempfile.mkdtemp(prefix="reuse-", dir=self.temp_root))
            folder.chmod(0o755)
            self.copies.append(folder)
            destination = folder / "video.mp4"
            shutil.copyfile(self.folder / name, destination)
            destination.chmod(0o644)
            output[key] = (destination, {k: np.asarray(v) for k, v in stats.items()})
        return output

    def close(self):
        for folder in self.copies:
            if folder.exists():
                shutil.rmtree(folder)
        self.copies = []
