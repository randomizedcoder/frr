"""Compare benchmark runs of a candidate against a base and give verdicts.

A row (from scenarios.nix) names a metric, a kind and a bound:

    gain       PASS if median(cand) / median(base) <= bound, and the change
               is bigger than the noise floor
    noregress  PASS if the ratio <= bound
    ref        reference DUT (BIRD): RECORDED, never a verdict
    info       RECORDED with the ratio, never a verdict (metrics no row names)

Fewer runs than the row asks for on either side is INCOMPLETE, never PASS.

With --noise GATE the runs are an A/A set (the same DUT under two labels)
and the question is whether the bench is quiet enough to use: see
noise_report().
"""

import argparse
import json
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Verdict:
    status: str  # PASS | FAIL | INCOMPLETE | RECORDED
    ratio: float = None
    noise: float = None
    note: str = ""

    def __str__(self):
        parts = [self.status]
        if self.ratio is not None:
            parts.append(f"{self.ratio:.3f}x")
        if self.noise is not None:
            parts.append(f"noise {self.noise:.1%}")
        if self.note:
            parts.append(self.note)
        return " ".join(parts)


def median(values):
    return statistics.median(values)


def spread(values):
    """Noise of one side: (max - min) / median."""
    if len(values) < 2:
        return 0.0
    return (max(values) - min(values)) / median(values)


def verdict(base, cand, row, noise):
    """base, cand: lists of metric values; row: {kind, bound, reps}."""
    kind = row.get("kind", "noregress")
    if kind == "ref":
        return Verdict("RECORDED", note="reference DUT")
    if kind == "info":
        ratio = median(cand) / median(base) if base and cand and median(base) else None
        return Verdict("RECORDED", ratio, noise)
    reps = row.get("reps", 5)
    if len(base) < reps or len(cand) < reps:
        return Verdict(
            "INCOMPLETE", noise=noise, note=f"{len(base)}/{reps} base, {len(cand)}/{reps} cand runs"
        )
    ratio = median(cand) / median(base)
    bound = row["bound"]
    within_noise = abs(1 - ratio) <= noise
    if kind == "gain":
        if ratio <= bound and not within_noise:
            return Verdict("PASS", ratio, noise)
        return Verdict("FAIL", ratio, noise, "within noise" if within_noise else f"bound {bound}")
    if kind == "noregress":
        if ratio <= bound:
            return Verdict("PASS", ratio, noise)
        return Verdict("FAIL", ratio, noise, f"bound {bound}")
    raise ValueError(f"unknown row kind {kind!r}")


# Metrics of result.json shown even when no row names them (kind "info").
METRICS = (
    "cpu_s",
    "t_locrib",
    "t_fib",
    "t_sink",
    "updates_out",
    "churn_t",
    "withdraw_t",
    "peak_rss_bgpd",
    "peak_rss_zebra",
)


def load_results(directory):
    """{label: [result.json dicts]} from <dir>/*/result.json; label defaults to dut."""
    runs = {}
    for path in sorted(Path(directory).glob("*/result.json")):
        data = json.loads(path.read_text())
        runs.setdefault(data.get("label", data["dut"]), []).append(data)
    return runs


def report(directory, rows, base="frr-base"):
    runs = load_results(directory)
    named = {row["metric"] for row in rows}
    rows = list(rows) + [{"metric": m, "kind": "info"} for m in METRICS if m not in named]
    head = (
        f"{'metric':<14} {'dut':<11} {'n':>2} {'median':>12} {'min':>12} {'max':>12} {'spread':>7}"
    )
    lines = [head + "  verdict"]
    base_runs = runs.get(base, [])
    for row in rows:
        metric = row["metric"]
        base_vals = [r[metric] for r in base_runs if r.get(metric) is not None]
        noise = row.get("noise", spread(base_vals))
        for dut, results in runs.items():
            vals = [r[metric] for r in results if r.get(metric) is not None]
            if not vals:
                continue
            if dut == base:
                v = ""
            else:
                kind = row.get("kind", "noregress")
                if dut.startswith("bird") and kind != "info":
                    kind = "ref"
                v = str(verdict(base_vals, vals, {**row, "kind": kind}, noise))
            stats = f"{median(vals):>12.3f} {min(vals):>12.3f} {max(vals):>12.3f}"
            lines.append(f"{metric:<14} {dut:<11} {len(vals):>2} {stats} {spread(vals):>7.1%}  {v}")
    return "\n".join(lines)


def noise_verdict(values, gate, gated):
    """One metric of an A/A set: is the spread of all runs within the gate?"""
    if not gated:
        return "RECORDED"
    if len(values) < 2:
        return "INCOMPLETE"
    return "PASS" if spread(values) <= gate else "FAIL"


def noise_report(directory, rows, gate):
    """(table, ok) for an A/A set: every run of every label is one sample.

    A metric a row names is gated: PASS when (max - min) / median over all
    runs is <= gate (inclusive). The other metrics are RECORDED. ok is
    False when a gated metric is FAIL or INCOMPLETE, or nothing is gated.
    """
    results = [r for label_runs in load_results(directory).values() for r in label_runs]
    named = [row["metric"] for row in rows]
    metrics = list(dict.fromkeys(named + [m for m in METRICS if m not in named]))
    head = f"{'metric':<14} {'n':>2} {'median':>12} {'min':>12} {'max':>12} {'spread':>7}"
    lines = [head + f"  gate {gate:.1%}"]
    statuses = []
    for metric in metrics:
        vals = [r[metric] for r in results if r.get(metric) is not None]
        if not vals and metric not in named:
            continue
        status = noise_verdict(vals, gate, metric in named)
        if metric in named:
            statuses.append(status)
        if vals:
            stats = f"{median(vals):>12.3f} {min(vals):>12.3f} {max(vals):>12.3f}"
            lines.append(f"{metric:<14} {len(vals):>2} {stats} {spread(vals):>7.1%}  {status}")
        else:
            lines.append(f"{metric:<14} {0:>2} {'-':>12} {'-':>12} {'-':>12} {'-':>7}  {status}")
    if not statuses:
        lines.append("no gated metric: the scenario has no rows")
    return "\n".join(lines), bool(statuses) and all(s == "PASS" for s in statuses)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("directory")
    ap.add_argument("--rows", required=True, help="JSON list of rows")
    ap.add_argument("--noise", type=float, metavar="GATE", help="A/A set: gate on the spread")
    args = ap.parse_args(argv)
    rows = json.loads(Path(args.rows).read_text())
    if args.noise is not None:
        table, ok = noise_report(args.directory, rows, args.noise)
        print(table)
        return 0 if ok else 1
    print(report(args.directory, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
