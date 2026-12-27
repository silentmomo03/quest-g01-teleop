"""Make explicitly selected, completed Quest samples readable by other local users."""

import argparse
import copy
import json
import os
import shutil
import stat
import tempfile
import uuid
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

if __package__:
    from . import connection_manager_setup as manager
else:
    import connection_manager_setup as manager


def normalize_tree(root, ledger):
    counts = dict(directories=0, files=0, changed=0, skipped_links=0)
    for base, dirs, files in os.walk(root, followlinks=False):
        kept = []
        for d in dirs:
            if (Path(base) / d).is_symlink():
                counts["skipped_links"] += 1
            else:
                kept.append(d)
        dirs[:] = kept
        for p in [Path(base), *(Path(base) / n for n in files)]:
            s = p.lstat()
            if stat.S_ISLNK(s.st_mode) or (stat.S_ISREG(s.st_mode) and s.st_nlink != 1):
                counts["skipped_links"] += 1
                continue
            if stat.S_ISDIR(s.st_mode):
                mode = 0o755
                counts["directories"] += 1
            elif stat.S_ISREG(s.st_mode):
                mode = 0o644
                counts["files"] += 1
            else:
                continue
            if stat.S_IMODE(s.st_mode) != mode:
                ledger.write(
                    json.dumps(
                        dict(path=str(p), mode=stat.S_IMODE(s.st_mode), uid=s.st_uid, gid=s.st_gid)
                    )
                    + "\n"
                )
                os.chmod(p, mode, follow_symlinks=False)
                counts["changed"] += 1
    return counts


def normalize_zip(path, backup):
    with zipfile.ZipFile(path) as z:
        entries = z.infolist()
        parents = set()
        for i in entries:
            name = PurePosixPath(i.filename)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError("Unexpected archive path: " + i.filename)
            parents.update(str(p) + "/" for p in name.parents if str(p) != ".")
        known = {i.filename for i in entries if i.is_dir()}
        if parents <= known and all(
            i.create_system == 3
            and stat.S_IMODE(i.external_attr >> 16) == (0o755 if i.is_dir() else 0o644)
            for i in entries
        ):
            return False
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    backup.chmod(0o600)
    before = path.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
    try:
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(temp, "w", allowZip64=True) as dest:
            dest.comment = source.comment
            for name in sorted(parents - known):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
                dest.writestr(info, b"")
            for old in source.infolist():
                info = copy.copy(old)
                info.create_system = 3
                info.external_attr = (
                    ((stat.S_IFDIR | 0o755) << 16) | 0x10
                    if info.is_dir()
                    else (stat.S_IFREG | 0o644) << 16
                )
                with source.open(old) as src, dest.open(info, "w", force_zip64=True) as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        with zipfile.ZipFile(path) as source, zipfile.ZipFile(temp) as dest:

            def payload(z):
                return [(i.filename, i.CRC, i.file_size) for i in z.infolist() if not i.is_dir()]

            if payload(source) != payload(dest) or dest.testzip() is not None:
                raise ValueError("archive data changed while updating permissions")
        os.chown(temp, before.st_uid, before.st_gid)
        temp.chmod(0o644)
        os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return True


def selected_data(record, exports, ids, include_zip):
    samples, archives = [], []
    for uid in dict.fromkeys(ids):
        if str(uuid.UUID(uid)) != uid:
            raise ValueError("expected a canonical sample UUID")
        folder = record / uid
        metadata = folder / "quest/episode.json"
        if metadata.resolve(strict=True) != metadata:
            raise ValueError("linked sample path")

        def validate(meta):
            if (
                meta.get("uid") != uid
                or meta.get("source") != "quest"
                or meta.get("task_mode") != "ODC"
                or meta.get("version") != "quest-recording-1"
                or meta.get("state") not in ("saved", "saved_with_warnings")
            ):
                raise ValueError("expected a completed Quest sample: " + uid)

        validate(json.loads(metadata.read_text(encoding="utf-8")))
        samples.append(folder)
        if include_zip:
            archive = exports / (uid + ".zip")
            if archive.resolve(strict=True) != archive or archive.stat().st_nlink != 1:
                raise ValueError("linked archive path")
            with zipfile.ZipFile(archive) as z:
                info = z.getinfo(uid + "/quest/episode.json")
                if info.file_size > 1024 * 1024:
                    raise ValueError("unexpected archive metadata size")
                validate(json.loads(z.read(info)))
            archives.append(archive)
    return samples, archives


def apply_permissions(samples, archives):
    backup = Path("/opt/quest-g01/backups") / (
        "data-permissions-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    backup.mkdir(parents=True, mode=0o700)
    total = dict(directories=0, files=0, changed=0, skipped_links=0)
    with (backup / "previous-permissions.jsonl").open("w") as ledger:
        for root in samples:
            for k, v in normalize_tree(root, ledger).items():
                total[k] += v
        zip_count = 0
        for p in archives:
            s = p.stat()
            if stat.S_IMODE(s.st_mode) != 0o644:
                ledger.write(
                    json.dumps(
                        dict(path=str(p), mode=stat.S_IMODE(s.st_mode), uid=s.st_uid, gid=s.st_gid)
                    )
                    + "\n"
                )
            zip_count += normalize_zip(p, backup / "archives" / p.name)
            os.chmod(p, 0o644, follow_symlinks=False)
    print(
        json.dumps(
            dict(samples=len(samples), **total, zip_metadata_updated=zip_count, backup=str(backup)),
            ensure_ascii=False,
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", action="append", required=True, metavar="UUID")
    parser.add_argument("--include-native-zip", action="store_true")
    parser.add_argument(
        "--apply", action="store_true", help="Apply 0755/0644 instead of listing the selected paths"
    )
    args = parser.parse_args()
    record = Path("/data/record")
    exports = Path("/data/agi/quest-service/exports")
    if not args.apply:
        samples, archives = selected_data(record, exports, args.sample, args.include_native_zip)
        for path in samples + archives:
            print(path)
        return
    if os.geteuid() != 0:
        raise SystemExit("Run as root to preserve existing ownership.")
    with manager.recovery_inhibit():
        if not manager.MAINTENANCE.exists() or manager.receiver_state() != "inactive":
            raise SystemExit("Enable maintenance and stop the receiver first.")
        apply_permissions(*selected_data(record, exports, args.sample, args.include_native_zip))


if __name__ == "__main__":
    main()
