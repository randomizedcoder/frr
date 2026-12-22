"""Layer B: run the equivalence lab for two DUTs and compare them row by row.

    bench-equiv --dut frr-base,frr-cand \\
        -- --override-input frr-bench-cand 'git+file:///path/to/frr?ref=perf/x'

Builds FLAKE#bench-equiv-<dut> for each DUT (arguments after `--` go to
nix build), runs each once into OUT/<label>/, then compares the two
equiv.json files. A row is PASS when it passed its own expectations in
both runs and every normalised table (DUT RIB and FIB, sink RIB, both
AFIs) hashes the same; values the row lists under expect.same must match
too, and values under expect.record are only shown (outbound UPDATE
counts depend on timing: 22 vs 18 in a base-vs-base run). `--dut frr-base,frr-base` is the base-vs-base run that makes the
harness trusted (plan doc §5.2).

Exit 0 when every row passes, 1 otherwise, 2 on bad arguments.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DUTS = ("frr-base", "frr-cand")
TABLES = (
    ("dut", "bgp-ipv4"),
    ("dut", "bgp-ipv6"),
    ("dut", "fib-ipv4"),
    ("dut", "fib-ipv6"),
    ("sink", "bgp-ipv4"),
    ("sink", "bgp-ipv6"),
)


def labels(duts):
    """frr-base,frr-base -> [(frr-base, frr-base), (frr-base#2, frr-base)]."""
    if len(duts) != 2:
        raise ValueError("--dut needs exactly two DUTs, base first")
    out, seen = [], {}
    for dut in duts:
        if dut not in DUTS:
            raise ValueError(f"unknown DUT {dut!r} (known: {', '.join(DUTS)})")
        seen[dut] = seen.get(dut, 0) + 1
        out.append((dut if seen[dut] == 1 else f"{dut}#{seen[dut]}", dut))
    return out


def differences(base, cand):
    """Why two results of the same row differ ([] when they match)."""
    why = []
    for role, table in TABLES:
        a = base.get("snapshot", {}).get(role, {}).get(table, {}).get("sha256")
        b = cand.get("snapshot", {}).get(role, {}).get(table, {}).get("sha256")
        if a != b:
            why.append(f"{role} {table} differs")
    for key in base.get("expect", {}).get("same", []):
        if base.get(key) != cand.get(key):
            why.append(f"{key} {base.get(key)} vs {cand.get(key)}")
    return why


def verdicts(base_rows, cand_rows):
    """[(name, tag, description, PASS|FAIL, reason)] in base order."""
    cand_by = {r["name"]: r for r in cand_rows}
    out = []
    for b in base_rows:
        c = cand_by.get(b["name"])
        if c is None:
            out.append((b["name"], b["tag"], b["description"], "FAIL", "missing in cand"))
            continue
        why = []
        if not b["ok"]:
            why.append("base: " + "; ".join(b["failures"]))
        if not c["ok"]:
            why.append("cand: " + "; ".join(c["failures"]))
        if b["ok"] and c["ok"]:
            why += differences(b, c)
        verdict = "FAIL" if why else "PASS"
        for key in b.get("expect", {}).get("record", []):
            why.append(f"{key} {b.get(key)} vs {c.get(key)} (recorded)")
        out.append((b["name"], b["tag"], b["description"], verdict, "; ".join(why)))
    for name in cand_by.keys() - {b["name"] for b in base_rows}:
        r = cand_by[name]
        out.append((name, r["tag"], r["description"], "FAIL", "missing in base"))
    return out


def table(rows):
    lines = [f"{'tag':6} {'row':20} {'verdict':7} reason"]
    for name, tag, _description, verdict, reason in rows:
        lines.append(f"{tag:6} {name:20} {verdict:7} {reason}")
    return "\n".join(lines)


def build(flake, dut, nix_args):
    out = subprocess.run(
        ["nix", "build", "--no-link", "--print-out-paths", f"{flake}#bench-equiv-{dut}", *nix_args],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    return out.stdout.strip().splitlines()[-1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dut", default="frr-base,frr-cand", help="two DUTs, base first")
    ap.add_argument("--only", help="comma list of row names")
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
    try:
        runs = labels(args.dut.split(","))
    except ValueError as error:
        ap.error(str(error))
    out = args.out
    if out is None:
        base = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        out = base / "frr-bench" / f"equiv-{time.strftime('%Y%m%dT%H%M%S')}"
    out.mkdir(parents=True, exist_ok=False)
    env = {**os.environ}
    if args.only:
        env["EQUIV_ONLY"] = args.only
    results = []
    for label, dut in runs:
        runner = build(args.flake, dut, nix_args)
        output = out / label.replace("#", "-")
        print(f"bench-equiv: {label} -> {output}", flush=True)
        command = [f"{runner}/bin/test-bench-equiv-{dut}", "--accel", args.accel]
        command += ["--timeout", str(args.timeout), "--output", str(output)]
        subprocess.run(command, env=env, check=False)
        path = output / "equiv.json"
        results.append(json.loads(path.read_text())["rows"] if path.exists() else [])
    rows = verdicts(*results)
    report = table(rows)
    print(report)
    (out / "report.txt").write_text(report + "\n")
    return 0 if rows and all(v == "PASS" for _n, _t, _d, v, _r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
