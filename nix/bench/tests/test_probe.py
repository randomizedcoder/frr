"""Table 1.3: the convergence detector, a pure function over samples."""

import json
import socket
import threading
import time

import pytest

import probe
from probe import converged

M = 1_000_000


def ramp(t0, t1, c0, c1, step=0.2):
    """Linear samples from (t0, c0) to (t1, c1)."""
    n = round((t1 - t0) / step)
    return [(round(t0 + i * step, 3), round(c0 + (c1 - c0) * i / n)) for i in range(n + 1)]


def hold(t0, t1, count, step=0.2):
    n = round((t1 - t0) / step)
    return [(round(t0 + i * step, 3), count) for i in range(1, n + 1)]


# (tag, description, samples, kwargs, expected result fields)
CASES = [
    (
        "pos",
        "rises to the target, then stable",
        ramp(0, 10, 0, M) + hold(10, 12, M),
        {},
        {"t": 10.0, "timeout": False},
    ),
    (
        "neg",
        "never reaches the target",
        ramp(0, 10, 0, M - 10) + hold(10, 20, M - 10),
        {},
        {"t": None, "timeout": True, "last": M - 10},
    ),
    ("neg", "no samples at all", [], {}, {"t": None, "timeout": True, "last": None}),
    (
        "bound",
        "target reached exactly stable_s before the timeout",
        ramp(0, 8, 0, M) + hold(8, 10, M) + hold(10, 12, M),
        {"timeout_s": 10.0},
        {"t": 8.0, "timeout": False},
    ),
    (
        "bound",
        "target held one sample short of stable_s at the timeout",
        ramp(0, 8.2, 0, M, step=0.2) + hold(8.2, 10, M),
        {"timeout_s": 10.0},
        {"t": None, "timeout": True, "last": M},
    ),
    (
        "corner",
        "reaches the target, drops (reset), rises again",
        ramp(0, 5, 0, M)
        + hold(5, 6, M)
        + ramp(6, 7, M, 0)[1:]
        + ramp(7, 12, 0, M)[1:]
        + hold(12, 15, M),
        {},
        {"t": 12.0, "timeout": False},
    ),
    (
        "corner",
        "overshoots, then settles at the target",
        ramp(0, 6, 0, 1_200_000) + ramp(6, 8, 1_200_000, M)[1:] + hold(8, 11, M),
        {},
        {"t": 8.0, "timeout": False},
    ),
    (
        "corner",
        "sample gap (probe stalled) inside the stable period",
        ramp(0, 5, 0, M) + hold(5, 6, M) + [(11.0, M)],
        {"max_gap_s": 1.0},
        {"t": None, "timeout": True, "gaps": [(6.0, 11.0)]},
    ),
]


@pytest.mark.parametrize(
    "tag,description,samples,kwargs,expected", CASES, ids=[f"{c[0]}: {c[1]}" for c in CASES]
)
def test_converged(tag, description, samples, kwargs, expected):
    result = converged(samples, M, **{"stable_s": 2.0, **kwargs})
    for name, value in expected.items():
        assert getattr(result, name) == value, f"{name}: {getattr(result, name)!r} != {value!r}"


# BIRD CLI parsing (formats from BIRD nest/rt-show.c and nest/proto.c).
BIRD_CASES = [
    (
        "pos",
        "route count",
        probe.bird_route_count,
        "1000 of 1000 routes for 1000 networks in table master4\n",
        1000,
    ),
    (
        "pos",
        "protocol routes, no filtered",
        probe.bird_protocol_routes,
        "    Routes:         10 imported, 5 exported, 10 preferred\n",
        (10, 5),
    ),
    (
        "pos",
        "protocol routes with filtered",
        probe.bird_protocol_routes,
        "    Routes:         10 imported, 2 filtered, 7 exported, 8 preferred\n",
        (10, 7),
    ),
    ("neg", "daemon not answering: count 0", probe.bird_route_count, "", 0),
    ("neg", "protocol not found: zeros", probe.bird_protocol_routes, "syntax error\n", (0, 0)),
    (
        "corner",
        "other tables ignored",
        probe.bird_route_count,
        "4 of 4 routes for 4 networks in table master6\n7 of 9 routes for 7 networks in table master4\n",
        7,
    ),
]


@pytest.mark.parametrize(
    "tag,description,parse,text,expected", BIRD_CASES, ids=[f"{c[0]}: {c[1]}" for c in BIRD_CASES]
)
def test_bird_parse(tag, description, parse, text, expected):
    assert parse(text) == expected


def test_pos_sample_loop_writes_wall_clock(tmp_path):
    """pos: the sampler writes `count` JSON lines stamped with the wall clock."""
    out = tmp_path / "s.jsonl"
    before = time.time()
    probe.sample_loop(out, 0.01, sampler=lambda: {"locrib": 1}, count=3)
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(lines) == 3 and all(before - 0.001 <= r["t"] <= time.time() + 1 for r in lines)


class FakeVty(threading.Thread):
    """A daemon vty socket: answers each NUL-terminated command with a scripted reply."""

    def __init__(self, path, replies, chunk=None, close_after=None):
        super().__init__(daemon=True)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(path))
        self.listener.listen(4)
        self.replies = replies
        self.chunk = chunk  # send replies in pieces of this many bytes
        self.close_after = close_after  # close the connection after N commands
        self.commands = []
        self.connections = 0

    def run(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            with conn:
                buf = b""
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    buf += data
                    while b"\0" in buf:
                        command, buf = buf.split(b"\0", 1)
                        self.commands.append(command.decode())
                        reply = self.replies.get(command.decode(), "").encode() + b"\0\0\0\0"
                        step = self.chunk or len(reply)
                        for i in range(0, len(reply), step):
                            conn.sendall(reply[i : i + step])
                            time.sleep(0.001)
                        if self.close_after and len(self.commands) % self.close_after == 0:
                            break
                    else:
                        continue
                    break


def fake(tmp_path, replies, **kw):
    server = FakeVty(tmp_path / "bgpd.vty", replies, **kw)
    server.start()
    return server, probe.Vty("bgpd", directory=str(tmp_path), timeout=5)


def test_pos_vty_json(tmp_path):
    """pos: a JSON reply is parsed; one connection serves many commands."""
    server, client = fake(tmp_path, {"show x json": '{"ribCount": 7}'})
    assert [client.json("show x json")["ribCount"] for _ in range(3)] == [7, 7, 7]
    assert server.connections == 1 and server.commands == ["show x json"] * 3


def test_corner_vty_reply_in_pieces(tmp_path):
    """corner: the reply and its terminator arrive split over many reads."""
    _server, client = fake(tmp_path, {"c": '{"a": "' + "x" * 5000 + '"}'}, chunk=3)
    assert client.json("c")["a"] == "x" * 5000


def test_neg_vty_no_daemon(tmp_path):
    """neg: no socket (daemon down): empty result, no exception."""
    client = probe.Vty("bgpd", directory=str(tmp_path), timeout=1)
    assert client.json("show x json") == {}


def test_corner_vty_reconnects(tmp_path):
    """corner: the daemon drops the connection; the next command reconnects."""
    server, client = fake(tmp_path, {"c": '{"n": 1}'}, close_after=1)
    assert client.json("c") == {"n": 1}
    assert client.json("c") in ({}, {"n": 1})  # may hit the closed socket once
    assert client.json("c") == {"n": 1}
    assert server.connections >= 2
