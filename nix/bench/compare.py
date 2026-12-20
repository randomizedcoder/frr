"""Compare benchmark runs of a candidate against a base and give verdicts.

A row (from scenarios.nix) names a metric, a kind and a bound:

    gain       PASS if median(cand) / median(base) <= bound, and the change
               is bigger than the noise floor
    noregress  PASS if the ratio <= bound
    ref        reference DUT (BIRD): RECORDED, never a verdict

Fewer runs than the row asks for on either side is INCOMPLETE, never PASS.
"""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import statistics
import sys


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


def load_results(directory):
    """{dut: [result.json dicts]} from <dir>/<dut>-<rep>/result.json."""
    runs = {}
    for path in sorted(Path(directory).glob("*/result.json")):
        data = json.loads(path.read_text())
        runs.setdefault(data["dut"], []).append(data)
    return runs


def report(directory, rows, base="frr-base"):
    runs = load_results(directory)
    lines = [f"{'metric':<12} {'dut':<10} {'median':>12} {'min':>12} {'max':>12}  verdict"]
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
                kind = "ref" if dut.startswith("bird") else row.get("kind", "noregress")
                v = str(verdict(base_vals, vals, {**row, "kind": kind}, noise))
            stats = f"{median(vals):>12.3f} {min(vals):>12.3f} {max(vals):>12.3f}"
            lines.append(f"{metric:<12} {dut:<10} {stats}  {v}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("directory")
    ap.add_argument("--rows", required=True, help="JSON list of rows")
    args = ap.parse_args(argv)
    print(report(args.directory, json.loads(Path(args.rows).read_text())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
