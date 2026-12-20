"""Line-rate BGP speaker: OPEN, capabilities, KEEPALIVE, then the stream.

Sends pre-generated UPDATE streams (gen.py output) as fast as the peer
reads them, keeping the session alive with KEEPALIVEs sent only between
messages. The first stream goes out right after the session is up; each
further --stream is sent on SIGUSR1. The session then stays up until
SIGTERM or SIGINT, which closes it (so the DUT withdraws everything).

    replay.py --peer 10.255.1.2 --asn 65001 --router-id 10.0.0.1 \\
        --stream v4-1m --stream churn

Exit status: 0 done, 1 session or peer error, 2 usage.
"""

import argparse
import select
import signal
import socket
import struct
import sys
import threading
import time

try:
    from . import codec
except ImportError:  # run as a script
    import codec


class SessionError(Exception):
    pass


class Result:
    def __init__(self, code, message="", sent=0):
        self.code = code
        self.message = message
        self.sent = sent

    def __repr__(self):
        return f"Result({self.code}, {self.message!r}, sent={self.sent})"


class Speaker:
    def __init__(
        self,
        peer,
        port=179,
        asn=65001,
        router_id="10.0.0.1",
        hold=180,
        ext_msg=False,
        retries=30,
        retry_delay=1.0,
        sndbuf=None,
        clock=time.monotonic,
        log=None,
    ):
        self.peer = peer
        self.port = port
        self.asn = asn
        self.router_id = router_id
        self.hold = hold
        self.ext_msg = ext_msg
        self.retries = retries
        self.retry_delay = retry_delay
        self.sndbuf = sndbuf
        self.clock = clock
        self.log = log or (lambda msg: print(f"replay.py: {msg}", file=sys.stderr, flush=True))
        self.sock = None
        self.sent = 0
        self.buffer = b""
        self.peer_open = None
        self.last_keepalive = 0.0
        self.stop = threading.Event()
        self.next_stream = threading.Event()

    # --- connection ---------------------------------------------------------

    def connect(self):
        last = None
        for _ in range(max(1, self.retries)):
            try:
                sock = socket.socket(socket.AF_INET6 if ":" in self.peer else socket.AF_INET)
                if self.sndbuf:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, self.sndbuf)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(10)
                try:
                    sock.connect((self.peer, self.port))
                except OSError:
                    sock.close()
                    raise
                sock.settimeout(None)
                self.sock = sock
                return
            except OSError as error:
                last = error
                time.sleep(self.retry_delay)
        raise SessionError(
            f"connect to {self.peer}:{self.port} failed after {self.retries} tries: {last}"
        )

    def send(self, data):
        try:
            self.sock.sendall(data)
        except OSError as error:
            raise SessionError(f"peer closed the session: {error}") from error
        self.sent += len(data)

    def send_keepalive(self):
        self.send(codec.keepalive())
        self.last_keepalive = self.clock()

    def read_message(self, timeout):
        """Return (type, body) or None on timeout."""
        deadline = time.monotonic() + timeout
        while True:
            if len(self.buffer) >= codec.HEADER:
                (length,) = struct.unpack_from("!H", self.buffer, 16)
                if len(self.buffer) >= length:
                    raw, self.buffer = self.buffer[:length], self.buffer[length:]
                    return raw[18], raw[codec.HEADER :]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            ready, _, _ = select.select([self.sock], [], [], remaining)
            if not ready:
                return None
            try:
                chunk = self.sock.recv(65536)
            except OSError as error:
                raise SessionError(f"peer closed the session: {error}") from error
            if not chunk:
                raise SessionError("peer closed the session")
            self.buffer += chunk

    def handle(self, msg):
        msg_type, body = msg
        if msg_type == codec.NOTIFICATION:
            code, subcode = body[0], body[1]
            raise SessionError(f"peer sent NOTIFICATION code {code} subcode {subcode}")
        return msg_type

    def poll_peer(self):
        """Handle whatever the peer sent, without blocking."""
        while True:
            msg = self.read_message(0)
            if msg is None:
                return
            self.handle(msg)

    # --- session ------------------------------------------------------------

    def establish(self):
        self.connect()
        self.send(
            codec.open_msg(
                self.asn, self.router_id, self.hold, codec.default_caps(self.asn, self.ext_msg)
            )
        )
        deadline = time.monotonic() + 30
        while self.peer_open is None:
            msg = self.read_message(max(0.1, deadline - time.monotonic()))
            if msg is None:
                raise SessionError("no OPEN from peer")
            if self.handle(msg) == codec.OPEN:
                self.peer_open = codec.decode_open(msg[1])
        codes = {code for code, _ in self.peer_open["caps"]}
        if codec.CAP_AS4 not in codes:
            self.send(codec.notification(2, 7))  # OPEN error: unsupported capability
            raise SessionError("peer lacks capability 65 (4-octet AS numbers)")
        self.hold = min(self.hold, self.peer_open["hold"]) if self.peer_open["hold"] else self.hold
        self.send_keepalive()
        while True:
            msg = self.read_message(max(0.1, deadline - time.monotonic()))
            if msg is None:
                raise SessionError("no KEEPALIVE from peer")
            if self.handle(msg) == codec.KEEPALIVE:
                return

    def keepalive_due(self):
        return self.hold and self.clock() - self.last_keepalive >= self.hold / 3

    def stream(self, data):
        """Send one stream message by message; KEEPALIVEs only in between."""
        for _type, _body, raw in codec.split_messages(data):
            if self.stop.is_set():
                return
            if self.keepalive_due():
                self.send_keepalive()
            self.poll_peer()
            self.send(raw)

    def idle(self, until):
        """Keep the session up until until() is true or stop is set."""
        while not self.stop.is_set() and not until():
            if self.keepalive_due():
                self.send_keepalive()
            msg = self.read_message(0.2)
            if msg is not None:
                self.handle(msg)

    def run(self, streams, linger=True):
        try:
            self.establish()
            self.log(f"session up with AS{self.peer_open['asn']}")
            for i, data in enumerate(streams):
                if i:
                    self.next_stream.clear()
                    self.idle(self.next_stream.is_set)
                    if self.stop.is_set():
                        break
                start = self.sent
                self.stream(data)
                self.log(f"stream {i}: {self.sent - start} bytes sent")
            if linger:
                self.idle(lambda: False)
            return Result(0, "done", self.sent)
        except SessionError as error:
            return Result(1, str(error), self.sent)
        finally:
            if self.sock is not None:
                self.sock.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--peer", required=True)
    ap.add_argument("--port", type=int, default=179)
    ap.add_argument("--asn", type=int, default=65001)
    ap.add_argument("--router-id", default="10.0.0.1")
    ap.add_argument("--hold", type=int, default=180)
    ap.add_argument("--ext-msg", action="store_true")
    ap.add_argument("--retries", type=int, default=60)
    ap.add_argument("--stream", action="append", default=[], required=True)
    ap.add_argument("--no-linger", action="store_true", help="exit after the last stream")
    args = ap.parse_args(argv)
    if args.hold and args.hold < 3:
        ap.error("--hold must be 0 or >= 3")
    streams = []
    for path in args.stream:
        with open(path, "rb") as f:
            streams.append(f.read())
    speaker = Speaker(
        args.peer, args.port, args.asn, args.router_id, args.hold, args.ext_msg, args.retries
    )
    signal.signal(signal.SIGUSR1, lambda *_: speaker.next_stream.set())
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: speaker.stop.set())
    result = speaker.run(streams, linger=not args.no_linger)
    print(f"replay.py: {result.message}; {result.sent} bytes sent", file=sys.stderr)
    return result.code


if __name__ == "__main__":
    raise SystemExit(main())
