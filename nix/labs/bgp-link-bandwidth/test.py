import json
import re
import struct
import time


def wait_for(assertion, timeout=120):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            return assertion()
        except (AssertionError, KeyError, ValueError, RuntimeError) as error:
            last_error = error
            time.sleep(1)
    raise AssertionError(f"convergence timed out: {last_error}")


def objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from objects(child)


def encoded_bandwidth(route):
    return int(struct.unpack("!f", struct.pack("!f", route["bytesPerSecond"]))[0])


def check_neighbors(guests, topology):
    summary = json.loads(guests["frr"].succeed("vtysh -c 'show bgp ipv4 unicast summary json'"))
    peer = summary["peers"][topology["gobgp"]["address"]]
    assert peer["state"] == "Established", peer
    assert peer["remoteAs"] == topology["gobgp"]["asn"], peer
    assert peer["localAs"] == topology["frr"]["asn"], peer
    neighbors = json.loads(guests["gobgp"].succeed("gobgp -j neighbor"))
    states = [entry for entry in objects(neighbors) if "session_state" in entry]
    assert len(states) == 1, neighbors
    assert states[0]["session_state"] in (6, "SESSION_STATE_ESTABLISHED"), neighbors


def check_routes(guests, topology, expected):
    table = json.loads(guests["frr"].succeed("vtysh -c 'show bgp ipv4 unicast json'"))
    assert set(table.get("routes", {})) == {route["prefix"] for route in expected}, table
    for route in expected:
        prefix = route["prefix"]
        result = json.loads(guests["frr"].succeed(
            f"vtysh -c 'show bgp ipv4 unicast {prefix} json'"
        ))
        paths = result.get("paths", [])
        assert len(paths) == 1, result
        path = paths[0]
        assert path["valid"] and path["bestpath"]["overall"], path
        assert path["aspath"]["string"] == str(topology["gobgp"]["asn"]), path
        assert any(hop["ip"] == topology["gobgp"]["address"] for hop in path["nexthops"]), path
        communities = path["extendedCommunity"]["string"]
        expected_community = f"LB:{topology['gobgp']['asn']}:{encoded_bandwidth(route)}"
        assert re.search(rf"(?<!\S){re.escape(expected_community)}(?=\s|$)", communities), path
        local = json.loads(guests["gobgp"].succeed(f"gobgp -j global rib {prefix}"))
        bandwidths = [entry for entry in objects(local) if "bandwidth" in entry and "asn" in entry]
        assert len(bandwidths) == 1, local
        assert bandwidths[0]["asn"] == topology["gobgp"]["asn"], local
        received = struct.unpack("!f", struct.pack("!f", bandwidths[0]["bandwidth"]))[0]
        assert int(received) == encoded_bandwidth(route), local


def run_test(guests, topology, output, withdrawal=True):
    guests["frr"].wait("systemctl is-active zebra bgpd")
    guests["gobgp"].wait("systemctl is-active gobgpd bgp-inject")
    wait_for(lambda: check_neighbors(guests, topology))
    wait_for(lambda: check_routes(guests, topology, topology["routes"]))
    local = json.loads(guests["gobgp"].succeed("gobgp -j global rib"))
    assert set(local) == {route["prefix"] for route in topology["routes"]}, local
    (output / "initial-frr-rib.json").write_text(guests["frr"].succeed(
        "vtysh -c 'show bgp ipv4 unicast json'"
    ))
    (output / "initial-gobgp-rib.json").write_text(json.dumps(local, indent=2) + "\n")
    for route in topology["routes"]:
        prefix = route["prefix"]
        filename = prefix.replace("/", "_")
        (output / f"initial-frr-{filename}.json").write_text(guests["frr"].succeed(
            f"vtysh -c 'show bgp ipv4 unicast {prefix} json'"
        ))
    if withdrawal:
        for route in topology["routes"]:
            guests["gobgp"].succeed(f"gobgp global rib del {route['prefix']}")
            remaining = [entry for entry in topology["routes"] if entry != route]
            wait_for(lambda: check_routes(guests, topology, remaining))
            check_neighbors(guests, topology)
            guests["gobgp"].succeed(
                f"gobgp global rib add {route['prefix']} nexthop {topology['gobgp']['address']} "
                f"lb {topology['gobgp']['asn']} {route['bytesPerSecond']}"
            )
            wait_for(lambda: check_routes(guests, topology, topology["routes"]))
        guests["gobgp"].succeed("systemctl restart gobgpd")
        guests["gobgp"].wait("systemctl is-active gobgpd bgp-inject")
        wait_for(lambda: check_neighbors(guests, topology))
        wait_for(lambda: check_routes(guests, topology, topology["routes"]))
        print("PASS: both communities, independent withdrawals and daemon restart", flush=True)
