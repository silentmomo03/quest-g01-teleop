"""Compare recorded final joint targets to measured motion, not end-to-end lag.

Only fresh, sufficiently long active segments are fitted. Separate motions and
different feedback transports are observational comparisons, not a controlled A/B.
"""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np


def stats(values):
    a = np.asarray(values, dtype=float)
    a = a[np.isfinite(a)]
    return (
        None
        if not len(a)
        else dict(
            n=len(a), median=float(np.median(a)), p95=float(np.percentile(a, 95)), max=float(max(a))
        )
    )


def active(row, side):
    if not row.get("input", {}).get("pTracked"):
        return False
    if row.get("controls", {}).get("resetting"):
        return False
    if side in ("left", "right") and any(
        row.get("timing", {}).get("smoothing", {}).get("faults", {}).values()
    ):
        return False
    vr = (row.get("vr_data") or {}).get("vr_controller_states", [])
    if len(vr) < 2:
        return False
    right = vr[1]
    if side in ("left", "right"):
        hand = vr[side == "right"]
        return hand["hand_trig"] > 0.8 and not (side == "right" and hand.get("key_two"))
    if side == "head":
        return max(abs(right.get("axis_x", 0)), abs(right.get("axis_y", 0))) > 0.05
    return bool(right.get("key_two"))


def segments(rows, side):
    result = []
    current = []
    for row in rows:
        good = active(row, side)
        if current and (not good or row["time_ns"] - current[-1]["time_ns"] > 100_000_000):
            result.append(current)
            current = []
        if good:
            current.append(row)
    if current:
        result.append(current)
    return result


def channel(rows, kind, side, origin):
    samples = {}
    for row in rows:
        item = row.get(kind, {}).get(side)
        if item:
            samples[item["stamp_ns"]] = item["value"]
    keys = sorted(samples)
    return np.array([(k - origin) / 1e9 for k in keys]), np.array([samples[k] for k in keys])


def fit_axis(ct, cq, at, aq, start, end, max_delay=1.0):
    grid = np.arange(start + 0.05, end, 0.01)
    if len(grid) < 50:
        return None
    ci = np.searchsorted(ct, grid, side="right") - 1
    valid = (ci >= 0) & (ci < len(ct))
    ci = np.clip(ci, 0, len(ct) - 1)
    valid &= grid - ct[ci] <= 0.08
    desired = cq[ci]
    span = float(np.ptp(desired))
    if span < 0.03:
        return None
    candidates = np.arange(0, max_delay + 0.001, 0.005)
    errors = []
    corr = []
    coverage = []
    for delay in candidates:
        shifted = grid + delay
        ai = np.searchsorted(at, shifted, side="right") - 1
        mask = valid & (ai >= 0) & (ai < len(at) - 1)
        ai = np.clip(ai, 0, len(at) - 2)
        mask &= at[ai + 1] - at[ai] <= 0.08
        coverage.append(float(np.mean(mask)))
        if mask.sum() < 50 or np.mean(mask) < 0.9:
            errors.append(float("inf"))
            corr.append(0.0)
            continue
        measured = np.interp(shifted[mask], at, aq)
        target = desired[mask]
        errors.append(float(np.mean((target - measured) ** 2)))
        corr.append(
            float(np.corrcoef(target, measured)[0, 1])
            if np.std(measured) > 1e-6 and np.std(target) > 1e-6
            else 0.0
        )
    best = int(np.argmin(errors))
    if not np.isfinite(errors[best]):
        return None
    return dict(
        delay_ms=float(candidates[best] * 1000),
        rmse=float(errors[best] ** 0.5),
        zero_delay_rmse=float(errors[0] ** 0.5) if np.isfinite(errors[0]) else None,
        target_span=span,
        correlation=corr[best],
        coverage=coverage[best],
        at_search_limit=best == len(candidates) - 1,
        accepted=bool(
            best < len(candidates) - 1 and corr[best] > 0.8 and errors[best] ** 0.5 / span < 0.2
        ),
    )


def read_rows(path):
    """Accept native session.jsonl, flattened analysis rows and gzip variants."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            result = row.get("result") or {}
            if "factory_route" in result:
                row.update(result["factory_route"])
                row["vr_data"] = result.get("vr_data")
            if "time_ns" in row:
                yield row


def analyze(path):
    rows = list(read_rows(path))
    if not rows or not any("input" in row for row in rows):
        raise ValueError(f"{path} does not contain any teleoperation frames")
    origin = rows[0]["time_ns"]
    timing = {r.get("timing", {}).get("stamp_ns"): r.get("timing", {}) for r in rows}
    faults = []
    current = None
    for row in rows:
        key = tuple(
            (s, v)
            for s, v in row.get("timing", {}).get("smoothing", {}).get("faults", {}).items()
            if v
        )
        if current and key != current["key"]:
            current["end_s"] = (row["time_ns"] - origin) / 1e9
            current["duration_s"] = current["end_s"] - current["start_s"]
            current.pop("key")
            faults.append(current)
            current = None
        if key and current is None:
            current = dict(key=key, start_s=(row["time_ns"] - origin) / 1e9, reasons=dict(key))
    if current:
        current["end_s"] = (rows[-1]["time_ns"] - origin) / 1e9
        current["duration_s"] = current["end_s"] - current["start_s"]
        current.pop("key")
        faults.append(current)
    report = dict(
        frames=len(rows),
        duration_s=(rows[-1]["time_ns"] - origin) / 1e9,
        motion_fault_intervals=faults,
        motion_fault_seconds=sum(x["duration_s"] for x in faults),
        input_delay_ms=stats(
            [r["input_delay_ms"] for r in timing.values() if r.get("input_delay_ms") is not None]
        ),
        solve_ms=stats([r["solve_ms"] for r in timing.values() if r.get("solve_ms") is not None]),
        feedback_source=rows[-1].get("feedback_source"),
        sides={},
    )
    curves = {}
    for side in ("left", "right", "head", "waist"):
        ct, cq = channel(rows, "commands", side, origin)
        at, aq = channel(rows, "actual", side, origin)
        groups = segments(rows, side)
        result = dict(
            nonfault_active_seconds=sum((g[-1]["time_ns"] - g[0]["time_ns"]) / 1e9 for g in groups),
            command_samples=len(ct),
            actual_samples=len(at),
            segments=[],
        )
        result["feedback_age_ms"] = stats(
            [r["actual"][side]["age_ms"] for g in groups for r in g if side in r.get("actual", {})]
        )
        for group in groups:
            start = (group[0]["time_ns"] - origin) / 1e9
            end = (group[-1]["time_ns"] - origin) / 1e9
            entry = dict(start_s=start, end_s=end, duration_s=end - start)
            ages = [r["actual"][side]["age_ms"] for r in group if side in r.get("actual", {})]
            entry["fresh_fraction"] = sum(0 <= a <= 100 for a in ages) / len(group)
            if end - start < 0.8:
                entry["excluded"] = "active segment shorter than 0.8 s"
            elif len(ct) < 20 or len(at) < 20:
                entry["excluded"] = "missing command or actual samples"
            elif cq.ndim != 2 or aq.ndim != 2 or cq.shape[1] != aq.shape[1]:
                entry["excluded"] = "incompatible command and feedback dimensions"
            elif entry["fresh_fraction"] < 0.9:
                entry["excluded"] = "feedback age exceeds 100 ms in more than 10% of frames"
            else:
                dims = cq.shape[1]
                fits = []
                selected = (ct >= start) & (ct <= end)
                if selected.sum() < 20:
                    entry["excluded"] = "too few command samples in active segment"
                else:
                    spans = np.ptp(cq[selected], axis=0)
                    for axis in range(dims):
                        if spans[axis] < max(0.03, 0.25 * max(spans)):
                            continue
                        fit = fit_axis(ct, cq[:, axis], at, aq[:, axis], start, end)
                        if fit:
                            fits.append(dict(axis=axis + 1, **fit))
                    entry["axis_fits"] = fits
                    accepted = [f["delay_ms"] for f in fits if f["accepted"]]
                    if accepted:
                        entry["median_delay_ms"] = float(np.median(accepted))
                    else:
                        entry["excluded"] = "insufficient motion, gaps, or poor shifted-curve fit"
            result["segments"].append(entry)
        values = [r["median_delay_ms"] for r in result["segments"] if "median_delay_ms" in r]
        result["accepted_segment_delay_ms"] = stats(values)
        report["sides"][side] = result
        if len(ct) and len(at) and cq.ndim == aq.ndim == 2 and cq.shape[1] == aq.shape[1]:
            curves[side] = (ct, cq, at, aq)
    return report, curves


def plot_comparison(folder, sessions, curves, paths, side):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(
        len(sessions), 2, figsize=(14, 3.8 * len(sessions)), layout="constrained", squeeze=False
    )
    for (name, session), (joint, hand_plot) in zip(sessions.items(), axes):
        title = f"{name} / {side} arm"
        if side in curves[name]:
            ct, cq, at, aq = curves[name][side]
            fits = [
                fit
                for segment in session["sides"][side]["segments"]
                for fit in segment.get("axis_fits", [])
                if fit["accepted"]
            ]
            # Use the same axis for a session's full trace, including any faults.
            if fits:
                axis = max(fits, key=lambda fit: fit["target_span"])["axis"] - 1
                delay = np.median([fit["delay_ms"] for fit in fits if fit["axis"] == axis + 1])
                title += f" / joint {axis + 1} / median {delay:.0f} ms"
            else:
                axis = int(np.argmax(np.ptp(cq, axis=0)))
                title += f" / joint {axis + 1} / no reliable fit"
            joint.step(ct, cq[:, axis], where="post", label="Published target", color="#c56a37")
            joint.plot(at, aq[:, axis], label="Measured", color="#167d9a")
            joint.legend()
        else:
            joint.text(
                0.5,
                0.5,
                "No matching command and feedback pairs",
                ha="center",
                transform=joint.transAxes,
            )
        joint.set_title(title)
        joint.set_ylabel("Joint position (rad)")
        times, points = [], []
        origin = None
        for row in read_rows(paths[name]):
            if origin is None:
                origin = row["time_ns"]
            vr = (row.get("vr_data") or {}).get("vr_controller_states", [])
            if len(vr) < 2:
                continue
            point = vr[int(side == "right")].get("position")
            if point:
                times.append((row["time_ns"] - origin) / 1e9)
                points.append([point[key] * 1000 for key in "xyz"])
        hand_plot.set_title(f"{side.capitalize()} controller displacement in VR coordinates")
        hand_plot.set_ylabel("Position (mm)")
        if points:
            for key, values in zip("XYZ", zip(*points)):
                hand_plot.plot(times, values, label=key)
            hand_plot.legend(ncol=3)
        else:
            hand_plot.text(
                0.5, 0.5, "No controller positions", ha="center", transform=hand_plot.transAxes
            )
        for ax in (joint, hand_plot):
            for event in session["motion_fault_intervals"]:
                ax.axvspan(event["start_s"], event["end_s"], color="#d25555", alpha=0.15)
            ax.set_xlim(0, max(0.01, session["duration_s"]))
            ax.set_xlabel("Session time (s)")
            ax.grid(alpha=0.2)
    fig.suptitle(
        "Published target to measured position · red bands indicate reported motion faults"
    )
    for suffix in ("png", "svg"):
        fig.savefig(folder / ("actual-latency-comparison." + suffix), dpi=165)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", nargs="+", type=Path, help="Session logs (.jsonl or .jsonl.gz)")
    parser.add_argument("--out", required=True, type=Path, help="New output directory")
    parser.add_argument("--plot", action="store_true")
    parser.add_argument("--side", choices=("left", "right"), default="right", help="Arm to plot")
    args = parser.parse_args()
    report = {
        "scope": "Published target to measured joint position. Excludes upstream processing.",
        "protocol": dict(
            max_feedback_age_ms=100,
            max_interpolation_gap_ms=80,
            min_segment_s=0.8,
            max_delay_ms=1000,
            delay_step_ms=5,
            sampling_step_ms=10,
            excluded_states="resetting and motion faults",
            warning="Operator motion and feedback transports can differ across sessions.",
        ),
        "sessions": {},
    }
    curves, paths = {}, {}
    for index, path in enumerate(args.sessions, start=1):
        name = f"{index}. {path.name}"
        paths[name] = path
        session, curves[name] = analyze(path)
        report["sessions"][name] = session
        print(name, "input", session["input_delay_ms"], "solve", session["solve_ms"])
        for side, stats_by_side in session["sides"].items():
            print(
                side,
                "nonfault_active_s",
                round(stats_by_side["nonfault_active_seconds"], 2),
                "feedback",
                stats_by_side["feedback_age_ms"],
                "lag",
                stats_by_side["accepted_segment_delay_ms"],
            )
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    if args.plot:
        plot_comparison(args.out, report["sessions"], curves, paths, args.side)


if __name__ == "__main__":
    main()
