#!/usr/bin/env python
# SPDX-License-Identifier: ISC

# Copyright (c) 2026 by
# Dave Seddon
#

"""
Check the overall and per-AS winners for both arrival orders.

r1 learns 192.0.2.0/24 from r2 and r3 (both AS 65100) and r4 (AS 65200).
The paths form a MED cycle:

    r2 (MED 20, router-id .2) beats r4 on router-id
    r4 (router-id .3)         beats r3 on router-id
    r3 (MED 10, router-id .4) beats r2 on MED

With deterministic-med r3 is the best path of AS 65100, and r4 beats it.
"""

import json
import os
import sys

import pytest

pytestmark = [pytest.mark.bgpd]

CWD = os.path.dirname(os.path.realpath(__file__))
sys.path.append(os.path.join(CWD, "../"))

# pylint: disable=C0413
from lib import topotest
from lib.topogen import Topogen, get_topogen

PREFIX = "192.0.2.0/24"
PEERS = {"r2": "10.0.2.2", "r3": "10.0.3.2", "r4": "10.0.4.2"}


def setup_module(mod):
    topodef = {"s1": ("r1", "r2"), "s2": ("r1", "r3"), "s3": ("r1", "r4")}
    tgen = Topogen(topodef, mod.__name__)
    tgen.start_topology()

    for router in tgen.routers().values():
        router.load_frr_config()

    tgen.start_router()


def teardown_module(mod):
    tgen = get_topogen()
    tgen.stop_topology()


def _expect(r1, peers, best=None, winners=None):
    """Check the peer set and both levels of selection in one snapshot."""
    expected = {PEERS[name] for name in peers}

    def check():
        data = json.loads(r1.vtysh_cmd(f"show bgp ipv4 unicast {PREFIX} json"))
        paths = data.get("paths", [])
        selected = {p["peer"]["peerId"]: p.get("bestpath", {}) for p in paths}
        if len(paths) != len(expected) or selected.keys() != expected:
            return selected
        overall = {peer for peer, bp in selected.items() if bp.get("overall")}
        if expected and (len(overall) != 1 or not all(p.get("valid") for p in paths)):
            return paths
        if best is not None and overall != {PEERS[best]}:
            return selected
        if winners is not None:
            for name in peers:
                if selected[PEERS[name]].get("bestpathFromAs") != winners.get(name):
                    return selected
        return None

    _, result = topotest.run_and_expect(check, None, count=30, wait=1)
    assert (
        result is None
    ), f"expected {peers}, best {best}, AS winners {winners}, got {result}"


@pytest.mark.parametrize(
    "dmed, order",
    [
        pytest.param(False, ("r2", "r4", "r3"), id="without-deterministic-med"),
        pytest.param(True, ("r2", "r4", "r3"), id="lower-med-last"),
        pytest.param(True, ("r3", "r4", "r2"), id="lower-med-first"),
    ],
)
def test_bgp_deterministic_med(dmed, order):
    tgen = get_topogen()
    if tgen.routers_have_failure():
        pytest.skip(tgen.errors)

    r1 = tgen.gears["r1"]
    config = "configure terminal\nrouter bgp 65001\n"
    shutdown = "".join(f"neighbor {peer} shutdown\n" for peer in PEERS.values())
    r1.vtysh_cmd(config + shutdown)
    _expect(r1, [])
    r1.vtysh_cmd(config + ("" if dmed else "no ") + "bgp deterministic-med")

    for i, name in enumerate(order):
        r1.vtysh_cmd(config + f"no neighbor {PEERS[name]} shutdown")
        _expect(r1, order[: i + 1])

    if not dmed:
        _expect(r1, order, winners={})
        return

    _expect(r1, order, "r4", {"r3": 65100, "r4": 65200})

    # Withdraw the winner of AS 65100. Its replacement beats r4 on router ID.
    r1.vtysh_cmd(config + f"neighbor {PEERS['r3']} shutdown")
    _expect(r1, ["r2", "r4"], "r2", {"r2": 65100, "r4": 65200})


if __name__ == "__main__":
    args = ["-s"] + sys.argv[1:]
    sys.exit(pytest.main(args))
