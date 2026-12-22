"""Layer B (no VM): equiv.py streams and rows, snapshot.py, equiv/test.py checks, equiv/compare.py."""

import importlib.util
import ipaddress
from pathlib import Path

import pytest

import snapshot
from nlri import codec, equiv

BENCH = Path(__file__).resolve().parent.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, BENCH / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lab_test = load("equiv_lab_test", "equiv/test.py")
equiv_compare = load("equiv_compare", "equiv/compare.py")


def msgs(data):
    return list(codec.split_messages(data))


# --- equiv.py: stream builders ------------------------------------------------

PREFIX_CASES = [
    ("pos: consecutive /24s", ("10.0.0.0/16", 24, 3), ["10.0.0.0/24", "10.0.1.0/24", "10.0.2.0/24"]),
    ("pos: IPv6 /48s", ("2001:db8::/32", 48, 2), ["2001:db8::/48", "2001:db8:1::/48"]),
    ("bound: exactly fills the base", ("10.0.0.0/23", 24, 2), ["10.0.0.0/24", "10.0.1.0/24"]),
    ("bound: zero prefixes", ("10.0.0.0/16", 24, 0), []),
    ("neg: more than fit", ("10.0.0.0/23", 24, 3), ValueError),
    ("neg: longer base than length", ("10.0.0.0/25", 24, 1), ValueError),
    ("corner: /32 hosts", ("192.0.2.0/30", 32, 4), [f"192.0.2.{i}/32" for i in range(4)]),
]


@pytest.mark.parametrize(
    "description,args,expected", PREFIX_CASES, ids=[c[0] for c in PREFIX_CASES]
)
def test_prefixes(description, args, expected):
    if expected is ValueError:
        with pytest.raises(ValueError):
            equiv.prefixes(*args)
    else:
        assert [str(n) for n in equiv.prefixes(*args)] == expected


EXACT_CASES = [
    ("bound: 4096, standard maximum", 4096, "50.0.0.0/8"),
    ("bound: 65535, extended maximum", 65535, "60.0.0.0/8"),
    ("corner: remainder needs one /32", 4097, "50.0.0.0/8"),
    ("corner: remainder needs three /32s", 4099, "50.0.0.0/8"),
    ("neg: too small for the attributes", 40, ValueError),
]


@pytest.mark.parametrize(
    "description,total,expected", EXACT_CASES, ids=[c[0] for c in EXACT_CASES]
)
def test_exact_update(description, total, expected):
    if expected is ValueError:
        with pytest.raises(ValueError):
            equiv.exact_update(total, "50.0.0.0/8", "feeder1")
        return
    msg, nets = equiv.exact_update(total, expected, "feeder1")
    assert len(msg) == total
    (_type, body, _raw) = msgs(msg)[0]
    decoded = codec.decode_update(body)
    assert len(decoded["nlri"]) == len(nets)


ANNOUNCE_CASES = [
    ("pos: 1000 /24s fit one 4096 UPDATE", ("80.0.0.0/8", 24, 1000), 4096, 1),
    ("pos: 2000 /24s need two", ("80.0.0.0/8", 24, 2000), 4096, 2),
    ("pos: IPv6 /48s via MP_REACH, 7 bytes each", ("2001:db8::/32", 48, 1000), 4096, 2),
    ("bound: one prefix", ("70.0.0.0/24", 24, 1), 4096, 1),
    ("corner: extended size packs more", ("80.0.0.0/8", 24, 2000), 65535, 1),
]


@pytest.mark.parametrize(
    "description,args,max_len,expected", ANNOUNCE_CASES, ids=[c[0] for c in ANNOUNCE_CASES]
)
def test_announce_packs_within_max(description, args, max_len, expected):
    data = equiv.announce(equiv.prefixes(*args), "feeder1", max_len=max_len)
    found = msgs(data)
    assert len(found) == expected
    assert all(len(raw) <= max_len for _t, _b, raw in found)


def test_corner_malformed_communities_is_three_bytes():
    """corner: the attribute is optional transitive COMMUNITIES with a 3-byte value."""
    attr = equiv.malformed_communities()
    assert attr[0] == codec.FLAG_OPTIONAL | codec.FLAG_TRANSITIVE
    assert attr[1] == equiv.COMMUNITIES
    assert attr[2] == 3


# --- equiv.py: rows -----------------------------------------------------------

ROWS = equiv.rows()
STEP_OPS = {"start", "next", "stop", "settle", "at_least", "mark"}
EXPECT_KEYS = {
    "dut",
    "dut6",
    "sink",
    "sink6",
    "fib",
    "fib6",
    "present",
    "absent",
    "established",
    "down",
    "best_from",
    "fib_multipath",
    "sink_updates",
    "sink_aspath_len",
    "same",
    "record",
}


@pytest.mark.parametrize("row", ROWS, ids=[r["name"] for r in ROWS])
def test_row_is_well_formed(row):
    """pos: known tag, feeders, steps and expectation keys; every started feeder has streams."""
    assert row["tag"] in ("pos", "neg", "bound", "corner")
    assert set(row["feeders"]) <= set(equiv.FEEDERS)
    assert set(row["expect"]) <= EXPECT_KEYS
    sent = {}
    for step in row["steps"]:
        assert step[0] in STEP_OPS
        if step[0] in ("start", "next"):
            assert step[1] in row["feeders"]
            sent[step[1]] = 1 if step[0] == "start" else sent[step[1]] + 1
            assert sent[step[1]] <= len(row["feeders"][step[1]]["streams"])
    assert any(s[0] == "settle" for s in row["steps"])


def test_rows_have_unique_names_and_cover_every_tag():
    names = [r["name"] for r in ROWS]
    assert len(names) == len(set(names))
    assert {r["tag"] for r in ROWS} == {"pos", "neg", "bound", "corner"}


def test_write_is_deterministic(tmp_path):
    """pos: two writes give the same bytes (store paths stay put)."""
    a, b = tmp_path / "a", tmp_path / "b"
    equiv.write(a)
    equiv.write(b)
    for f in a.iterdir():
        assert f.read_bytes() == (b / f.name).read_bytes(), f.name


# --- snapshot.py ----------------------------------------------------------------


def path(peer, best=False, **kw):
    p = {
        "valid": True,
        "peerId": peer,
        "path": "65101",
        "origin": "IGP",
        "nexthops": [{"ip": peer, "afi": "ipv4", "used": True, "hostname": "x"}],
        "version": 7,
        "lastUpdate": {"epoch": 1},
    }
    if best:
        p["bestpath"] = True
    p.update(kw)
    return p


def test_pos_bgp_lines_drop_volatile_fields_and_sort():
    table = {"routes": {"10.0.1.0/24": [path("b")], "10.0.0.0/24": [path("b"), path("a", True)]}}
    lines = snapshot.bgp_lines(table)
    assert [line.split(" ", 1)[0] for line in lines] == ["10.0.0.0/24", "10.0.1.0/24"]
    assert "version" not in lines[0] and "lastUpdate" not in lines[0] and "hostname" not in lines[0]


def test_corner_path_order_does_not_change_the_digest():
    a = {"routes": {"p": [path("a", True), path("b")]}}
    b = {"routes": {"p": [path("b"), path("a", True)]}}
    assert snapshot.digest(snapshot.bgp_lines(a)) == snapshot.digest(snapshot.bgp_lines(b))


def test_neg_a_changed_attribute_changes_the_digest():
    a = {"routes": {"p": [path("a", True)]}}
    b = {"routes": {"p": [path("a", True, path="65101 65500")]}}
    assert snapshot.digest(snapshot.bgp_lines(a)) != snapshot.digest(snapshot.bgp_lines(b))


FIB_CASES = [
    ("pos: one gateway", [{"dst": "10.0.0.0/24", "gateway": "10.255.1.1"}], ["10.0.0.0/24 10.255.1.1"]),
    (
        "pos: ECMP gateways sorted",
        [{"dst": "10.0.0.0/24", "nexthops": [{"gateway": "b"}, {"gateway": "a"}]}],
        ["10.0.0.0/24 a,b"],
    ),
    ("corner: IPv4 default", [{"dst": "default", "gateway": "10.255.1.1"}], ["0.0.0.0/0 10.255.1.1"]),
    ("corner: IPv6 default", [{"dst": "default", "gateway": "fd00:1::1"}], ["::/0 fd00:1::1"]),
    ("bound: host route without length", [{"dst": "192.0.2.77", "gateway": "g"}], ["192.0.2.77/32 g"]),
    ("bound: IPv6 host route", [{"dst": "2001:db8::77", "gateway": "fd00:1::1"}], ["2001:db8::77/128 fd00:1::1"]),
    ("bound: empty table", [], []),
]


@pytest.mark.parametrize("description,routes,expected", FIB_CASES, ids=[c[0] for c in FIB_CASES])
def test_fib_lines(description, routes, expected):
    assert snapshot.fib_lines(routes) == expected


def test_pos_bgp_summary_counts_best_multipath_and_aspath():
    table = {
        "routes": {
            "p1": [path("a", True), path("b", multipath=True)],
            "p2": [path("b", True, path="65000 65101 65500")],
        }
    }
    s = snapshot.bgp_summary(table, ["p1", "p3"])
    assert s["prefixes"] == 2
    assert s["best_from"] == {"a": 1, "b": 1}
    assert s["multipath"] == 1
    assert s["aspath_len"] == {"1": 1, "3": 1}
    assert s["present"] == {"p1": True, "p3": False}


# --- equiv/test.py: expectations ------------------------------------------------


def snap(dut=1000, sink=1000, fib=1000, peers=None, best=None, present=None, aspath=None):
    present = present or {}
    bgp = {
        "prefixes": dut,
        "best_from": best or {},
        "aspath_len": {},
        "multipath": 0,
        "present": present,
    }
    return {
        "dut": {
            "bgp-ipv4": bgp,
            "bgp-ipv6": {**bgp, "prefixes": 0},
            "fib-ipv4": {"routes": fib, "multipath": 0},
            "fib-ipv6": {"routes": 0, "multipath": 0},
        },
        "sink": {
            "bgp-ipv4": {**bgp, "prefixes": sink, "aspath_len": aspath or {}},
            "bgp-ipv6": {**bgp, "prefixes": 0},
        },
        "peers": peers or {"10.255.1.1": "Established"},
    }


EXPECT_CASES = [
    ("pos: counts match", {"dut": 1000, "sink": 1000, "fib": 1000}, snap(), 0, []),
    ("neg: sink short", {"sink": 1000}, snap(sink=999), 0, ["sink: 999, expected 1000"]),
    ("neg: FIB short", {"fib": 1000}, snap(fib=10), 0, ["fib: 10, expected 1000"]),
    (
        "neg: peer down but expected up",
        {"established": ["10.255.1.1"]},
        snap(peers={"10.255.1.1": "Idle"}),
        0,
        ["10.255.1.1 is Idle, expected Established"],
    ),
    ("pos: peer down as expected", {"down": ["10.255.1.1"]}, snap(peers={"10.255.1.1": "Idle"}), 0, []),
    (
        "neg: prefix expected absent is present",
        {"absent": ["10.0.0.0/24"]},
        snap(present={"10.0.0.0/24": True}),
        0,
        ["10.0.0.0/24 present on dut", "10.0.0.0/24 present on sink"],
    ),
    ("neg: extra outbound UPDATE", {"sink_updates": 0}, snap(), 1, ["sink_updates 1, expected 0"]),
    ("bound: zero everything", {"dut": 0, "sink": 0, "fib": 0}, snap(0, 0, 0), 0, []),
    (
        "corner: best path from the wrong feeder",
        {"best_from": {"10.255.2.1": 1000}},
        snap(best={"10.255.1.1": 1000}),
        0,
        ["best_from {'10.255.1.1': 1000}, expected {'10.255.2.1': 1000}"],
    ),
    ("corner: same/record are not checks", {"same": ["sink_updates"], "record": ["x"]}, snap(), 5, []),
]


@pytest.mark.parametrize(
    "description,expect,snapshot_,updates,expected", EXPECT_CASES, ids=[c[0] for c in EXPECT_CASES]
)
def test_check_expect(description, expect, snapshot_, updates, expected):
    assert lab_test.check_expect(expect, snapshot_, updates) == expected


def test_pos_config_script_enters_config_mode():
    assert lab_test.config_script(["router bgp 65000", " bgp deterministic-med"]) == [
        "-c",
        "configure terminal",
        "-c",
        "router bgp 65000",
        "-c",
        "bgp deterministic-med",
    ]


# --- equiv/compare.py -------------------------------------------------------------


def result(name, ok=True, sha="s", updates=0, same=(), record=()):
    tables = {t: {"sha256": sha} for _r, t in equiv_compare.TABLES}
    return {
        "name": name,
        "tag": "pos",
        "description": name,
        "ok": ok,
        "failures": [] if ok else ["boom"],
        "sink_updates": updates,
        "expect": {"same": list(same), "record": list(record)},
        "snapshot": {"dut": tables, "sink": tables},
    }


VERDICT_CASES = [
    ("pos: identical rows pass", [result("a")], [result("a")], [("a", "PASS", "")]),
    ("neg: a table differs", [result("a")], [result("a", sha="t")], [("a", "FAIL", None)]),
    ("neg: cand failed its own checks", [result("a")], [result("a", ok=False)], [("a", "FAIL", "cand: boom")]),
    (
        "neg: same value differs",
        [result("a", updates=1, same=["sink_updates"])],
        [result("a", updates=2, same=["sink_updates"])],
        [("a", "FAIL", "sink_updates 1 vs 2")],
    ),
    ("corner: unlisted value may differ", [result("a", updates=1)], [result("a", updates=2)], [("a", "PASS", "")]),
    (
        "corner: recorded value shown, not compared",
        [result("a", updates=22, record=["sink_updates"])],
        [result("a", updates=18, record=["sink_updates"])],
        [("a", "PASS", "sink_updates 22 vs 18 (recorded)")],
    ),
    ("bound: row missing in cand", [result("a")], [], [("a", "FAIL", "missing in cand")]),
]


@pytest.mark.parametrize(
    "description,base,cand,expected", VERDICT_CASES, ids=[c[0] for c in VERDICT_CASES]
)
def test_verdicts(description, base, cand, expected):
    got = [(n, v, r) for n, _t, _d, v, r in equiv_compare.verdicts(base, cand)]
    for (n, v, r), (en, ev, er) in zip(got, expected, strict=True):
        assert (n, v) == (en, ev)
        if er is not None:
            assert r == er


LABEL_CASES = [
    ("pos: base and cand", "frr-base,frr-cand", [("frr-base", "frr-base"), ("frr-cand", "frr-cand")]),
    ("pos: A/A gets a second label", "frr-base,frr-base", [("frr-base", "frr-base"), ("frr-base#2", "frr-base")]),
    ("neg: one DUT", "frr-base", ValueError),
    ("neg: unknown DUT", "frr-base,bird2", ValueError),
]


@pytest.mark.parametrize("description,duts,expected", LABEL_CASES, ids=[c[0] for c in LABEL_CASES])
def test_labels(description, duts, expected):
    if expected is ValueError:
        with pytest.raises(ValueError):
            equiv_compare.labels(duts.split(","))
    else:
        assert equiv_compare.labels(duts.split(",")) == expected


def test_bound_ipaddress_family_of_edge_prefixes():
    """bound: /0 and /128 encode to 1 and 17 bytes."""
    assert len(codec.encode_prefix(ipaddress.ip_network("0.0.0.0/0"))) == 1
    assert len(codec.encode_prefix(ipaddress.ip_network("2001:db8::1/128"))) == 17
