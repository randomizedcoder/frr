"""Run BGP benchmark labs interleaved and compare them (plan doc §4.4).

    bench-bgp --scenario v4-1m-packed-1attr --dut frr-base,frr-cand --repeat 5 \\
        -- --override-input frr-bench-cand 'git+file:///path/to/frr?ref=perf/x'

Builds each DUT's lab with `nix build FLAKE#bench-bgp-<scenario>-<dut>`
(arguments after `--` go to nix build), then runs them interleaved
(A B A B ...), one fresh boot per run, into OUT/<label>-<rep>/. A DUT named
twice gets the label <dut>#2, so `--dut frr-base,frr-base` is an A/A run.
Every result.json gains its label, then compare.py prints the table and
OUT/report.txt keeps it. The first DUT is the base.

    bench-noise --scenario v4-1m-packed-1attr --cpus 0-7

is `bench-bgp --noise 0.05`: an A/A run of frr-base (unless --dut says
otherwise) that prints the spread of every metric over all runs and gates
the scenario's row metrics on it (compare.noise_report).

Exit 0 when every run passed (and the noise gate, if asked for), 1
otherwise, 2 on bad arguments.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import compare

DUTS = ("frr-base", "frr-cand", "bird2", "bird3")


class UsageError(ValueError):
    pass


def labels(duts):
    """frr-base,frr-base -> [(frr-base, frr-base), (frr-base#2, frr-base)]."""
    seen = {}
    out = []
    for dut in duts:
        if dut not in DUTS:
            raise UsageError(f"unknown DUT {dut!r} (known: {', '.join(DUTS)})")
        seen[dut] = seen.get(dut, 0) + 1
        out.append((dut if seen[dut] == 1 else f"{dut}#{seen[dut]}", dut))
    return out


def schedule(duts, repeat):
    """Interleaved runs: [(rep, label, dut)], every DUT once per round."""
    if repeat < 1:
        raise UsageError("--repeat must be >= 1")
    if not duts:
        raise UsageError("--dut needs at least one DUT")
    pairs = labels(duts)
    return [(rep, label, dut) for rep in range(1, repeat + 1) for label, dut in pairs]


def build(flake, scenario, dut, nix_args):
    attr = f"{flake}#bench-bgp-{scenario}-{dut}"
    out = subprocess.run(
        ["nix", "build", "--no-link", "--print-out-paths", attr, *nix_args],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return out.stdout.strip().splitlines()[-1]


def run_lab(runner, scenario, dut, output, args):
    command = [
        f"{runner}/bin/test-bench-bgp-{scenario}-{dut}",
        "--accel",
        args.accel,
        "--timeout",
        str(args.timeout),
        "--output",
        str(output),
    ]
    if args.cpus:
        command += ["--cpus", args.cpus]
    if args.load_guard:
        command.append("--load-guard")
    if args.force:
        command.append("--force")
    env = {**os.environ, "BENCH_PERF": "1" if args.perf else "0"}
    return subprocess.run(command, env=env, check=False).returncode


def label_result(output, label):
    path = Path(output) / "result.json"
    if not path.exists():
        return False
    data = json.loads(path.read_text())
    data["label"] = label
    path.write_text(json.dumps(data, indent=2) + "\n")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--scenarios", required=True, help="JSON {scenario: {rows}} (set by the app)")
    ap.add_argument("--scenario", required=True)
    ap.add_argument("--dut", help="comma list, first is the base")
    ap.add_argument("--noise", type=float, metavar="GATE", help="A/A run: gate on the spread")
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--perf", action="store_true", help="perf record the DUT's BGP daemon")
    ap.add_argument("--cpus", help="pin every guest to these host CPUs")
    ap.add_argument("--load-guard", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--accel", default="kvm", choices=["kvm", "tcg", "auto"])
    ap.add_argument("--timeout", type=int, default=3600, help="seconds per run")
    ap.add_argument("--flake", default=".")
    ap.add_argument("--out", type=Path)
    argv = sys.argv[1:] if argv is None else argv
    nix_args = []
    if "--" in argv:
        split = argv.index("--")
        argv, nix_args = argv[:split], argv[split + 1 :]
    args = ap.parse_args(argv)
    scenarios = json.loads(Path(args.scenarios).read_text())
    if args.dut is None:
        if args.noise is None:
            ap.error("--dut is required")
        args.dut = "frr-base,frr-base"
    try:
        if args.scenario not in scenarios:
            raise UsageError(f"unknown scenario {args.scenario!r} (known: {', '.join(scenarios)})")
        runs = schedule(args.dut.split(","), args.repeat)
    except UsageError as error:
        ap.error(str(error))
    out = args.out
    if out is None:
        base = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        out = base / "frr-bench" / time.strftime("%Y%m%dT%H%M%S")
    out.mkdir(parents=True, exist_ok=False)

    runners = {}
    for _rep, _label, dut in runs:
        if dut not in runners:
            print(f"bench-bgp: building {args.scenario} / {dut}", flush=True)
            runners[dut] = build(args.flake, args.scenario, dut, nix_args)

    failed = []
    for rep, label, dut in runs:
        output = out / f"{label.replace('#', '-')}-{rep}"
        print(f"bench-bgp: run {rep}/{args.repeat} {label} -> {output}", flush=True)
        code = run_lab(runners[dut], args.scenario, dut, output, args)
        if code or not label_result(output, label):
            failed.append(f"{label}-{rep}")

    rows = scenarios[args.scenario]["rows"]
    base = labels(args.dut.split(","))[0][0]
    table = compare.report(out, rows, base=base)
    quiet = True
    if args.noise is not None:
        noise, quiet = compare.noise_report(out, rows, args.noise)
        table += f"\n\n{noise}\nnoise gate: {'PASS' if quiet else 'FAIL'}"
    (out / "report.txt").write_text(table + "\n")
    print(table)
    if failed:
        print(f"bench-bgp: failed runs: {', '.join(failed)}", flush=True)
    print(f"bench-bgp: results in {out}", flush=True)
    return 1 if failed or not quiet else 0


if __name__ == "__main__":
    sys.exit(main())
