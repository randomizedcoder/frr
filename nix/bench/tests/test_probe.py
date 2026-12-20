"""Table 1.3: the convergence detector, a pure function over samples."""

import pytest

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
