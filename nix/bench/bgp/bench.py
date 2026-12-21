"""BGP benchmark lab test: feeders -> DUT -> sink (plan doc §4.4).

Phases, each timed on the host clock:

    sessions   DUT-sink session up; probes start on the DUT and the sink
    load       T0, then every feeder replays its stream to the DUT
    converge   Loc-RIB, FIB and sink counts reach `count` and hold; the
               next phase waits for both the sink and the DUT's FIB
    churn      one feeder withdraws `churn` prefixes, then re-announces them
    withdraw   every feeder closes its session; the sink count drops to 0

The probes stamp samples with the guest clock; each guest's offset to the
host clock is measured over the agent (lowest round trip of a few reads),
so the sink and the DUT samples line up.

Writes result.json (fields of plan doc §4.4) plus the raw samples into the
evidence directory. With BENCH_PERF=1 in the environment, perf records
the DUT's BGP daemon from T0 to convergence and perf-report.txt is saved.

lab.extra (from nix/bench/bgp/default.nix): scenario, dut, daemon (frr or
bird), rev, count, churn, timeout, interval, stable, tools, feeders
[{node, peer, asn, routerId, streams}], sink {node, dutAddress}.
"""

import json
import os
import sys
import time
from pathlib import Path

try:
    from probe import bird_protocol_routes, converged
except ImportError:  # in the runner, run() adds the tools path first
    bird_protocol_routes = converged = None

PATH = "PATH=/run/current-system/sw/bin:/run/wrappers/bin"
SAMPLES = "/tmp/samples.jsonl"


# --- pure helpers (unit tested) ----------------------------------------------


def offset_of(readings):
    """Guest clock minus host clock, from [(host_before, guest, host_after)].

    Uses the reading with the shortest round trip; the guest read is taken
    to happen halfway through it.
    """
    before, guest, after = min(readings, key=lambda r: r[2] - r[0])
    return guest - (before + after) / 2


def to_host(samples, offset):
    return [{**s, "t": s["t"] - offset} for s in samples]


def series(samples, value):
    """[(t, value(sample))], skipping samples where value() is None."""
    out = []
    for s in samples:
        v = value(s)
        if v is not None:
            out.append((s["t"], v))
    return out


def phase_time(points, target, start, end=None, stable_s=2.0, max_gap_s=2.0):
    """Seconds from start until points reach target and hold, or None.

    Only points in [start, end) count, so a later phase that returns to
    the same count is not mistaken for this one.
    """
    window = [(t - start, v) for t, v in points if t >= start and (end is None or t < end)]
    result = converged(window, target, stable_s=stable_s, max_gap_s=max_gap_s)
    return None if result.timeout else round(result.t, 3)


def usage_at(samples, daemon, t, before=True):
    """The daemon's {cpu_s, rss} at the last sample <= t (before) or first >= t."""
    picked = None
    for s in samples:
        if s.get(daemon) is None:
            continue
        if before and s["t"] <= t:
            picked = s[daemon]
        if not before and s["t"] >= t:
            return s[daemon]
    return picked


def peak_rss(samples, daemon, start, end):
    values = [
        s[daemon]["rss"]
        for s in samples
        if s.get(daemon) and s[daemon].get("rss") and start <= s["t"] <= end
    ]
    return max(values) if values else None


def summarize(dut, sink, marks, count, churn, stable_s=2.0):
    """result.json metrics from host-clock samples and phase marks.

    marks: {t0, churn_w, churn_a, withdraw, end}; churn_* may be None.
    """
    t0, tw, ta, tx = marks["t0"], marks.get("churn_w"), marks.get("churn_a"), marks["withdraw"]
    load_end = tw or tx
    sink_pts = series(sink, lambda s: sum(s.get("pfx_rcd", {}).values()))
    t_sink = phase_time(sink_pts, count, t0, load_end, stable_s)
    t_locrib = phase_time(series(dut, lambda s: s.get("locrib")), count, t0, load_end, stable_s)
    t_fib = phase_time(series(dut, lambda s: s.get("fib")), count, t0, load_end, stable_s)
    done = [t for t in (t_sink, t_locrib, t_fib) if t is not None]
    cpu_s = None
    if t_sink is not None:
        start = usage_at(dut, "bgpd", t0)
        end = usage_at(dut, "bgpd", t0 + max(done), before=False)
        if start and end:
            cpu_s = round(end["cpu_s"] - start["cpu_s"], 3)
    churn_t = None
    if churn and tw is not None and ta is not None:
        down = phase_time(sink_pts, count - churn, tw, ta, stable_s)
        up = phase_time(sink_pts, count, ta, tx, stable_s)
        if down is not None and up is not None:
            churn_t = round(down + up, 3)
    preload = usage_at(dut, "bgpd", t0)
    after = usage_at(dut, "bgpd", marks["end"])
    return {
        "t_locrib": t_locrib,
        "t_fib": t_fib,
        "t_sink": t_sink,
        "cpu_s": cpu_s,
        "churn_t": churn_t,
        "withdraw_t": phase_time(sink_pts, 0, tx, None, stable_s),
        "peak_rss_bgpd": peak_rss(dut, "bgpd", t0, tx),
        "peak_rss_zebra": peak_rss(dut, "zebra", t0, tx),
        "rss_preload_bgpd": preload and preload["rss"],
        "rss_after_bgpd": after and after["rss"],
    }


# --- guest plumbing ----------------------------------------------------------


def clock_offset(guest, reads=5):
    readings = []
    for _ in range(reads):
        before = time.time()
        guest_t = float(guest.succeed("date +%s.%N"))
        readings.append((before, guest_t, time.time()))
    return offset_of(readings)


def sink_count(sink, dut_address):
    data = json.loads(sink.vtysh("show bgp ipv4 unicast summary json") or "{}")
    peer = data.get("peers", {}).get(dut_address, {})
    if peer.get("state") != "Established":
        return None
    return peer.get("pfxRcd", 0)


def updates_received(sink, dut_address):
    data = json.loads(sink.vtysh(f"show bgp neighbors {dut_address} json") or "{}")
    return data.get(dut_address, {}).get("messageStats", {}).get("updatesRecv")


def dut_fib(dut, daemon):
    """Routes the DUT's BGP daemon has installed in the kernel (zebra FIB or BIRD kernel4)."""
    if daemon == "bird":
        return bird_protocol_routes(
            dut.succeed("birdc -s /run/bird.ctl show protocols all kernel4")
        )[1]
    data = json.loads(dut.vtysh("show ip route summary json") or "{}")
    return sum(r.get("fib", 0) for r in data.get("routes", []) if r.get("type") in ("ebgp", "ibgp"))


def wait_fib(dut, daemon, target, timeout):
    def check():
        n = dut_fib(dut, daemon)
        assert n == target, f"FIB: DUT has {n} of {target} routes installed"

    wait_for(check, timeout=timeout, interval=1)  # noqa: F821 (injected by runner.py)
    print(f"FIB: DUT at {target}", flush=True)


def wait_count(sink, dut_address, target, timeout, label):
    def check():
        n = sink_count(sink, dut_address)
        assert n == target, f"{label}: sink has {n} of {target} prefixes"

    wait_for(check, timeout=timeout, interval=1)  # noqa: F821 (injected by runner.py)
    print(f"{label}: sink at {target}", flush=True)


def unit(guest, name, command):
    guest.succeed(f"systemd-run --unit={name} --collect --setenv={PATH} {command}")


def wait_sampling(guest, timeout):
    """Two samples on file, so cpu_s has a reading before T0 even when the probe is slow."""

    def check():
        n = int(guest.succeed(f"cat {SAMPLES} 2>/dev/null | wc -l").strip() or 0)
        assert n >= 2, f"probe: {n} sample(s) on {guest.name}"

    wait_for(check, timeout=timeout, interval=0.5)  # noqa: F821 (injected by runner.py)


def read_samples(guest):
    text = guest.execute(f"cat {SAMPLES}", timeout=60, check=False)["stdout"]
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def run(lab):
    ex = lab.extra
    sys.path.insert(0, ex["tools"])
    global converged, bird_protocol_routes
    from probe import bird_protocol_routes, converged

    tools, daemon, count, churn = ex["tools"], ex["daemon"], ex["count"], ex["churn"]
    stable, interval, timeout = ex["stable"], ex["interval"], ex["timeout"]
    dut, sink = lab["dut"], lab[ex["sink"]["node"]]
    dut_address = ex["sink"]["dutAddress"]
    feeders = [(lab[f["node"]], f) for f in ex["feeders"]]
    perf = os.environ.get("BENCH_PERF") == "1"
    host_load = os.getloadavg()[0]

    # sessions
    wait_count(sink, dut_address, 0, 180, "sessions")
    offsets = {"dut": clock_offset(dut), "sink": clock_offset(sink)}
    probe = f"python3 {tools}/probe.py sample --out {SAMPLES} --interval {interval}"
    bird_feeders = " ".join(f"--feeder {f['node']}" for _g, f in feeders)
    unit(dut, "probe", f"{probe} --daemon {daemon} {bird_feeders if daemon == 'bird' else ''}")
    unit(sink, "probe", f"{probe} --daemon frr")
    process = "bird" if daemon == "bird" else "bgpd"
    if perf:
        unit(dut, "perf", f"perf record -g -o /tmp/perf.data -p $(pidof {process})")
    updates_before = updates_received(sink, dut_address)
    wait_sampling(dut, 30)
    wait_sampling(sink, 30)

    # load
    marks = {"t0": time.time()}
    for guest, f in feeders:
        streams = " ".join(f"--stream {s}" for s in f["streams"])
        unit(
            guest,
            "replay",
            f"python3 {tools}/nlri/replay.py --peer {f['peer']} --asn {f['asn']} "
            f"--router-id {f['routerId']} {streams}",
        )
    print(f"load: {len(feeders)} feeder(s) streaming {count} prefixes", flush=True)

    # converge: the sink has every prefix and the DUT has installed them all
    wait_count(sink, dut_address, count, timeout, "converge")
    wait_fib(dut, daemon, count, timeout)
    time.sleep(stable + 3 * interval)
    updates_out = updates_received(sink, dut_address)
    if perf:
        dut.succeed(
            "systemctl kill -s INT perf; while systemctl -q is-active perf; do sleep 0.2; done"
        )
        report = dut.execute(
            "perf report -i /tmp/perf.data --stdio --no-children --percent-limit 0.5 | head -n 3000",
            timeout=120,
            check=False,
        )
        (lab.output / "perf-report.txt").write_text(report["stdout"] + report["stderr"])

    # churn: the first feeder withdraws, then re-announces, its first `churn` prefixes
    if churn:
        first = feeders[0][0]
        marks["churn_w"] = time.time()
        first.succeed("systemctl kill -s USR1 replay")
        wait_count(sink, dut_address, count - churn, timeout, "churn withdraw")
        time.sleep(stable + 3 * interval)
        marks["churn_a"] = time.time()
        first.succeed("systemctl kill -s USR1 replay")
        wait_count(sink, dut_address, count, timeout, "churn announce")
        time.sleep(stable + 3 * interval)

    # withdraw-all: every feeder session goes down
    marks["withdraw"] = time.time()
    for guest, _f in feeders:
        guest.succeed("systemctl stop replay")
    wait_count(sink, dut_address, 0, timeout, "withdraw")
    wait_fib(dut, daemon, 0, timeout)
    time.sleep(stable + 3 * interval)
    marks["end"] = time.time()

    for guest in (dut, sink):
        guest.execute("systemctl stop probe", check=False)
    dut_samples = to_host(read_samples(dut), offsets["dut"])
    sink_samples = to_host(read_samples(sink), offsets["sink"])
    for name, samples in (("dut", dut_samples), ("sink", sink_samples)):
        with (lab.output / f"samples-{name}.jsonl").open("w") as f:
            f.writelines(json.dumps(s) + "\n" for s in samples)

    metrics = summarize(dut_samples, sink_samples, marks, count, churn, stable)
    result = {
        "scenario": ex["scenario"],
        "dut": ex["dut"],
        "rev": ex["rev"],
        **metrics,
        "updates_out": None
        if None in (updates_out, updates_before)
        else updates_out - updates_before,
        "host_load": host_load,
        "clock_offsets": offsets,
        "marks": marks,
    }
    (Path(lab.output) / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k not in ("marks",)}), flush=True)
    missing = [
        k for k in ("t_sink", "t_locrib", "t_fib", "cpu_s", "withdraw_t") if result[k] is None
    ]
    assert not missing, f"no value for {missing}; see samples-*.jsonl"
