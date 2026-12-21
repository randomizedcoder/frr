"""Convergence probe: an in-guest sampler and a pure convergence detector.

In the guest, `probe.py sample --daemon frr|bird --out FILE` appends one
JSON line every --interval seconds with route counts and routing daemon
resource use. `t` is the guest's wall clock; the host maps it to its own
clock with a measured offset. On the host, converged() turns those samples
into a convergence time.

Keys: locrib (best paths), fib (routes installed by the daemon), pfx_rcd
{peer: prefixes received}, and {cpu_s, rss} under "bgpd" for the BGP daemon
(bgpd or bird) and "zebra" (FRR only).
"""

import argparse
import itertools
import json
import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field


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
    for (t0, _), (t1, _) in itertools.pairwise(samples):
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


class Vty:
    """A daemon's vty socket, as vtysh uses it: send the command and a NUL;
    the reply ends with three NULs and the return code (lib/vty.c). The
    connection is kept between samples, so a sample costs no process start."""

    def __init__(self, daemon, directory="/run/frr", timeout=30):
        self.path = f"{directory}/{daemon}.vty"
        self.timeout = timeout
        self.sock = None

    def close(self):
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def command(self, command):
        try:
            if self.sock is None:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.settimeout(self.timeout)
                self.sock.connect(self.path)
            self.sock.sendall(command.encode() + b"\0")
            reply = b""
            while not (len(reply) >= 4 and reply[-4:-1] == b"\0\0\0"):
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise ConnectionError(f"{self.path} closed")
                reply += chunk
            return reply[:-4].decode(errors="replace")
        except OSError:
            self.close()
            return ""

    def json(self, command):
        try:
            return json.loads(self.command(command) or "{}")
        except json.JSONDecodeError:
            return {}


VTY = {}


def vty(daemon):
    if daemon not in VTY:
        VTY[daemon] = Vty(daemon)
    return VTY[daemon]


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
    summary = vty("bgpd").json("show bgp ipv4 unicast summary json")
    peers = summary.get("peers", {})
    fib = vty("zebra").json("show ip route summary json")
    bgp_fib = sum(
        r.get("fib", 0) for r in fib.get("routes", []) if r.get("type") in ("ebgp", "ibgp")
    )
    return {
        "locrib": summary.get("ribCount", 0),
        "pfx_rcd": {p: v.get("pfxRcd", 0) for p, v in peers.items()},
        "pfx_snt": {p: v.get("pfxSnt", 0) for p, v in peers.items()},
        "fib": bgp_fib,
        "bgpd": proc_usage(pid_of("bgpd")),
        "zebra": proc_usage(pid_of("zebra")),
    }


BIRD_CTL = "/run/bird.ctl"


def birdc(command):
    out = subprocess.run(
        ["birdc", "-s", BIRD_CTL, command], check=False, capture_output=True, text=True, timeout=30
    )
    return out.stdout


def bird_route_count(text):
    """Networks in master4 from `show route count` (BIRD 2 and 3)."""
    match = re.search(r"(\d+) of \d+ routes for (\d+) networks in table master4", text)
    return int(match.group(2)) if match else 0


def bird_protocol_routes(text):
    """(imported, exported) from `show protocols all NAME`."""
    match = re.search(r"Routes:\s+(\d+) imported, (?:\d+ filtered, )?(\d+) exported", text)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def sample_bird(feeders=(), kernel="kernel4"):
    return {
        "locrib": bird_route_count(birdc("show route count")),
        "pfx_rcd": {f: bird_protocol_routes(birdc(f"show protocols all {f}"))[0] for f in feeders},
        "fib": bird_protocol_routes(birdc(f"show protocols all {kernel}"))[1],
        "bgpd": proc_usage(pid_of("bird")),
        "zebra": None,
    }


def sample_loop(out, interval, sampler=sample_frr, count=None):
    with open(out, "a", encoding="utf-8") as f:
        n = 0
        while count is None or n < count:
            started = time.monotonic()
            record = {"t": round(time.time(), 3), **sampler()}
            f.write(json.dumps(record) + "\n")
            f.flush()
            n += 1
            time.sleep(max(0, interval - (time.monotonic() - started)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--out", required=True)
    s.add_argument("--interval", type=float, default=0.2)
    s.add_argument("--daemon", choices=["frr", "bird"], default="frr")
    s.add_argument("--feeder", action="append", default=[], help="BIRD protocol names")
    s.add_argument("--count", type=int, help="stop after this many samples")
    args = ap.parse_args(argv)
    if args.cmd == "sample":
        sampler = sample_frr
        if args.daemon == "bird":
            sampler = lambda: sample_bird(args.feeder)
        sample_loop(args.out, args.interval, sampler, args.count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
