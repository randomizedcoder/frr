"""Layer B lab test: every equivalence row (nlri/equiv.py) in one boot.

Per row: apply the row's DUT config, drive the feeders through the row's
steps, wait until the counts settle, snapshot the DUT (RIB and FIB) and
the sink (RIB), check the row's expectations, then reset (feeders stop,
config undone, sessions cleared, everything back to 0).

Writes equiv.json (per row: ok, failures, snapshot summaries) and
<row>-<role>.gz (the normalised tables) into the evidence directory; the
driver (equiv_compare.py) compares two such runs.

lab.extra (from nix/bench/equiv/default.nix): dut (label), rev, tools,
streams (directory with rows.json), timeout, feeders {name: {peer, asn,
routerId, address}}, sinkAddress, sinkDutAddress, links [[node, link,
host], ...]. EQUIV_ONLY=row,row in the environment runs only those rows.
"""

import base64
import json
import os
import time
from pathlib import Path

PATH = "PATH=/run/current-system/sw/bin:/run/wrappers/bin"
STABLE_POLLS = 3


# --- pure helpers (unit tested) ----------------------------------------------


def check_expect(expect, snap, sink_updates):
    """Failures (list of str) of one row's expectations against its snapshots.

    snap: {"dut": dut summary, "sink": sink summary, "peers": {addr: state}}.
    """
    dut, sink, peers = snap["dut"], snap["sink"], snap["peers"]
    counts = {
        "dut": dut["bgp-ipv4"]["prefixes"],
        "dut6": dut["bgp-ipv6"]["prefixes"],
        "sink": sink["bgp-ipv4"]["prefixes"],
        "sink6": sink["bgp-ipv6"]["prefixes"],
        "fib": dut["fib-ipv4"]["routes"],
        "fib6": dut["fib-ipv6"]["routes"],
    }
    failures = []
    for key, value in counts.items():
        if key in expect and expect[key] != value:
            failures.append(f"{key}: {value}, expected {expect[key]}")
    for prefix in expect.get("present", []):
        afi = "ipv6" if ":" in prefix else "ipv4"
        for role, s in (("dut", dut), ("sink", sink)):
            if not s[f"bgp-{afi}"]["present"].get(prefix):
                failures.append(f"{prefix} missing on {role}")
    for prefix in expect.get("absent", []):
        afi = "ipv6" if ":" in prefix else "ipv4"
        for role, s in (("dut", dut), ("sink", sink)):
            if s[f"bgp-{afi}"]["present"].get(prefix):
                failures.append(f"{prefix} present on {role}")
    for peer in expect.get("established", []):
        if peers.get(peer) != "Established":
            failures.append(f"{peer} is {peers.get(peer)}, expected Established")
    for peer in expect.get("down", []):
        if peers.get(peer) == "Established":
            failures.append(f"{peer} is Established, expected down")
    if "best_from" in expect and dut["bgp-ipv4"]["best_from"] != expect["best_from"]:
        failures.append(f"best_from {dut['bgp-ipv4']['best_from']}, expected {expect['best_from']}")
    if "fib_multipath" in expect and dut["fib-ipv4"]["multipath"] != expect["fib_multipath"]:
        failures.append(
            f"fib_multipath {dut['fib-ipv4']['multipath']}, expected {expect['fib_multipath']}"
        )
    if "sink_updates" in expect and sink_updates != expect["sink_updates"]:
        failures.append(f"sink_updates {sink_updates}, expected {expect['sink_updates']}")
    if "sink_aspath_len" in expect and sink["bgp-ipv4"]["aspath_len"] != expect["sink_aspath_len"]:
        failures.append(
            f"sink aspath_len {sink['bgp-ipv4']['aspath_len']}, "
            f"expected {expect['sink_aspath_len']}"
        )
    return failures


def config_script(lines):
    """vtysh arguments for one config block: enter config mode, then each line."""
    args = ["-c", "configure terminal"]
    for line in lines:
        args += ["-c", line.strip()]
    return args


def prefixes_of(expect):
    return list(expect.get("present", [])) + list(expect.get("absent", []))


# --- guest plumbing ----------------------------------------------------------


def vtysh_config(guest, lines):
    if not lines:
        return
    quoted = " ".join(f"'{a}'" for a in config_script(lines))
    guest.succeed(f"vtysh {quoted}")


def counters(dut, sink, sink_address):
    """Cheap counts for polling: DUT RIB, sink RIB, DUT FIB, per AFI."""
    out = []
    for afi in ("ipv4", "ipv6"):
        d = json.loads(dut.vtysh(f"show bgp {afi} unicast summary json") or "{}")
        out.append(d.get("ribCount", 0))
        s = json.loads(sink.vtysh(f"show bgp {afi} unicast summary json") or "{}")
        out.append(s.get("peers", {}).get(sink_address, {}).get("pfxRcd", 0))
        fib = json.loads(dut.vtysh(f"show {'ip' if afi == 'ipv4' else 'ipv6'} route summary json") or "{}")
        out.append(
            sum(r.get("fib", 0) for r in fib.get("routes", []) if r.get("type") in ("ebgp", "ibgp"))
        )
    return out


def peer_states(dut):
    data = json.loads(dut.vtysh("show bgp ipv4 unicast summary json") or "{}")
    return {addr: p.get("state") for addr, p in data.get("peers", {}).items()}


def sink_updates(sink, dut_address):
    data = json.loads(sink.vtysh(f"show bgp neighbors {dut_address} json") or "{}")
    return data.get(dut_address, {}).get("messageStats", {}).get("updatesRecv", 0)


def streams_sent(guest, unit):
    """Number of streams the replay unit has finished sending, and whether it still runs."""
    log = guest.execute(f"journalctl -u {unit} --no-pager -o cat", check=False)["stdout"]
    active = guest.execute(f"systemctl -q is-active {unit}", check=False)["status"] == 0
    return log.count("bytes sent"), active


def settle(lab, state, timeout):
    """Wait until every running replay has sent what it was asked to, then for stable counts."""
    deadline = time.time() + timeout
    for feeder, (unit, wanted) in state["units"].items():
        guest = lab[feeder]
        while True:
            sent, active = streams_sent(guest, unit)
            if sent >= wanted or not active:
                break
            assert time.time() < deadline, f"settle: {feeder} sent {sent} of {wanted} streams"
            time.sleep(0.5)
    last, same = None, 0
    while same < STABLE_POLLS:
        now = counters(lab["dut"], lab["sink"], state["sink_dut_address"])
        same = same + 1 if now == last else 0
        last = now
        assert time.time() < deadline, f"settle: counts still moving at {now}"
        time.sleep(1)
    return last


def fetch(guest, path, dest):
    text = guest.execute(f"base64 -w0 {path}", timeout=120, check=False)["stdout"]
    dest.write_bytes(base64.b64decode(text))


def add_ipv6(lab, links):
    """fd00:<link>::<host>/64 next to each 10.255.<link>.<host>/30 (mkLab is IPv4 only)."""
    for node, link, host in links:
        guest = lab[node]
        dev = guest.succeed(
            f"ip -o -4 addr show | awk '$4 ~ /^10\\.255\\.{link}\\.{host}\\// {{print $2}}'"
        ).strip()
        assert dev, f"{node}: no interface with 10.255.{link}.{host}"
        guest.succeed(f"ip -6 addr add fd00:{link}::{host}/64 dev {dev} nodad")


def run_row(lab, row, streams_dir, ex, state, out_dir):
    dut, sink = lab["dut"], lab["sink"]
    sink_dut = ex["sinkDutAddress"]
    vtysh_config(dut, row["config"])
    state["units"] = {}
    mark = sink_updates(sink, sink_dut)
    starts = {}
    for step in row["steps"]:
        op = step[0]
        if op == "start":
            feeder = step[1]
            f, spec = ex["feeders"][feeder], row["feeders"][feeder]
            starts[feeder] = starts.get(feeder, 0) + 1
            unit = f"replay-{row['name']}-{feeder}-{starts[feeder]}"
            files = " ".join(f"--stream {streams_dir}/{s}" for s in spec["streams"])
            ext = " --ext-msg" if spec["ext_msg"] else ""
            dut_peer = f["peer"]
            lab[feeder].succeed(
                f"systemd-run --unit={unit} --setenv={PATH} python3 {ex['tools']}/nlri/replay.py "
                f"--peer {dut_peer} --asn {f['asn']} --router-id {f['routerId']}{ext} {files}"
            )
            state["units"][feeder] = (unit, 1)
        elif op == "next":
            unit, wanted = state["units"][step[1]]
            lab[step[1]].succeed(f"systemctl kill -s USR1 {unit}")
            state["units"][step[1]] = (unit, wanted + 1)
        elif op == "stop":
            unit, _wanted = state["units"].pop(step[1])
            lab[step[1]].execute(f"systemctl stop {unit}", check=False)
        elif op == "settle":
            settle(lab, state, ex["timeout"])
        elif op == "at_least":

            def reached(n=step[1]):
                count = counters(dut, sink, sink_dut)[0]
                assert count >= n, f"at_least: DUT has {count} of {n}"

            wait_for(reached, timeout=ex["timeout"], interval=0.2)  # noqa: F821
        elif op == "mark":
            mark = sink_updates(sink, sink_dut)
        else:
            raise ValueError(f"row {row['name']}: unknown step {step!r}")

    updates = sink_updates(sink, sink_dut) - mark
    wanted = " ".join(f"--prefix {p}" for p in prefixes_of(row["expect"]))
    snap = {"peers": peer_states(dut)}
    for role, guest in (("dut", dut), ("sink", sink)):
        path = f"/tmp/{row['name']}-{role}.gz"
        snap[role] = json.loads(
            guest.succeed(
                f"python3 {ex['tools']}/snapshot.py --role {role} --out {path} {wanted}",
                timeout=300,
            )
        )
        fetch(guest, path, out_dir / f"{row['name']}-{role}.gz")
    failures = check_expect(row["expect"], snap, updates)
    return {
        "name": row["name"],
        "tag": row["tag"],
        "description": row["description"],
        "expect": row["expect"],
        "ok": not failures,
        "failures": failures,
        "sink_updates": updates,
        "snapshot": snap,
    }


def reset(lab, row, ex, state):
    dut = lab["dut"]
    for feeder, (unit, _w) in state["units"].items():
        lab[feeder].execute(f"systemctl stop {unit}", check=False)
    state["units"] = {}
    vtysh_config(dut, row["unconfig"])
    for f in ex["feeders"].values():
        dut.execute(f"vtysh -c 'clear bgp {f['address']}'", check=False)

    def empty():
        now = counters(dut, lab["sink"], ex["sinkDutAddress"])
        assert not any(now), f"reset: counts {now}"

    wait_for(empty, timeout=ex["timeout"], interval=1)  # noqa: F821


def run(lab):
    ex = lab.extra
    streams_dir = ex["streams"]
    rows = json.loads(Path(streams_dir, "rows.json").read_text())
    only = {n for n in os.environ.get("EQUIV_ONLY", "").split(",") if n}
    out_dir = Path(lab.output)
    sink = lab["sink"]
    add_ipv6(lab, ex["links"])
    # the DUT-sink session came up before the IPv6 addresses: reset it so
    # IPv6 routes carry the new next hop
    lab["dut"].execute(f"vtysh -c 'clear bgp {ex['sinkAddress']}'", check=False)
    state = {"units": {}, "sink_dut_address": ex["sinkDutAddress"]}

    def sink_up():
        s = json.loads(sink.vtysh("show bgp ipv4 unicast summary json") or "{}")
        st = s.get("peers", {}).get(ex["sinkDutAddress"], {}).get("state")
        assert st == "Established", f"sink session {st}"

    wait_for(sink_up, timeout=180, interval=1)  # noqa: F821
    results = []
    for row in rows:
        if only and row["name"] not in only:
            continue
        print(f"row {row['name']}: {row['description']}", flush=True)
        t = time.time()
        try:
            result = run_row(lab, row, streams_dir, ex, state, out_dir)
        except AssertionError as error:
            result = {
                "name": row["name"],
                "tag": row["tag"],
                "description": row["description"],
                "ok": False,
                "failures": [str(error)],
            }
        result["seconds"] = round(time.time() - t, 1)
        results.append(result)
        verdict = "PASS" if result["ok"] else "FAIL " + "; ".join(result["failures"])
        print(f"row {row['name']}: {verdict} ({result['seconds']} s)", flush=True)
        reset(lab, row, ex, state)

    (out_dir / "equiv.json").write_text(
        json.dumps({"dut": ex["dut"], "rev": ex["rev"], "rows": results}, indent=1) + "\n"
    )
    failed = [r["name"] for r in results if not r["ok"]]
    assert not failed, f"rows failed: {failed}"
