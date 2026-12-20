"""Table 1.5: runner load guard and CPU pinning (nix/microvm/hostguard.py)."""

import pytest

from hostguard import GuardError, check_load, parse_cpus

# (tag, description, load1, nproc, force, expected ok, expected reason substring)
LOAD_CASES = [
    ("pos", "quiet host", 2.0, 24, False, True, "load 2.00"),
    ("neg", "busy host", 100.0, 24, False, False, "--force"),
    ("bound", "load exactly nproc/2", 12.0, 24, False, True, "<= 12"),
    ("bound", "load just above nproc/2", 12.01, 24, False, False, "above"),
    ("corner", "--force on a busy host", 100.0, 24, True, True, "forced"),
]


@pytest.mark.parametrize(
    "tag,description,load1,nproc,force,ok,reason",
    LOAD_CASES,
    ids=[f"{c[0]}: {c[1]}" for c in LOAD_CASES],
)
def test_check_load(tag, description, load1, nproc, force, ok, reason):
    got_ok, got_reason = check_load(load1, nproc, force)
    assert got_ok == ok and reason in got_reason


# (tag, description, spec, nproc, expected list or error substring)
CPU_CASES = [
    ("pos", "range and single CPU", "0-3,8", 24, [0, 1, 2, 3, 8]),
    ("bound", "last CPU on the host", "23", 24, [23]),
    ("corner", "list beyond nproc", "0-63", 24, "CPU 63 does not exist"),
    ("neg", "not a number", "a-b", 24, "not a CPU"),
    ("neg", "reversed range", "5-2", 24, "bad range"),
    ("neg", "empty element", "1,,2", 24, "empty"),
]


@pytest.mark.parametrize(
    "tag,description,spec,nproc,expected", CPU_CASES, ids=[f"{c[0]}: {c[1]}" for c in CPU_CASES]
)
def test_parse_cpus(tag, description, spec, nproc, expected):
    if isinstance(expected, str):
        with pytest.raises(GuardError, match=expected):
            parse_cpus(spec, nproc)
    else:
        assert parse_cpus(spec, nproc) == expected
