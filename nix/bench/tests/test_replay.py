"""Table 1.2: the replay speaker, against an in-process fake BGP peer."""

import itertools
import socket
import struct
import threading
import time

import pytest

from nlri import codec, gen
from nlri.replay import Speaker


class FakePeer(threading.Thread):
    """One-connection BGP peer on 127.0.0.1 with scripted behaviour.

    mode: accept | notify | no_as4 | close_half | slow
    """

    def __init__(self, mode="accept", hold=180, stream_len=0, rcvbuf=None, rate=None):
        super().__init__(daemon=True)
        self.mode = mode
        self.hold = hold
        self.stream_len = stream_len
        self.rate = rate  # bytes per second for "slow"
        self.listener = socket.socket()
        if rcvbuf:
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.received = bytearray()
        self.arrivals = []  # (time, type) per message after the handshake
        self.error = None

    def recv_exact(self, conn, n):
        data = b""
        while len(data) < n:
            chunk = conn.recv(n - len(data))
            if not chunk:
                raise EOFError
            data += chunk
        return data

    def recv_msg(self, conn):
        header = self.recv_exact(conn, codec.HEADER)
        (length,) = struct.unpack_from("!H", header, 16)
        return header + self.recv_exact(conn, length - codec.HEADER)

    def run(self):
        try:
            conn, _ = self.listener.accept()
            with conn:
                self.serve(conn)
        except EOFError:
            pass
        except Exception as error:  # noqa: BLE001 (surfaced by the test)
            self.error = error
        finally:
            self.listener.close()

    def serve(self, conn):
        speaker_open = self.recv_msg(conn)
        assert speaker_open[18] == codec.OPEN
        if self.mode == "notify":
            conn.sendall(codec.notification(6, 2))
            return
        caps = codec.default_caps(65002)
        if self.mode == "no_as4":
            caps = [c for c in caps if c[0] != codec.CAP_AS4]
        conn.sendall(codec.open_msg(65002, "10.0.0.2", self.hold, caps))
        conn.sendall(codec.keepalive())
        start = time.monotonic()
        while True:
            if self.mode == "close_half" and len(self.received) >= self.stream_len // 2:
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                return
            if self.mode == "slow":
                due = start + len(self.received) / self.rate
                time.sleep(max(0, due - time.monotonic()))
            raw = self.recv_msg(conn)
            self.received += raw
            self.arrivals.append((time.monotonic(), raw[18]))


def stream_bytes(peer):
    """What the peer got after the handshake, minus KEEPALIVEs."""
    return b"".join(
        raw for t, _b, raw in codec.split_messages(bytes(peer.received)) if t != codec.KEEPALIVE
    )


def start(peer):
    peer.start()
    return peer


def speaker(peer, **kw):
    return Speaker("127.0.0.1", peer.port, retries=3, retry_delay=0.05, log=lambda _m: None, **kw)


SMALL = gen.generate(gen.Params(count=5000))
BIG = gen.generate(gen.Params(count=200000, attr_sets=20000))


def test_pos_handshake_then_stream():
    """pos: handshake, then stream: bytes received = stream size."""
    peer = start(FakePeer("accept"))
    result = speaker(peer).run([SMALL], linger=False)
    peer.join(5)
    assert result.code == 0, result
    assert stream_bytes(peer) == SMALL


def test_pos_second_stream_on_signal():
    """pos: a second stream goes out only when next_stream is set."""
    peer = start(FakePeer("accept"))
    sp = speaker(peer)
    second = gen.generate(gen.Params(count=10, seed=9))
    threading.Timer(0.5, sp.next_stream.set).start()
    result = sp.run([SMALL, second], linger=False)
    peer.join(5)
    assert result.code == 0, result
    assert stream_bytes(peer) == SMALL + second


@pytest.mark.parametrize(
    "description,mode,expected",
    [
        ("peer sends NOTIFICATION Cease/2", "notify", "NOTIFICATION code 6 subcode 2"),
        ("peer lacks 4-byte AS", "no_as4", "capability 65"),
    ],
    ids=["neg: peer sends NOTIFICATION", "neg: peer lacks 4-byte AS"],
)
def test_neg_peer_rejects(description, mode, expected):
    peer = start(FakePeer(mode))
    result = speaker(peer).run([SMALL], linger=False)
    peer.join(5)
    assert result.code == 1 and expected in result.message, result
    kinds = [t for t, _b, _r in codec.split_messages(bytes(peer.received))]
    assert codec.UPDATE not in kinds  # aborted before streaming


def test_neg_connection_refused():
    """neg: no listener: exit 1 after the retry budget."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    started = time.monotonic()
    result = Speaker("127.0.0.1", port, retries=3, retry_delay=0.05, log=lambda _m: None).run(
        [SMALL], linger=False
    )
    assert result.code == 1 and "after 3 tries" in result.message
    assert time.monotonic() - started >= 0.15


def test_bound_hold_shorter_than_stream():
    """bound: hold 3 s, a throttled peer: KEEPALIVEs between messages; session stays up."""
    rate = 300_000
    peer = start(FakePeer("slow", hold=3, rcvbuf=8192, rate=rate))
    result = speaker(peer, hold=3, sndbuf=8192).run([BIG], linger=False)
    peer.join(30)
    assert result.code == 0, result
    assert stream_bytes(peer) == BIG  # every KEEPALIVE fell on a message boundary
    duration = len(BIG) / rate
    assert duration > 3
    keepalives = [t for t, kind in peer.arrivals if kind == codec.KEEPALIVE]
    assert len(keepalives) >= int(duration) - 1
    gaps = [b - a for a, b in itertools.pairwise(keepalives)]
    assert max(gaps) < 3


def test_corner_short_writes():
    """corner: SO_SNDBUF 4 KiB: the peer reassembles an identical stream."""
    peer = start(FakePeer("accept"))
    result = speaker(peer, sndbuf=4096).run([BIG], linger=False)
    peer.join(10)
    assert result.code == 0, result
    assert stream_bytes(peer) == BIG


def test_corner_peer_closes_mid_stream():
    """corner: the peer closes at 50%: exit 1 with the bytes sent reported."""
    peer = start(FakePeer("close_half", stream_len=len(BIG), rcvbuf=8192))
    result = speaker(peer, sndbuf=8192).run([BIG], linger=True)
    peer.join(10)
    assert result.code == 1 and "closed" in result.message, result
    assert len(BIG) // 2 <= result.sent < len(BIG)
