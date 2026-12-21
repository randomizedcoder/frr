"""Guest agent writes (nix/microvm/agent.py): a whole response per request."""

import pytest
from agent import write_all

KIB = 1024


class Port:
    """A virtio console port that takes at most `limit` bytes per write."""

    def __init__(self, limit, stall_after=None):
        self.limit = limit
        self.stall_after = stall_after
        self.data = bytearray()
        self.writes = 0

    def write(self, view):
        self.writes += 1
        if self.stall_after is not None and self.writes > self.stall_after:
            return 0
        chunk = bytes(view[: self.limit])
        self.data += chunk
        return len(chunk)


# (tag, description, size, limit, stall_after, expected writes or error substring)
CASES = [
    ("pos", "small reply in one write", 100, 32 * KIB, None, 1),
    ("bound", "exactly one port buffer", 32 * KIB, 32 * KIB, None, 1),
    ("bound", "one byte over a port buffer", 32 * KIB + 1, 32 * KIB, None, 2),
    ("pos", "200 KiB of samples (the 1M-route withdraw case)", 200 * KIB, 32 * KIB, None, 7),
    ("corner", "empty reply writes nothing", 0, 32 * KIB, None, 0),
    ("neg", "port stops accepting bytes", 100 * KIB, 32 * KIB, 1, "accepted no bytes"),
]


@pytest.mark.parametrize(
    "tag,description,size,limit,stall_after,expected",
    CASES,
    ids=[f"{c[0]}: {c[1]}" for c in CASES],
)
def test_write_all(tag, description, size, limit, stall_after, expected):
    data = bytes(i % 251 for i in range(size))
    port = Port(limit, stall_after)
    if isinstance(expected, str):
        with pytest.raises(OSError, match=expected):
            write_all(port, data)
        return
    write_all(port, data)
    assert bytes(port.data) == data
    assert port.writes == expected
