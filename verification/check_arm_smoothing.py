"""Reproduce motion-stage comparisons without ROS or actuator access.

Synthetic pose and synthetic IK-output fixtures test stages SEPARATELY. They
are not a simulation of the factory IK or of the robot. Optional historical
Quest input is replayed through stage 1 only, with its provenance retained.
"""

import argparse
import hashlib
import json
import time
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfiltfilt
from scipy.spatial.transform import Rotation

from arm_smoothing import JointTrajectory, PoseSmoother, load_config

ROOT = Path(__file__).resolve().parents[1]


def smoothstep(x):
    x = np.clip(x, 0, 1)
    return 10 * x**3 - 15 * x**4 + 6 * x**5


def signal(t):
    return (
        smoothstep((t - 2) / 2)
        - 1.7 * smoothstep((t - 6) / 3)
        + 1.2 * smoothstep((t - 11) / 2)
        - 0.5 * smoothstep((t - 15) / 2)
    )


def lag_ms(t, reference, output):
    mask = ((t > 2.2) & (t < 3.8)) | ((t > 6.2) & (t < 8.8)) | ((t > 11.2) & (t < 12.8))
    candidates = np.arange(0, 0.301, 0.001)
    losses = [
        np.mean((output[mask] - np.interp(t[mask] - d, t, reference)) ** 2) for d in candidates
    ]
    return float(candidates[int(np.argmin(losses))] * 1000)


def compare_pose(c, seed):
    rng = np.random.default_rng(seed)
    t = np.arange(0, 19, 1 / 72)
    t += 0.0008 * np.sin(np.arange(len(t)) * 0.7)
    records = {}
    metrics = {}
    for k, side in enumerate(("left", "right")):
        base = np.array([0.35, 0.2 if side == "left" else -0.2, 0.45])
        movement = np.stack(
            [0.12 * signal(t), 0.04 * signal(t) * np.sin(t * 0.5), 0.025 * signal(t)], axis=1
        )
        if k:
            movement[:, 1] *= -1
        ideal_p = base + movement
        noise = 0.001 * np.sin(2 * np.pi * t[:, None] * np.array([14, 17, 20]) + k) + rng.normal(
            0, 0.00035, (len(t), 3)
        )
        raw_p = ideal_p + noise
        ideal_r = np.stack([0.1 * signal(t), 0.15 * signal(t), 0.4 * signal(t)], axis=1)
        raw_r = ideal_r + np.deg2rad(0.2) * np.sin(
            2 * np.pi * t[:, None] * np.array([13, 16, 19]) + k
        )
        raw_q = Rotation.from_rotvec(raw_r).as_quat()
        f = PoseSmoother(c["pose"])
        out = np.array(
            [f.update(np.r_[p, q], float(stamp)) for p, q, stamp in zip(raw_p, raw_q, t)]
        )
        static = (t > 0.5) & (t < 1.8)
        before = float(np.sqrt(np.sum(np.var(raw_p[static], axis=0)))) * 1000
        after = float(np.sqrt(np.sum(np.var(out[static, :3], axis=0)))) * 1000
        angular = (Rotation.from_quat(out[:, 3:]) * Rotation.from_rotvec(ideal_r).inv()).as_rotvec()
        metrics[side] = dict(
            static_position_jitter_mm_before=before,
            static_position_jitter_mm_after=after,
            static_position_reduction_pct=100 * (1 - after / before),
            static_orientation_jitter_deg_before=float(
                np.rad2deg(np.sqrt(np.sum(np.var(raw_r[static], axis=0))))
            ),
            static_orientation_jitter_deg_after=float(
                np.rad2deg(np.sqrt(np.sum(np.var(angular[static], axis=0))))
            ),
            dynamic_position_lag_ms=lag_ms(t, ideal_p[:, 0], out[:, 0]),
            position_rmse_mm_before=float(np.sqrt(np.mean(np.sum((raw_p - ideal_p) ** 2, axis=1))))
            * 1000,
            position_rmse_mm_after=float(
                np.sqrt(np.mean(np.sum((out[:, :3] - ideal_p) ** 2, axis=1)))
            )
            * 1000,
        )
        records[side] = dict(
            t=t, ideal=ideal_p, raw=raw_p, filtered=out[:, :3], raw_q=raw_q, filtered_q=out[:, 3:]
        )
    return records, metrics


def compare_joints(c, seed):
    rng = np.random.default_rng(seed)
    t = np.arange(0, 19, 0.01)
    records = {}
    metrics = {}
    cost = []
    for k, side in enumerate(("left", "right")):
        base = np.array([0, 0, 0, -0.8 if side == "left" else 0.8, 0, 0, 0.0])
        direction = 1 if k == 0 else -1
        weights = np.linspace(1, 0.2, 7) * direction
        ideal = base + 0.25 * signal(t)[:, None] * weights
        raw = (
            ideal
            + (
                0.003 * np.sin(2 * np.pi * t[:, None] * (14 + np.arange(7)))
                + rng.normal(0, 0.0006, ideal.shape)
            )
            * weights
        )
        f = JointTrajectory(c["trajectory"], c["limits"][side])
        f.reset(raw[0], 0.0)
        pos = [raw[0]]
        vel = [np.zeros(7)]
        acc = [np.zeros(7)]
        for target, stamp in zip(raw[1:], t[1:]):
            start = time.perf_counter_ns()
            proposal = f.propose(target, float(stamp))
            f.commit(proposal)
            cost.append((time.perf_counter_ns() - start) / 1e6)
            pos.append(proposal.position)
            vel.append(proposal.velocity)
            acc.append(proposal.acceleration)
        pos, vel, acc = map(np.asarray, (pos, vel, acc))
        raw_v = np.gradient(raw, t, axis=0)
        raw_a = np.gradient(raw_v, t, axis=0)
        static = (t > 0.5) & (t < 1.8)
        moving = ((t > 2.2) & (t < 3.8)) | ((t > 6.2) & (t < 8.8)) | ((t > 11.2) & (t < 12.8))
        before = float(np.std(raw[static, 0]))
        after = float(np.std(pos[static, 0]))
        metrics[side] = dict(
            static_joint1_jitter_rad_before=before,
            static_joint1_jitter_rad_after=after,
            static_joint1_reduction_pct=100 * (1 - after / before),
            dynamic_joint1_lag_ms=lag_ms(t, ideal[:, 0], pos[:, 0]),
            peak_command_velocity_rad_s=float(abs(vel).max()),
            peak_command_acceleration_rad_s2=float(abs(acc).max()),
            peak_interval_average_jerk_rad_s3=float(
                abs(np.diff(acc, axis=0) / np.diff(t)[:, None]).max()
            ),
            synthetic_target_peak_fd_acceleration_rad_s2=float(abs(raw_a).max()),
            moving_joint1_acceleration_rms_before=float(np.sqrt(np.mean(raw_a[moving, 0] ** 2))),
            moving_joint1_acceleration_rms_after=float(np.sqrt(np.mean(acc[moving, 0] ** 2))),
            joint1_rmse_rad_before=float(np.sqrt(np.mean((raw[:, 0] - ideal[:, 0]) ** 2))),
            joint1_rmse_rad_after=float(np.sqrt(np.mean((pos[:, 0] - ideal[:, 0]) ** 2))),
        )
        records[side] = dict(
            t=t,
            ideal=ideal,
            raw=raw,
            filtered=pos,
            velocity=vel,
            acceleration=acc,
            raw_v=raw_v,
            raw_a=raw_a,
        )
    metrics["calculation_ms_per_arm"] = dict(
        median=float(np.median(cost)), p95=float(np.percentile(cost, 95)), maximum=float(max(cost))
    )
    return records, metrics


def historical_pose(c, path):
    """Longest held, tracked segment per side. No held/idle segments are stitched."""
    segments = {s: [] for s in ("left", "right")}
    current = {s: [] for s in segments}
    with path.open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if row.get("event") != "frame":
                continue
            sample = row.get("input", {})
            t = row["host_mono_ns"] / 1e9
            for side, key in (("left", "left"), ("right", "hand")):
                h = sample.get(key)
                valid = (
                    sample.get("pTracked")
                    and h
                    and h.get("tracked")
                    and not h.get("emulated")
                    and h.get("squeeze", 0) > 0.8
                )
                if not valid or (current[side] and not 0 < t - current[side][-1][0] <= 0.1):
                    if current[side]:
                        segments[side].append(current[side])
                        current[side] = []
                if valid:
                    current[side].append((t, np.array(h["p"]), np.array(h["q"])))
    for side in segments:
        if current[side]:
            segments[side].append(current[side])
    records = {}
    summary = {}
    for side, groups in segments.items():
        if not groups:
            continue
        group = max(groups, key=lambda g: g[-1][0] - g[0][0])
        if len(group) < 20 or group[-1][0] - group[0][0] < 1.5:
            continue
        t = np.array([r[0] - group[0][0] for r in group])
        origin = group[0][1]
        rotation = Rotation.from_quat(group[0][2])
        # Fixed robot-axis convention, identity workspace heading, factory scale 1.3.
        basis = np.array([[0, 0, -1], [-1, 0, 0], [0, 1, 0.0]])
        raw = np.array([1.3 * basis @ (r[1] - origin) for r in group])
        relative = Rotation.from_quat([r[2] for r in group]) * rotation.inv()
        rot = Rotation.from_matrix(basis)
        qs = (rot * relative * rot.inv()).as_quat()
        f = PoseSmoother(c["pose"])
        out = np.array([f.update(np.r_[p, q], float(stamp)) for p, q, stamp in zip(raw, qs, t)])[
            :, :3
        ]
        grid = np.arange(t[0], t[-1], 0.01)
        before = np.stack([np.interp(grid, t, raw[:, a]) for a in range(3)], axis=1)
        after = np.stack([np.interp(grid, t, out[:, a]) for a in range(3)], axis=1)
        sos = butter(3, 8, fs=100, btype="highpass", output="sos")
        # Trim both ends to reduce zero-phase filter edge artifacts.
        trim = slice(50, -50)

        def hf(x):
            return (
                float(np.sqrt(np.mean(np.sum(sosfiltfilt(sos, x, axis=0)[trim] ** 2, axis=1))))
                * 1000
            )

        b, a = hf(before), hf(after)
        summary[side] = dict(
            samples=len(t),
            duration_s=float(t[-1]),
            high_frequency_position_rms_mm_before=b,
            high_frequency_position_rms_mm_after=a,
            high_frequency_reduction_pct=100 * (1 - a / b) if b else None,
        )
        records[side] = dict(t=t, raw=raw, filtered=out)
    return records, summary


def plot_all(folder, poses, joints, history):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "font.family": ["Microsoft YaHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
            "svg.fonttype": "none",
            "font.size": 10,
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )
    before = "#d66a42"
    after = "#167d9a"
    ideal = "#6b7280"

    def save(fig, name):
        fig.savefig(folder / (name + ".png"), dpi=170)
        fig.savefig(folder / (name + ".svg"))
        plt.close(fig)

    fig, axs = plt.subplots(3, 2, figsize=(12, 9), layout="constrained")
    for col, side in enumerate(("left", "right")):
        r = poses[side]
        t = r["t"]
        title = "左臂" if side == "left" else "右臂"
        for row in range(3):
            ax = axs[row, col]
            if row == 0:
                ax.plot(t, r["raw"][:, 0] * 1000, color=before, lw=0.8, label="处理前")
                ax.plot(t, r["filtered"][:, 0] * 1000, color=after, lw=1.5, label="处理后")
                ax.plot(t, r["ideal"][:, 0] * 1000, color=ideal, ls="--", lw=0.9, label="无噪参考")
                ax.set_title(title + " · X 坐标跟随")
                ax.set_ylabel("X / mm")
                ax.legend(ncol=3, fontsize=8)
            elif row == 1:
                mask = (t > 0.5) & (t < 1.8)
                ax.plot(t[mask], (r["raw"] - r["ideal"])[mask, 0] * 1000, color=before, lw=0.8)
                ax.plot(t[mask], (r["filtered"] - r["ideal"])[mask, 0] * 1000, color=after, lw=1.5)
                ax.set_title(title + " · 静止段放大")
                ax.set_ylabel("X 误差 / mm")
                ax.set_ylim(-1.9, 1.9)
            else:
                ax.plot(r["raw"][:, 0] * 1000, r["raw"][:, 1] * 1000, color=before, lw=0.8)
                ax.plot(r["filtered"][:, 0] * 1000, r["filtered"][:, 1] * 1000, color=after, lw=1.2)
                ax.plot(
                    r["ideal"][:, 0] * 1000, r["ideal"][:, 1] * 1000, color=ideal, ls="--", lw=0.9
                )
                ax.set_title(title + " · XY 路径")
                ax.set_xlabel("X / mm")
                ax.set_ylabel("Y / mm")
            if row < 2:
                ax.set_xlabel("时间 / s")
            ax.grid(alpha=0.18)
    fig.suptitle(
        "阶段 1：末端位姿去抖对比\n同一合成输入回放 · 72 Hz · 不含原厂 IK 与硬件响应", fontsize=15
    )
    save(fig, "pose-comparison")
    fig, axs = plt.subplots(3, 2, figsize=(12, 9), layout="constrained")
    for col, side in enumerate(("left", "right")):
        r = joints[side]
        t = r["t"]
        title = "左臂" if side == "left" else "右臂"
        for row, (old, new, label) in enumerate(
            (
                ("raw", "filtered", "关节位置 / rad"),
                ("raw_v", "velocity", "关节速度 / rad/s"),
                ("raw_a", "acceleration", "关节加速度 / rad/s²"),
            )
        ):
            ax = axs[row, col]
            ax.plot(t, r[old][:, 0], color=before, lw=0.7, label="处理前目标（导数为数值差分）")
            ax.plot(t, r[new][:, 0], color=after, lw=1.2, label="处理后轨迹")
            if row == 0:
                ax.plot(t, r["ideal"][:, 0], color=ideal, ls="--", lw=0.8, label="无噪参考")
            ax.set_title(title + " · 关节 1")
            ax.set_xlabel("时间 / s")
            ax.set_ylabel(label)
            ax.grid(alpha=0.18)
            if row == 0:
                ax.legend(fontsize=8)
            if row == 2:
                ax.axhline(8, color=ideal, ls=":", lw=0.8)
                ax.axhline(-8, color=ideal, ls=":", lw=0.8)
    fig.suptitle(
        "阶段 2：关节连续轨迹对比\n独立合成关节目标 · 100 Hz · 非原厂 IK 输出／非实机测量",
        fontsize=15,
    )
    save(fig, "joint-comparison")
    if history:
        fig, axs = plt.subplots(
            3, len(history), figsize=(12, 8), squeeze=False, layout="constrained"
        )
        for col, (side, r) in enumerate(history.items()):
            for axis in range(3):
                ax = axs[axis, col]
                ax.plot(
                    r["t"], r["raw"][:, axis] * 1000, color=before, lw=0.8, label="历史输入转换后"
                )
                ax.plot(
                    r["t"], r["filtered"][:, axis] * 1000, color=after, lw=1.3, label="新增滤波后"
                )
                ax.set_title(("左手" if side == "left" else "右手") + " · " + "XYZ"[axis])
                ax.set_xlabel("该侧片段时间 / s")
                ax.set_ylabel("相对位置 / mm")
                ax.grid(alpha=0.18)
                if axis == 0:
                    ax.legend(fontsize=8)
        fig.suptitle(
            "历史 Quest 输入回放：三轴坐标对比\n各侧最长连续握持片段；仅阶段 1，非本轮实体双臂测量",
            fontsize=15,
        )
        save(fig, "recorded-input-comparison")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=ROOT / "local/arm-smoothing")
    p.add_argument("--recording", type=Path)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    c = load_config()
    seed = args.seed
    poses, pm = compare_pose(c, seed)
    joints, jm = compare_joints(c, seed)
    history, hm = historical_pose(c, args.recording) if args.recording else ({}, {})
    plot_all(args.out, poses, joints, history)
    arrays = {
        f"{kind}_{side}_{key}": value
        for kind, group in (("pose", poses), ("joint", joints), ("history", history))
        for side, record in group.items()
        for key, value in record.items()
    }
    np.savez_compressed(args.out / "samples.npz", **arrays)
    report = dict(
        evidence="offline stage-isolated tests; no factory IK or physical robot measurement",
        seed=seed,
        protocol=dict(
            pose_input_hz=72,
            joint_output_hz=100,
            duration_s=19,
            static_interval_s=[0.5, 1.8],
            lag_search_ms=[0, 300],
            lag_resolution_ms=1,
            historical_heading="identity; robot axes and 1.3 scale only; separate longest held segments",
            historical_highpass="3rd-order Butterworth, 8 Hz, resampled to 100 Hz; 0.5 s trimmed at each end",
            historical_metric_note="High-frequency variation includes intentional motion; no ground truth available",
        ),
        config=c,
        pose=pm,
        joint=jm,
        historical_input=hm,
        historical_source=(
            dict(
                path=str(args.recording.resolve()),
                sha256=hashlib.sha256(args.recording.read_bytes()).hexdigest(),
            )
            if args.recording
            else None
        ),
        source_sha256={
            name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in (
                "arm_smoothing.py",
                "quest_vr_control.py",
                "configs/arm_smoothing.json",
                "verification/check_arm_smoothing.py",
            )
        },
    )
    (args.out / "metrics.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(dict(pose=pm, joint=jm, historical_input=hm), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
