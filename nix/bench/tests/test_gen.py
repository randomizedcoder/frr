"""Table 1.1: the NLRI generator (plan doc, Step 1)."""

import hashlib
import ipaddress

import pytest

from nlri import codec, gen
from nlri.gen import Params


def messages(data):
    return [(t, body, raw) for t, body, raw in codec.split_messages(data)]


def updates(data):
    return [codec.decode_update(body) for t, body, _ in messages(data) if t == codec.UPDATE]


def announced(data):
    return [p for u in updates(data) for p in u["nlri"]]


def check_v4_1k(data, _warnings):
    prefixes = announced(data)
    assert len(prefixes) == 1000 and len(set(prefixes)) == 1000
    assert all(p.prefixlen == 24 for p in prefixes)
    assert max(len(raw) for _, _, raw in messages(data)) <= codec.MAX_MSG
    attr_blocks = {tuple(sorted(u["attrs"].items())) for u in updates(data) if u["nlri"]}
    assert len(attr_blocks) == 1


def check_v6(data, _warnings):
    ups = [u for u in updates(data) if u["nlri"]]
    prefixes = [p for u in ups for p in u["nlri"]]
    assert len(set(prefixes)) == 100
    assert all(isinstance(p, ipaddress.IPv6Network) and p.prefixlen == 48 for p in prefixes)
    assert all(codec.MP_REACH in u["attrs"] and len(u["mp_nexthop"]) in (16, 32) for u in ups)
    assert updates(data)[-1]["eor"] == codec.AFI_IPV6


def check_unique_attrs(data, _warnings):
    meds = [u["attrs"][codec.MED] for u in updates(data) if u["nlri"]]
    assert len(set(meds)) == 1000
    assert all(len(u["nlri"]) == 1 for u in updates(data) if u["nlri"])


def check_split(data, _warnings):
    ups = [u for u in updates(data) if u["nlri"]]
    assert len(announced(data)) == 2000
    assert len(ups) >= 2
    assert max(len(raw) for _, _, raw in messages(data)) <= codec.MAX_MSG


def check_eor_only(data, _warnings):
    ups = updates(data)
    assert len(ups) == 1 and ups[0]["eor"] == codec.AFI_IPV4


def max_size(expected):
    def check(data, _warnings):
        assert max(len(raw) for _, _, raw in messages(data)) == expected

    return check


def check_extremes_v4(data, _warnings):
    assert sorted(announced(data)) == sorted(
        [ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("16.0.0.0/32")]
    )


def check_extremes_v6(data, _warnings):
    assert announced(data) == [ipaddress.ip_network("2000::/128")]


def check_clamped(data, warnings):
    assert len(announced(data)) == 50
    meds = {u["attrs"][codec.MED] for u in updates(data) if u["nlri"]}
    assert len(meds) == 50
    assert any("clamped to 50" in w for w in warnings)


def withdrawn(data):
    return [p for u in updates(data) for p in u["withdrawn"]]


def withdraws(announce):
    """Check: the stream withdraws exactly what `announce` announces, nothing else."""

    def check(data, _warnings):
        ups = updates(data)
        assert sorted(withdrawn(data)) == sorted(announced(gen.generate(announce)))
        assert not any(u["nlri"] or u["eor"] for u in ups)
        assert max(len(raw) for _, _, raw in messages(data)) <= codec.MAX_MSG

    return check


# (tag, description, params, expected: a check function or an error substring)
CASES = [
    ("pos", "packed IPv4, one attr set", Params(count=1000), check_v4_1k),
    ("pos", "IPv6 via MP_REACH", Params(afi="ipv6", count=100), check_v6),
    (
        "pos",
        "IPv6 with a link-local next hop",
        Params(afi="ipv6", count=100, nexthop_ll="fe80::1"),
        check_v6,
    ),
    ("pos", "unique attrs", Params(count=1000, attr_sets=1000), check_unique_attrs),
    ("neg", "unknown AFI", Params(afi="x"), "afi"),
    (
        "neg",
        "perUpdate overflows 4096 without extended message",
        Params(count=2000, per_update=2000),
        check_split,
    ),
    (
        "neg",
        "count exceeds the address space",
        Params(count=2**25, len_mix={24: 1}),
        "address space exhausted",
    ),
    ("neg", "negative count", Params(count=-1), "count"),
    ("bound", "empty set", Params(count=0), check_eor_only),
    (
        "bound",
        "UPDATE filled exactly to 4096 B",
        Params(count=2000, len_mix={32: 1}, as_path_len=5),
        max_size(4096),
    ),
    (
        "bound",
        "extended message filled to 65535 B",
        Params(count=20000, len_mix={32: 1}, ext_msg=True),
        max_size(65535),
    ),
    (
        "bound",
        "extreme IPv4 lengths /0 and /32",
        Params(count=2, len_mix={0: 1, 32: 1}),
        check_extremes_v4,
    ),
    (
        "bound",
        "extreme IPv6 length /128",
        Params(afi="ipv6", count=1, len_mix={128: 1}),
        check_extremes_v6,
    ),
    (
        "bound",
        "two /0 prefixes do not exist",
        Params(count=2, len_mix={0: 1}),
        "address space exhausted",
    ),
    ("corner", "more attr sets than prefixes", Params(count=50, attr_sets=500), check_clamped),
    (
        "pos",
        "withdraw: IPv4 withdrawn routes, packed, no End-of-RIB",
        Params(count=2000, withdraw=True),
        withdraws(Params(count=2000)),
    ),
    (
        "pos",
        "withdraw: IPv6 via MP_UNREACH_NLRI",
        Params(afi="ipv6", count=500, withdraw=True),
        withdraws(Params(afi="ipv6", count=500)),
    ),
    ("bound", "withdraw: empty set is an empty stream", Params(count=0, withdraw=True), b""),
]


@pytest.mark.parametrize(
    "tag,description,params,expected", CASES, ids=[f"{c[0]}: {c[1]}" for c in CASES]
)
def test_generate(tag, description, params, expected):
    warnings = []
    if isinstance(expected, str):
        with pytest.raises(gen.GenError, match=expected):
            gen.generate(params, warn=warnings.append)
        return
    data = gen.generate(params, warn=warnings.append)
    if isinstance(expected, bytes):
        assert data == expected
        return
    expected(data, warnings)


def test_pos_deterministic():
    """pos: the same parameters twice give identical bytes."""
    a = gen.generate(Params(count=5000, attr_sets=7, seed=3))
    b = gen.generate(Params(count=5000, attr_sets=7, seed=3))
    assert hashlib.sha256(a).digest() == hashlib.sha256(b).digest()


def test_corner_churn_subset():
    """corner: a tenth of the count, same length mix, is a subset of the full set (churn)."""
    full = set(announced(gen.generate(Params(count=10000, seed=1))))
    tenth = announced(gen.generate(Params(count=1000, seed=7)))
    assert len(tenth) == 1000 and set(tenth) <= full


def test_corner_different_seed():
    """corner: a different seed gives the same prefix set in a different order."""
    a = announced(gen.generate(Params(count=1000, seed=1)))
    b = announced(gen.generate(Params(count=1000, seed=2)))
    assert set(a) == set(b) and a != b


@pytest.mark.parametrize(
    "description,argv,code",
    [
        ("CLI ok", ["--count", "10"], 0),
        ("CLI unknown AFI exits 2", ["--afi", "x"], 2),
        ("CLI exhausted space exits 2", ["--count", "300", "--len-mix", "8"], 2),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
def test_cli(tmp_path, capsys, description, argv, code):
    out = tmp_path / "stream"
    assert gen.main(argv + ["--out", str(out)]) == code
    if code:
        assert capsys.readouterr().err.startswith("gen.py: ")
    else:
        assert out.stat().st_size > 0
