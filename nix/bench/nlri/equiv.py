"""Layer B equivalence rows (plan doc §5.2): streams, DUT config, steps, expectations.

Each row is replayed against the DUT by equiv/test.py in one lab boot; the
driver runs the lab for base and cand and compares the snapshots. This
module only builds data, so its streams are store paths (deterministic
bytes) and its rows are unit tested without a VM.

    equiv.py --out DIR     writes DIR/rows.json and DIR/<row>-<feeder>-<i>.bin

Row fields (rows.json):

    name, tag, description
    feeders   {feeder: {"streams": [file, ...], "ext_msg": bool}}
    config    vtysh lines under `router bgp` (plus top-level lines starting
              with "ip " or "route-map "), applied before the row
    unconfig  lines that undo config, applied before the reset
    steps     [["start", feeder] | ["next", feeder] | ["stop", feeder] |
               ["settle"] | ["at_least", n] | ["mark"]]
    expect    checks on the final snapshot (see equiv/test.py); "same"
              lists values that must match between base and cand,
              "record" values that are only reported
"""

import argparse
import ipaddress
import json
import sys
from pathlib import Path

try:
    from . import codec, gen
except ImportError:  # run as a script
    import codec
    import gen

DUT_ASN = 65000
FEEDERS = {"feeder1": 65101, "feeder2": 65102}
NEXTHOP = {"feeder1": "10.255.1.1", "feeder2": "10.255.2.1"}
NEXTHOP6 = {"feeder1": "fd00:1::1", "feeder2": "fd00:2::1"}
COMMUNITIES = 8


def prefixes(base, length, n):
    """n consecutive prefixes of one length, starting at base."""
    first = ipaddress.ip_network(base)
    width = first.max_prefixlen
    if length < first.prefixlen or length > width:
        raise ValueError(f"/{length} does not fit in {base}")
    if n > 1 << (length - first.prefixlen):
        raise ValueError(f"{n} /{length} prefixes do not fit in {base}")
    start = int(first.network_address)
    step = 1 << (width - length)
    family = ipaddress.IPv4Network if width == 32 else ipaddress.IPv6Network
    return [family((start + i * step, length)) for i in range(n)]


# An UPDATE with no attributes and no NLRI: header plus the two length fields.
EMPTY_UPDATE = codec.HEADER + 4


def announce(nets, feeder, asns=None, extra=b"", max_len=codec.MAX_MSG):
    """Pack nets into as few UPDATEs as fit max_len, one attribute set."""
    asns = asns or [FEEDERS[feeder]]
    v4 = nets[0].version == 4 if nets else True
    if v4:
        attrs = codec.path_attributes(asns, None, nexthop=NEXTHOP[feeder]) + extra
        room = max_len - EMPTY_UPDATE - len(attrs)
        out, batch, size = b"", [], 0
        for net in nets:
            enc = codec.encode_prefix(net)
            if batch and size + len(enc) > room:
                out += codec.update(attrs, b"".join(batch))
                batch, size = [], 0
            batch.append(enc)
            size += len(enc)
        if batch:
            out += codec.update(attrs, b"".join(batch))
        return out
    base = codec.path_attributes(asns, None) + extra
    empty = len(codec.mp_reach([NEXTHOP6[feeder]], b""))
    room = max_len - EMPTY_UPDATE - len(base) - empty
    out, batch, size = b"", [], 0
    for net in nets:
        enc = codec.encode_prefix(net)
        if batch and size + len(enc) > room:
            out += codec.update(base + codec.mp_reach([NEXTHOP6[feeder]], b"".join(batch)))
            batch, size = [], 0
        batch.append(enc)
        size += len(enc)
    if batch:
        out += codec.update(base + codec.mp_reach([NEXTHOP6[feeder]], b"".join(batch)))
    return out


def withdraw(nets, max_len=codec.MAX_MSG):
    """IPv4 withdrawals, packed."""
    room = max_len - EMPTY_UPDATE
    out, batch, size = b"", [], 0
    for net in nets:
        enc = codec.encode_prefix(net)
        if batch and size + len(enc) > room:
            out += codec.update(withdrawn=b"".join(batch))
            batch, size = [], 0
        batch.append(enc)
        size += len(enc)
    if batch:
        out += codec.update(withdrawn=b"".join(batch))
    return out


def exact_update(total, base, feeder):
    """One IPv4 UPDATE of exactly total bytes: /24s from base, then 1-3 /32s.

    A /24 encodes in 4 bytes and a /32 in 5, so k /32s (k = room % 4) make
    up any remainder.
    """
    attrs = codec.path_attributes([FEEDERS[feeder]], None, nexthop=NEXTHOP[feeder])
    room = total - EMPTY_UPDATE - len(attrs)
    k32 = room % 4
    k24 = (room - 5 * k32) // 4
    if k24 < 0:
        raise ValueError(f"{total} bytes is too small for an UPDATE")
    nets = prefixes(base, 24, k24)
    tail = ipaddress.ip_network(base).network_address + (k24 << 8)
    nets += [ipaddress.ip_network((int(tail) + i, 32)) for i in range(k32)]
    msg = codec.update(attrs, b"".join(codec.encode_prefix(n) for n in nets))
    assert len(msg) == total, (len(msg), total)
    return msg, nets


def malformed_communities():
    """COMMUNITIES with a 3-byte value: RFC 7606 treat-as-withdraw."""
    return codec.attribute(codec.FLAG_OPTIONAL | codec.FLAG_TRANSITIVE, COMMUNITIES, b"\x00\x01\x02")


def generated(**params):
    return gen.generate(gen.Params(**params), warn=lambda _m: None)


def _s(nets):
    return [str(n) for n in nets]


def rows():
    """The §5.2 rows. Streams are bytes here; main() writes them to files."""
    out = []

    def row(name, tag, description, feeders, steps, expect, config=(), unconfig=()):
        out.append(
            {
                "name": name,
                "tag": tag,
                "description": description,
                "feeders": feeders,
                "config": list(config),
                "unconfig": list(unconfig),
                "steps": steps,
                "expect": expect,
            }
        )

    def one(*streams, ext_msg=False):
        return {"streams": list(streams), "ext_msg": ext_msg}

    f1 = FEEDERS["feeder1"]
    up = ["start", "feeder1"]

    row(
        "v4-100k-packed",
        "pos",
        "v4-100k packed, one attr set, 1 feeder",
        {"feeder1": one(generated(count=100000, asn=f1, nexthop=NEXTHOP["feeder1"]))},
        [up, ["settle"]],
        {"dut": 100000, "sink": 100000, "fib": 100000},
    )
    row(
        "v4-100k-uniqattr",
        "pos",
        "v4-100k unique attrs",
        {
            "feeder1": one(
                generated(count=100000, attr_sets=100000, asn=f1, nexthop=NEXTHOP["feeder1"])
            )
        },
        [up, ["settle"]],
        {"dut": 100000, "sink": 100000, "fib": 100000, "record": ["sink_updates"]},
    )
    v6 = prefixes("2001:db8::/32", 48, 50000)
    row(
        "v6-50k",
        "pos",
        "IPv6 v6-250k sized down to 50k",
        {"feeder1": one(announce(v6, "feeder1"))},
        [up, ["settle"]],
        {"dut6": 50000, "sink6": 50000, "fib6": 50000},
    )
    shared = prefixes("20.0.0.0/8", 24, 10000)
    row(
        "two-feeders-lpref",
        "pos",
        "2 feeders, same prefixes, different local-pref",
        {
            "feeder1": one(announce(shared, "feeder1")),
            "feeder2": one(announce(shared, "feeder2")),
        },
        [up, ["start", "feeder2"], ["settle"]],
        {"dut": 10000, "sink": 10000, "fib": 10000, "best_from": {"10.255.2.1": 10000}},
        config=[
            "route-map LP200 permit 10",
            " set local-preference 200",
            "router bgp 65000",
            " address-family ipv4 unicast",
            "  neighbor 10.255.2.1 route-map LP200 in",
        ],
        unconfig=[
            "router bgp 65000",
            " address-family ipv4 unicast",
            "  no neighbor 10.255.2.1 route-map LP200 in",
            "no route-map LP200",
        ],
    )
    good_a = prefixes("30.0.0.0/12", 24, 1000)
    bad = prefixes("30.16.0.0/16", 24, 10)
    good_c = prefixes("30.32.0.0/12", 24, 1000)
    row(
        "malformed-attr",
        "neg",
        "malformed optional-transitive attribute mid-stream",
        {
            "feeder1": one(
                announce(good_a, "feeder1")
                + announce(bad, "feeder1", extra=malformed_communities())
                + announce(good_c, "feeder1")
            )
        },
        [up, ["settle"]],
        {
            "dut": 2000,
            "sink": 2000,
            "fib": 2000,
            "absent": _s(bad[:3]),
            "present": _s([good_a[0], good_c[-1]]),
            "established": ["10.255.1.1"],
        },
    )
    row(
        "maximum-prefix",
        "neg",
        "maximum-prefix 50000 with 100k sent",
        {"feeder1": one(generated(count=100000, asn=f1, nexthop=NEXTHOP["feeder1"]))},
        [up, ["settle"]],
        {"dut": 0, "sink": 0, "fib": 0, "down": ["10.255.1.1"]},
        config=[
            "router bgp 65000",
            " address-family ipv4 unicast",
            "  neighbor 10.255.1.1 maximum-prefix 50000",
        ],
        unconfig=[
            "router bgp 65000",
            " address-family ipv4 unicast",
            "  no neighbor 10.255.1.1 maximum-prefix 50000",
        ],
    )
    med_a = prefixes("40.0.0.0/8", 24, 5000)
    row(
        "deterministic-med",
        "neg",
        "deterministic-med configured",
        {
            "feeder1": one(announce(med_a, "feeder1")),
            "feeder2": one(announce(med_a, "feeder2")),
        },
        [up, ["start", "feeder2"], ["settle"]],
        {"dut": 5000, "sink": 5000, "fib": 5000, "record": ["best_from"]},
        config=["router bgp 65000", " bgp deterministic-med"],
        unconfig=["router bgp 65000", " no bgp deterministic-med"],
    )
    row(
        "multipath",
        "neg",
        "multipath: maximum-paths 4, as-path multipath-relax",
        {
            "feeder1": one(announce(med_a, "feeder1")),
            "feeder2": one(announce(med_a, "feeder2")),
        },
        [up, ["start", "feeder2"], ["settle"]],
        {"dut": 5000, "sink": 5000, "fib": 5000, "fib_multipath": 5000},
        config=[
            "router bgp 65000",
            " bgp bestpath as-path multipath-relax",
            " address-family ipv4 unicast",
            "  maximum-paths 4",
        ],
        unconfig=[
            "router bgp 65000",
            " no bgp bestpath as-path multipath-relax",
            " address-family ipv4 unicast",
            "  no maximum-paths 4",
        ],
    )
    row(
        "dampening",
        "neg",
        "dampening configured",
        {"feeder1": one(announce(med_a, "feeder1"))},
        [up, ["settle"]],
        {"dut": 5000, "sink": 5000, "fib": 5000},
        config=["router bgp 65000", " address-family ipv4 unicast", "  bgp dampening"],
        unconfig=["router bgp 65000", " address-family ipv4 unicast", "  no bgp dampening"],
    )
    row(
        "eor-only",
        "bound",
        "EoR only (0 NLRI)",
        {"feeder1": one(codec.end_of_rib(codec.AFI_IPV4))},
        [up, ["settle"]],
        {"dut": 0, "sink": 0, "fib": 0, "established": ["10.255.1.1"]},
    )
    msg4k, nets4k = exact_update(codec.MAX_MSG, "50.0.0.0/8", "feeder1")
    msg64k, nets64k = exact_update(codec.MAX_EXT_MSG, "60.0.0.0/8", "feeder2")
    row(
        "exact-sizes",
        "bound",
        "UPDATE exactly 4096 bytes, and 65535 with extended message",
        {"feeder1": one(msg4k), "feeder2": one(msg64k, ext_msg=True)},
        [up, ["start", "feeder2"], ["settle"]],
        {
            "dut": len(nets4k) + len(nets64k),
            "sink": len(nets4k) + len(nets64k),
            "present": _s([nets4k[-1], nets64k[-1]]),
        },
    )
    single = prefixes("70.0.0.0/24", 24, 1)
    row(
        "single-prefix",
        "bound",
        "single prefix",
        {"feeder1": one(announce(single, "feeder1"))},
        [up, ["settle"]],
        {"dut": 1, "sink": 1, "fib": 1, "present": _s(single)},
    )
    edge4 = [ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("192.0.2.77/32")]
    edge6 = [ipaddress.ip_network("::/0"), ipaddress.ip_network("2001:db8:ffff::77/128")]
    row(
        "edge-lengths",
        "bound",
        "/0, /32 and /128 prefixes",
        {"feeder1": one(announce(edge4, "feeder1") + announce(edge6, "feeder1"))},
        [up, ["settle"]],
        {
            "dut": 2,
            "sink": 2,
            "fib": 2,
            "dut6": 2,
            "sink6": 2,
            "fib6": 2,
            "present": _s(edge4 + edge6),
        },
    )
    flap = prefixes("80.0.0.0/8", 24, 1000)
    burst = (announce(flap, "feeder1") + withdraw(flap)) * 100 + announce(flap, "feeder1")
    row(
        "flap-1k",
        "corner",
        "v4-flap-1k: each prefix flapped 100x in one burst",
        {"feeder1": one(burst)},
        [["mark"], up, ["settle"]],
        {"dut": 1000, "sink": 1000, "fib": 1000, "record": ["sink_updates"]},
    )
    dup = prefixes("90.0.0.0/8", 24, 1000)
    row(
        "duplicate",
        "corner",
        "duplicate announcement (same attrs)",
        {"feeder1": one(announce(dup, "feeder1"), announce(dup, "feeder1"))},
        [up, ["settle"], ["mark"], ["next", "feeder1"], ["settle"]],
        {"dut": 1000, "sink": 1000, "fib": 1000, "sink_updates": 0},
    )
    row(
        "implicit-withdraw",
        "corner",
        "implicit withdraw (same prefix, new attrs)",
        {
            "feeder1": one(
                announce(dup, "feeder1"), announce(dup, "feeder1", asns=[f1, 65500])
            )
        },
        [up, ["settle"], ["next", "feeder1"], ["settle"]],
        {"dut": 1000, "sink": 1000, "fib": 1000, "sink_aspath_len": {"3": 1000}},
    )
    row(
        "unknown-withdraw",
        "corner",
        "withdraw of an unknown prefix",
        {
            "feeder1": one(
                announce(dup, "feeder1"), withdraw(prefixes("198.51.100.0/24", 24, 1))
            )
        },
        [up, ["settle"], ["mark"], ["next", "feeder1"], ["settle"]],
        {
            "dut": 1000,
            "sink": 1000,
            "fib": 1000,
            "sink_updates": 0,
            "established": ["10.255.1.1"],
        },
    )
    row(
        "feeder-reset",
        "corner",
        "feeder reset at 50% of load",
        {"feeder1": one(generated(count=100000, asn=f1, nexthop=NEXTHOP["feeder1"]))},
        [up, ["at_least", 50000], ["stop", "feeder1"], ["settle"], up, ["settle"]],
        {"dut": 100000, "sink": 100000, "fib": 100000},
    )
    permit = prefixes("100.64.0.0/11", 24, 5000)
    deny = prefixes("100.96.0.0/11", 24, 5000)
    row(
        "route-map-half",
        "corner",
        "inbound route-map denies 50%",
        {"feeder1": one(announce(permit + deny, "feeder1"))},
        [up, ["settle"]],
        {
            "dut": 5000,
            "sink": 5000,
            "fib": 5000,
            "present": _s([permit[0], permit[-1]]),
            "absent": _s([deny[0], deny[-1]]),
        },
        config=[
            "ip prefix-list HALF seq 5 permit 100.64.0.0/11 le 24",
            "route-map HALF permit 10",
            " match ip address prefix-list HALF",
            "router bgp 65000",
            " address-family ipv4 unicast",
            "  neighbor 10.255.1.1 route-map HALF in",
        ],
        unconfig=[
            "router bgp 65000",
            " address-family ipv4 unicast",
            "  no neighbor 10.255.1.1 route-map HALF in",
            "no route-map HALF",
            "no ip prefix-list HALF",
        ],
    )
    return out


def write(out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = []
    for r in rows():
        feeders = {}
        for feeder, f in r["feeders"].items():
            files = []
            for i, data in enumerate(f["streams"]):
                name = f"{r['name']}-{feeder}-{i}.bin"
                (out_dir / name).write_bytes(data)
                files.append(name)
            feeders[feeder] = {"streams": files, "ext_msg": f["ext_msg"]}
        spec.append({**r, "feeders": feeders})
    (out_dir / "rows.json").write_text(json.dumps(spec, indent=1) + "\n")
    return spec


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    spec = write(args.out)
    print(f"equiv.py: {len(spec)} rows", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
