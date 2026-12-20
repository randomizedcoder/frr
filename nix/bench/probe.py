"""Convergence probe: an in-guest sampler and a pure convergence detector.

In the guest, `probe.py sample --out FILE` appends one JSON line every
--interval seconds with route counts and bgpd/zebra resource use. On the
host, converged() turns those samples into a convergence time.
"""

import argparse
from dataclasses import dataclass, field
import json
import os
import subprocess
import sys
import time


@dataclass
class Result:
    t: float = None  # time convergence started, or None
    timeout: bool = False
    last: int = None  # last count seen
    gaps: list = field(default_factory=list)  # (t_before, t_after) sample gaps

    @property
    def converged(self):
        return not self.timeout


def converged(samples, target, stable_s=2.0, timeout_s=None, max_gap_s=1.0):
    """Find when a count reached target and stayed there.

    samples: [(t, count)] in time order. The result's t is the start of
    the last run of samples at exactly target that lasts at least stable_s
    (inclusive) with no gap over max_gap_s inside it. Samples after
    timeout_s are ignored.
    """
    if timeout_s is not None:
        samples = [s for s in samples if s[0] <= timeout_s]
    result = Result(last=samples[-1][1] if samples else None)
    for (t0, _), (t1, _) in zip(samples, samples[1:]):
        if t1 - t0 > max_gap_s:
            result.gaps.append((t0, t1))
    best = None
    run_start = None
    prev_t = None
    for t, count in samples:
        gap = prev_t is not None and t - prev_t > max_gap_s
        if count != target or gap:
            run_start = None
        if count == target:
            if run_start is None:
                run_start = t
            if t - run_start >= stable_s:
                best = run_start
        prev_t = t
    result.t = best
    result.timeout = best is None
    return result


# --- in-guest sampler -------------------------------------------------------


def vtysh_json(command):
    out = subprocess.run(["vtysh", "-c", command], capture_output=True, text=True, timeout=30)
    try:
        return json.loads(out.stdout or "{}")
    except json.JSONDecodeError:
        return {}


def pid_of(name):
    try:
        out = subprocess.run(["pidof", name], capture_output=True, text=True, check=True)
        return int(out.stdout.split()[0])
    except (subprocess.CalledProcessError, IndexError, OSError):
        return None


def proc_usage(pid):
    if pid is None:
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        ticks = os.sysconf("SC_CLK_TCK")
        cpu = (int(fields[11]) + int(fields[12])) / ticks
        rss = None
        with open(f"/proc/{pid}/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) * 1024
        return {"cpu_s": cpu, "rss": rss}
    except OSError:
        return None


def sample_frr():
    summary = vtysh_json("show bgp ipv4 unicast summary json")
    peers = summary.get("peers", {})
    fib = vtysh_json("show ip route summary json")
    bgp_fib = sum(r.get("fib", 0) for r in fib.get("routes", []) if r.get("type") == "bgp")
    return {
        "locrib": summary.get("ribCount", 0),
        "pfx_rcd": {p: v.get("pfxRcd", 0) for p, v in peers.items()},
        "pfx_snt": {p: v.get("pfxSnt", 0) for p, v in peers.items()},
        "fib": bgp_fib,
        "bgpd": proc_usage(pid_of("bgpd")),
        "zebra": proc_usage(pid_of("zebra")),
    }


def sample_loop(out, interval, sampler=sample_frr):
    start = time.monotonic()
    with open(out, "a", encoding="utf-8") as f:
        while True:
            record = {"t": round(time.monotonic() - start, 3), **sampler()}
            f.write(json.dumps(record) + "\n")
            f.flush()
            time.sleep(max(0, interval - (time.monotonic() - start - record["t"])))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--out", required=True)
    s.add_argument("--interval", type=float, default=0.2)
    args = ap.parse_args(argv)
    if args.cmd == "sample":
        sample_loop(args.out, args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
