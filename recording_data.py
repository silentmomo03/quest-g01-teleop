"""Inspect and export native G01 episodes without changing their original files."""

import bisect
import json
import os
import shutil
import stat
import uuid
import zipfile
from pathlib import Path


def write_json(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.chmod(0o644)
    os.replace(temp, path)


def episode_path(root, uid):
    if str(uuid.UUID(uid)) != uid:
        raise ValueError("样本编号无效")
    root = Path(root).resolve()
    path = root / uid
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("样本路径无效")
    return path


def inspect_episode(folder):
    """Keep original times; use causal indexes, never fill missing streams with zeros."""
    folder = Path(folder)
    quest = folder / "quest"
    streams = {}
    warnings = []
    rows = []
    valid = []
    with (quest / "input.jsonl").open(encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
                rows.append(int(row["received_ns"]))
                valid.append(not row.get("input_error"))
            except (ValueError, KeyError):
                warnings.append("Quest 输入存在不完整行")
    streams["quest/received_ns"] = rows
    pauses = []
    open_pause = None
    event_file = quest / "input_events.jsonl"
    if event_file.exists():
        with event_file.open(encoding="utf-8") as f:
            for line in f:
                try:
                    event = json.loads(line)
                    stamp = int(event["time_ns"])
                    if event["event"] == "pause" and open_pause is None:
                        last = event.get("last_input_ns")
                        open_pause = dict(
                            start_ns=min(stamp, int(last) + 1) if last is not None else stamp,
                            detected_ns=stamp,
                            end_ns=None,
                            reason=event.get("reason", ""),
                        )
                    elif event["event"] == "resume" and open_pause is not None:
                        open_pause["end_ns"] = stamp
                        pauses.append(open_pause)
                        open_pause = None
                except (ValueError, TypeError, KeyError):
                    warnings.append("Quest 暂停事件存在不完整行")
    if open_pause is not None:
        pauses.append(open_pause)
    if pauses:
        warnings.append("Quest 输入存在明确暂停区间，训练前请按区间筛选或分段")
    if not rows:
        warnings.append("没有 Quest 输入帧")
    cameras = {}
    reference = []
    for camera in sorted((folder / "camera").iterdir()) if (folder / "camera").exists() else []:
        stamps = []
        for txt in camera.glob("*.txt"):
            with txt.open() as f:
                stamps.extend(int(line.split()[0]) for line in f if line.strip())
        if not stamps:
            stamps = [int(p.stem) for p in camera.glob("color/*.jpg") if p.stem.isdigit()]
        stamps.sort()
        streams["camera/" + camera.name] = stamps
        cameras[camera.name] = dict(
            frames=len(stamps),
            start_ns=stamps[0] if stamps else None,
            end_ns=stamps[-1] if stamps else None,
        )
        if camera.name == "head_color":
            reference = stamps
        if not stamps:
            warnings.append("相机无时间戳：" + camera.name)
    if not cameras:
        warnings.append("没有相机数据")
    h5info = {}
    try:
        import h5py

        with h5py.File(folder / "record/raw_joints.h5", "r") as h:

            def visit(name, obj):
                if not isinstance(obj, h5py.Dataset):
                    return
                h5info[name] = dict(
                    shape=list(obj.shape) if obj.shape is not None else None, dtype=str(obj.dtype)
                )
                if name.endswith("/timestamp") and obj.shape is not None:
                    streams[name] = [int(x) for x in obj[:]]
                    if not streams[name]:
                        warnings.append("未记录该路样本：" + name)

            h.visititems(visit)
    except (ImportError, OSError) as e:
        warnings.append("HDF5 未检查：" + str(e))
    summaries = {}
    indices = {}
    for name, stamps in streams.items():
        ordered = all(a <= b for a, b in zip(stamps, stamps[1:]))
        ns = not stamps or 10**17 < stamps[0] < 10**20
        summaries[name] = dict(
            count=len(stamps),
            ordered=ordered,
            nanoseconds=ns,
            start_ns=stamps[0] if stamps else None,
            end_ns=stamps[-1] if stamps else None,
            max_gap_ns=max((b - a for a, b in zip(stamps, stamps[1:])), default=0),
        )
        if not ordered or not ns:
            warnings.append("时间轴需核对：" + name)
            continue
        indices[name] = [bisect.bisect_right(stamps, t) - 1 for t in reference]
        if name == "quest/received_ns":
            for j, (t, i) in enumerate(zip(reference, indices[name])):
                if (i >= 0 and not valid[i]) or any(
                    p["start_ns"] <= t and (p["end_ns"] is None or t < p["end_ns"]) for p in pauses
                ):
                    indices[name][j] = -1
        if reference and stamps and (stamps[0] > reference[0] or stamps[-1] < reference[-1]):
            warnings.append("时间覆盖未包含全部头部图像：" + name)
    native = {}
    meta = folder / "meta_info.json"
    if meta.exists():
        r = json.loads(meta.read_text(encoding="utf-8"))
        native = {
            k: r.get(k)
            for k in ("duration", "is_aligned", "integrity", "data_validate", "fps_validate")
        }
        if (r.get("data_validate") or {}).get("validate") is False:
            warnings.append("原厂数据校验未通过")
        if (r.get("integrity") or {}).get("integrity") is False:
            warnings.append("原厂文件完整性校验未通过")
        if r.get("fps_validate") is False:
            warnings.append("原厂帧率检查未通过")
    else:
        warnings.append("原厂 meta_info.json 尚未生成")
    report = dict(
        reference="camera/head_color",
        reference_ns=reference,
        indices=indices,
        index_rule="last timestamp <= camera timestamp; -1 means missing, invalid or paused Quest input",
        input_pauses=pauses,
        resampled=False,
        clock_note="保留设备原始时间；Quest received_ns 为 G01 接收时间，不是头显曝光时间",
        streams=summaries,
        cameras=cameras,
        h5=h5info,
        native=native,
        warnings=warnings,
    )
    write_json(quest / "alignment.json", report)
    return dict(input_frames=len(rows), camera_count=len(cameras), warnings=warnings, native=native)


def export_episode(folder, destination):
    folder = Path(folder)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(".partial")
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
            for base, dirs, files in os.walk(folder, followlinks=False):
                dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()]
                directory = Path(base)
                info = zipfile.ZipInfo(
                    str(Path(folder.name) / directory.relative_to(folder)).replace("\\", "/") + "/"
                )
                info.create_system = 3
                info.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
                z.writestr(info, b"")
                for name in files:
                    p = Path(base) / name
                    if p.is_symlink():
                        continue
                    info = zipfile.ZipInfo.from_file(
                        p, str(Path(folder.name) / p.relative_to(folder))
                    )
                    info.create_system = 3
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    with p.open("rb") as source, z.open(info, "w", force_zip64=True) as target:
                        shutil.copyfileobj(source, target, 1024 * 1024)
        temp.chmod(0o644)
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination
