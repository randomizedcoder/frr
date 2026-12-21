"""bgp/bench.py: clock offset and result metrics from samples (no VM)."""

import bench
import pytest


def test_pos_offset_uses_shortest_round_trip():
    """pos: the reading with the shortest round trip wins; guest read at its midpoint."""
    readings = [(100.0, 105.9, 100.4), (101.0, 106.05, 101.1), (102.0, 107.5, 103.0)]
    assert bench.offset_of(readings) == pytest.approx(5.0)


def frr(t, locrib, fib, cpu, rss):
    return {
        "t": t,
        "locrib": locrib,
        "fib": fib,
        "bgpd": {"cpu_s": cpu, "rss": rss},
        "zebra": {"cpu_s": 0.0, "rss": 1},
    }


def sink(t, n):
    return {"t": t, "pfx_rcd": {"10.255.2.1": n}}


# A 1000-prefix run, samples every 0.5 s: load at t0=10, Loc-RIB at 12, FIB
# and sink at 13; churn of 100 from 20 (down at 21) and 25 (up at 26);
# withdraw-all from 30 (sink 0 at 31).
COUNT, CHURN = 1000, 100
MARKS = {"t0": 10.0, "churn_w": 20.0, "churn_a": 25.0, "withdraw": 30.0, "end": 35.0}


def dut_samples():
    out = []
    for i in range(14, 80):
        t = i / 2
        locrib = 0 if t < 10.5 else (500 if t < 12 else COUNT)
        fib = 0 if t < 10.5 else (400 if t < 13 else COUNT)
        if t >= 31:
            locrib = fib = 0
        cpu = min(max(t - 10, 0), 3) * 1.0 + (1.0 if t >= 31 else 0)
        rss = 100 + (900 if 12 <= t < 31 else 0)
        out.append(frr(t, locrib, fib, cpu, rss))
    return out


def sink_samples(skip=()):
    out = []
    for i in range(14, 80):
        t = i / 2
        n = 0 if t < 11 else (600 if t < 13 else COUNT)
        if 21 <= t < 26:
            n = COUNT - CHURN
        if t >= 31:
            n = 0
        if t not in skip:
            out.append(sink(t, n))
    return out


def test_pos_summarize_all_phases():
    """pos: every phase is timed from its own mark; CPU from T0 to the last convergence."""
    m = bench.summarize(dut_samples(), sink_samples(), MARKS, COUNT, CHURN)
    assert (m["t_locrib"], m["t_fib"], m["t_sink"]) == (2.0, 3.0, 3.0)
    assert m["cpu_s"] == 3.0
    assert m["churn_t"] == 2.0  # 1 s down + 1 s up
    assert m["withdraw_t"] == 1.0
    assert m["peak_rss_bgpd"] == 1000 and m["rss_preload_bgpd"] == 100
    assert m["rss_after_bgpd"] == 100


def test_neg_sink_never_converges():
    """neg: the sink stops short of the count: t_sink and cpu_s are None, not a number."""
    short = [
        {**s, "pfx_rcd": {"p": min(s["pfx_rcd"]["10.255.2.1"], COUNT - 1)}} for s in sink_samples()
    ]
    m = bench.summarize(dut_samples(), short, MARKS, COUNT, CHURN)
    assert m["t_sink"] is None and m["cpu_s"] is None


def test_corner_churn_back_at_count_is_not_the_load():
    """corner: the sink returns to the count after churn; t_sink still comes from the load."""
    m = bench.summarize(dut_samples(), sink_samples(), {**MARKS}, COUNT, CHURN)
    assert m["t_sink"] == 3.0


def test_corner_no_churn():
    """corner: churn 0: churn_t None, load window runs to the withdraw mark."""
    marks = {k: v for k, v in MARKS.items() if not k.startswith("churn")}
    samples = [s if not 20 <= s["t"] < 30 else sink(s["t"], COUNT) for s in sink_samples()]
    m = bench.summarize(dut_samples(), samples, marks, COUNT, 0)
    assert m["churn_t"] is None and m["t_sink"] == 3.0


def test_corner_probe_gap_in_withdraw():
    """corner: a 3 s probe stall right after the sink reaches 0: not counted as stable."""
    gap = {31.5, 32.0, 32.5, 33.0, 33.5}
    m = bench.summarize(dut_samples(), sink_samples(skip=gap), MARKS, COUNT, CHURN)
    assert m["withdraw_t"] == 4.0  # the stable run starts after the gap
