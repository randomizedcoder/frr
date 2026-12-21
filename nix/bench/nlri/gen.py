"""Deterministic BGP UPDATE stream generator (plan doc §5.0).

The output is a raw byte stream of UPDATE messages followed by End-of-RIB,
ready for replay.py to send after the OPEN exchange. The same parameters
always give the same bytes; the seed only changes the prefix order and
the prefix-to-attribute-set assignment, never the prefix set.

    gen.py --afi ipv4 --count 1000000 --len-mix 24 --attr-sets 1 --out v4-1m
"""

import argparse
import ipaddress
import random
import sys
from dataclasses import dataclass

try:
    from . import codec
except ImportError:  # run as a script
    import codec


class GenError(ValueError):
    pass


@dataclass
class Params:
    afi: str = "ipv4"
    count: int = 1000
    len_mix: dict = None  # {prefixlen: weight}; default {24: 1} or {48: 1}
    attr_sets: int = 1
    per_update: int = None  # max prefixes per UPDATE; None = fill
    ext_msg: bool = False
    seed: int = 1
    asn: int = 65001
    as_path_len: int = 1
    nexthop: str = None
    nexthop_ll: str = None  # IPv6 only: adds a link-local next hop (32 B)
    withdraw: bool = False  # withdraw the prefixes instead; no End-of-RIB


def parse_len_mix(text):
    mix = {}
    for part in text.split(","):
        length, _, weight = part.partition(":")
        mix[int(length)] = float(weight) if weight else 1.0
    return mix


def split_counts(count, mix):
    """Largest-remainder split of count over the length mix weights."""
    total = sum(mix.values())
    if total <= 0:
        raise GenError("len_mix: weights must be positive")
    exact = {length: count * w / total for length, w in mix.items()}
    counts = {length: int(v) for length, v in exact.items()}
    rest = count - sum(counts.values())
    for length in sorted(exact, key=lambda k: (counts[k] - exact[k], k))[:rest]:
        counts[length] += 1
    return counts


def prefixes_of_length(afi, length, n):
    """The first n prefixes of one length, from 16.0.0.0 (v4) or 2000:: (v6)."""
    width = 32 if afi == "ipv4" else 128
    if not 0 <= length <= width:
        raise GenError(f"len_mix: /{length} is not a valid {afi} prefix length")
    capacity = 1 << length
    if n > capacity:
        raise GenError(
            f"address space exhausted: {n} /{length} prefixes requested, {capacity} exist"
        )
    offset = capacity // (16 if afi == "ipv4" else 8)
    family = ipaddress.IPv4Network if afi == "ipv4" else ipaddress.IPv6Network
    shift = width - length
    return [family(((((i + offset) % capacity) << shift), length)) for i in range(n)]


def validate(p):
    if p.afi not in ("ipv4", "ipv6"):
        raise GenError(f"afi: unknown address family {p.afi!r} (expected ipv4 or ipv6)")
    if p.count < 0:
        raise GenError("count: must be >= 0")
    if p.attr_sets < 1:
        raise GenError("attr_sets: must be >= 1")
    if p.per_update is not None and p.per_update < 1:
        raise GenError("per_update: must be >= 1")
    if p.as_path_len < 1:
        raise GenError("as_path_len: must be >= 1")


def generate(p, warn=None):
    """Return the UPDATE stream (bytes) for the parameters."""
    validate(p)
    warn = warn or (lambda msg: print(f"gen.py: warning: {msg}", file=sys.stderr))
    v4 = p.afi == "ipv4"
    mix = p.len_mix or {24 if v4 else 48: 1.0}
    prefixes = []
    for length, n in sorted(split_counts(p.count, mix).items()):
        prefixes += prefixes_of_length(p.afi, length, n)
    random.Random(p.seed).shuffle(prefixes)

    attr_sets = p.attr_sets
    if p.count and attr_sets > p.count:
        warn(f"attr_sets {attr_sets} > count {p.count}; clamped to {p.count}")
        attr_sets = p.count
    groups = [[] for _ in range(attr_sets)]
    for k, prefix in enumerate(prefixes):
        groups[k % attr_sets].append(prefix)

    max_len = codec.MAX_EXT_MSG if p.ext_msg else codec.MAX_MSG
    if p.withdraw:
        return _withdrawals(v4, prefixes, max_len)
    asns = [p.asn] * p.as_path_len
    nexthops = [p.nexthop or "2001:db8::1"]
    if not v4 and p.nexthop_ll:
        nexthops.append(p.nexthop_ll)
    out = bytearray()
    for j, group in enumerate(groups):
        med = j if attr_sets > 1 else 0
        if v4:
            attrs = codec.path_attributes(asns, med, nexthop=p.nexthop or "10.255.1.1")
            fixed = len(codec.update(attrs))
        else:
            attrs = codec.path_attributes(asns, med)
            fixed = len(codec.update(attrs + codec.mp_reach(nexthops, b"")))
        batch, size = [], fixed
        for prefix in group:
            enc = codec.encode_prefix(prefix)
            full = p.per_update is not None and len(batch) >= p.per_update
            if batch and (full or size + len(enc) > max_len):
                out += _update(v4, attrs, nexthops, batch)
                batch, size = [], fixed
            if size + len(enc) > max_len:
                raise GenError("one prefix does not fit in a message")
            batch.append(enc)
            size += len(enc)
        if batch:
            out += _update(v4, attrs, nexthops, batch)
    out += codec.end_of_rib(codec.AFI_IPV4 if v4 else codec.AFI_IPV6)
    return bytes(out)


def _withdrawals(v4, prefixes, max_len):
    """Withdrawn routes (IPv4) or MP_UNREACH_NLRI (IPv6), packed to max_len."""
    afi = codec.AFI_IPV4 if v4 else codec.AFI_IPV6

    def message(batch):
        data = b"".join(batch)
        return codec.update(withdrawn=data) if v4 else codec.update(codec.mp_unreach(afi, data))

    fixed = len(message([]))
    out, batch, size = bytearray(), [], fixed
    for prefix in prefixes:
        enc = codec.encode_prefix(prefix)
        if batch and size + len(enc) > max_len:
            out += message(batch)
            batch, size = [], fixed
        batch.append(enc)
        size += len(enc)
    if batch:
        out += message(batch)
    return bytes(out)


def _update(v4, attrs, nexthops, batch):
    nlri = b"".join(batch)
    if v4:
        return codec.update(attrs, nlri)
    return codec.update(attrs + codec.mp_reach(nexthops, nlri))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--afi", default="ipv4")
    ap.add_argument("--count", type=int, default=1000)
    ap.add_argument("--len-mix", default=None, help="e.g. 24 or 24:0.6,22:0.4")
    ap.add_argument("--attr-sets", type=int, default=1)
    ap.add_argument("--per-update", type=int, default=None)
    ap.add_argument("--ext-msg", action="store_true")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--asn", type=int, default=65001)
    ap.add_argument("--as-path-len", type=int, default=1)
    ap.add_argument("--nexthop", default=None)
    ap.add_argument("--nexthop-ll", default=None)
    ap.add_argument("--withdraw", action="store_true")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        params = Params(
            afi=args.afi,
            count=args.count,
            len_mix=parse_len_mix(args.len_mix) if args.len_mix else None,
            attr_sets=args.attr_sets,
            per_update=args.per_update,
            ext_msg=args.ext_msg,
            seed=args.seed,
            asn=args.asn,
            as_path_len=args.as_path_len,
            nexthop=args.nexthop,
            nexthop_ll=args.nexthop_ll,
            withdraw=args.withdraw,
        )
        data = generate(params)
    except (GenError, ValueError) as error:
        print(f"gen.py: {error}", file=sys.stderr)
        return 2
    with open(args.out, "wb") as f:
        f.write(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
