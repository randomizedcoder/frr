"""BGP RPKI: bgpd must open an RTR session to a TCP cache and load its VRPs.

extra.router runs bgpd with one "rpki cache tcp" entry; extra.cache runs
stayrtr over extra.vrps. Checks, each retried until it holds or times out:
1. the cache is serving (stayrtr active, listening on extra.rtrPort);
2. bgpd reports the cache connected and the group synchronised;
3. every VRP is in bgpd's prefix table with its max length and origin AS;
4. bgpd logged no error from rpki_create_socket() (resolver, socket,
   connect) and is still the same process.
"""

import ipaddress
import re

# wait_for is injected by runner.py
CAPTURE = {
    "rpki-cache-connection": "vtysh -c 'show rpki cache-connection'",
    "rpki-cache-server": "vtysh -c 'show rpki cache-server'",
    "rpki-prefix-table": "vtysh -c 'show rpki prefix-table'",
    "bgpd-journal": "journalctl -b -u frr-bgpd --no-pager",
    "stayrtr-journal": "journalctl -b -u stayrtr --no-pager",
}

SOCKET_ERRORS = ("getaddrinfo", "Cannot create socket", "Cannot connect", "RPKI: error")


def bgpd_pid(guest):
    pid = guest.succeed("systemctl show -p MainPID --value frr-bgpd").strip()
    state = guest.execute("systemctl is-active frr-bgpd", check=False)["stdout"].strip()
    assert state == "active" and pid not in ("", "0"), f"{guest.name}: bgpd is {state}"
    return pid


def check_cache_serving(guest, port):
    state = guest.execute("systemctl is-active stayrtr", check=False)["stdout"].strip()
    assert state == "active", f"{guest.name}: stayrtr is {state}"
    listening = guest.succeed("ss -Hltn")
    assert re.search(rf":{port}\b", listening), f"{guest.name}: nothing listens on {port}:\n{listening}"


def check_connected(guest, cache_address, port):
    output = guest.vtysh("show rpki cache-connection")
    assert "Connected to group 1" in output, f"{guest.name}: not synchronised:\n{output}"
    line = f"rpki tcp cache {cache_address} {port} pref 1 (connected)"
    assert line in output, f"{guest.name}: cache not connected:\n{output}"


def check_prefix_table(guest, vrps):
    output = guest.vtysh("show rpki prefix-table")
    for vrp in vrps:
        network = ipaddress.ip_network(vrp["prefix"])
        # e.g. "192.0.2.0        24 -  24   65001"
        pattern = (
            rf"^{re.escape(str(network.network_address))}\s+"
            rf"{network.prefixlen}\s*-\s*{vrp['maxLength']}\s+{vrp['asn']}\s*$"
        )
        assert re.search(pattern, output, re.M), f"{guest.name}: VRP {vrp} missing:\n{output}"
    counts = re.findall(r"Number of IPv[46] Prefixes: (\d+)", output)
    total = sum(int(c) for c in counts)
    assert total == len(vrps), f"{guest.name}: {total} prefixes, expected {len(vrps)}:\n{output}"


def run(lab):
    router = lab[lab.extra["router"]]
    cache = lab[lab.extra["cache"]]
    port = lab.extra["rtrPort"]
    vrps = lab.extra["vrps"]
    cache_address = lab.topology[router.name]["links"][0]["peerAddress"]

    wait_for(lambda: check_cache_serving(cache, port), timeout=120)
    print(f"{cache.name}: stayrtr serving {len(vrps)} VRPs on {port}", flush=True)

    pid = bgpd_pid(router)
    wait_for(lambda: check_connected(router, cache_address, port), timeout=120)
    print(f"{router.name}: RTR session to {cache_address}:{port} connected", flush=True)

    wait_for(lambda: check_prefix_table(router, vrps), timeout=60)
    print(f"{router.name}: all {len(vrps)} VRPs in the prefix table", flush=True)

    assert bgpd_pid(router) == pid, f"{router.name}: bgpd restarted"
    journal = router.succeed("journalctl -b -u frr-bgpd --no-pager")
    errors = [line for line in journal.splitlines() if any(e in line for e in SOCKET_ERRORS)]
    assert not errors, f"{router.name}: socket errors in the bgpd journal:\n" + "\n".join(errors)
    print(f"{router.name}: no socket errors, bgpd PID {pid} unchanged", flush=True)
