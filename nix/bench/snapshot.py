"""Normalised RIB and FIB snapshots for the Layer B equivalence rows.

Runs in a guest. Reads `show bgp ipv4|ipv6 unicast json` from vtysh and,
on the DUT, the kernel routes zebra installed (`ip -j route show proto
bgp`), keeps only the fields that describe routing state (no versions,
timestamps or uptimes), and writes one sorted line per prefix to a gzip
file. Prints a JSON summary (counts, sha256 of each table, best path per
peer, multipath, AS path lengths, requested prefixes present or not).

    snapshot.py --role dut --out /tmp/row.gz --prefix 10.0.0.0/24 ...

The pure functions are unit tested (tests/test_snapshot.py).
"""

import argparse
import gzip
import hashlib
import json
import subprocess
import sys

PATH_KEYS = (
    "valid",
    "bestpath",
    "multipath",
    "path",
    "origin",
    "metric",
    "locPrf",
    "weight",
    "peerId",
    "pathFrom",
)
NEXTHOP_KEYS = ("ip", "afi", "scope", "used")


def normalize_path(path):
    out = {k: path[k] for k in PATH_KEYS if k in path}
    out["nexthops"] = sorted(
        ({k: nh[k] for k in NEXTHOP_KEYS if k in nh} for nh in path.get("nexthops", [])),
        key=lambda nh: json.dumps(nh, sort_keys=True),
    )
    return out


def bgp_lines(table):
    """`show bgp ... json` -> sorted ["prefix paths-json"] lines."""
    lines = []
    for prefix, paths in (table.get("routes") or {}).items():
        norm = sorted(
            (normalize_path(p) for p in paths), key=lambda p: json.dumps(p, sort_keys=True)
        )
        lines.append(f"{prefix} {json.dumps(norm, sort_keys=True)}")
    return sorted(lines)


def fib_lines(routes):
    """`ip -j route show proto bgp` -> sorted ["dst gw,gw"] lines."""
    lines = []
    for r in routes:
        gws = [r["gateway"]] if "gateway" in r else [nh.get("gateway") for nh in r.get("nexthops", [])]
        dst = r["dst"]
        if dst == "default":
            dst = "::/0" if any(":" in (g or "") for g in gws) else "0.0.0.0/0"
        elif "/" not in dst:
            dst += "/128" if ":" in dst else "/32"
        lines.append(f"{dst} {','.join(sorted(g or '-' for g in gws))}")
    return sorted(lines)


def digest(lines):
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def bgp_summary(table, prefixes=()):
    """Counts and per-peer facts from one `show bgp ... json` table."""
    routes = table.get("routes") or {}
    best_from, aspath_len = {}, {}
    multipath = 0
    for paths in routes.values():
        if sum(1 for p in paths if p.get("multipath") or p.get("bestpath")) > 1:
            multipath += 1
        for p in paths:
            if p.get("bestpath"):
                peer = p.get("peerId", "?")
                best_from[peer] = best_from.get(peer, 0) + 1
                hops = str(len(p.get("path", "").split()))
                aspath_len[hops] = aspath_len.get(hops, 0) + 1
    return {
        "prefixes": len(routes),
        "best_from": best_from,
        "aspath_len": aspath_len,
        "multipath": multipath,
        "present": {p: p in routes for p in prefixes},
    }


def fib_summary(lines, prefixes=()):
    dsts = {line.split(" ", 1)[0] for line in lines}
    return {
        "routes": len(lines),
        "multipath": sum(1 for line in lines if "," in line.split(" ", 1)[1]),
        "present": {p: p in dsts for p in prefixes},
    }


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


def _vtysh_json(command):
    text = _run(["vtysh", "-c", command])
    return json.loads(text) if text.strip() else {}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--role", choices=["dut", "sink"], required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", action="append", default=[])
    args = ap.parse_args(argv)

    v4 = [p for p in args.prefix if ":" not in p]
    v6 = [p for p in args.prefix if ":" in p]
    summary, sections = {}, {}
    for afi, wanted in (("ipv4", v4), ("ipv6", v6)):
        table = _vtysh_json(f"show bgp {afi} unicast json")
        lines = bgp_lines(table)
        sections[f"bgp-{afi}"] = lines
        summary[f"bgp-{afi}"] = {**bgp_summary(table, wanted), "sha256": digest(lines)}
    if args.role == "dut":
        for afi, flag, wanted in (("ipv4", "-4", v4), ("ipv6", "-6", v6)):
            lines = fib_lines(json.loads(_run(["ip", flag, "-j", "route", "show", "proto", "bgp"])))
            sections[f"fib-{afi}"] = lines
            summary[f"fib-{afi}"] = {**fib_summary(lines, wanted), "sha256": digest(lines)}
    with gzip.open(args.out, "wt") as f:
        for name, lines in sections.items():
            f.write(f"## {name}\n")
            f.writelines(line + "\n" for line in lines)
    json.dump(summary, sys.stdout, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
