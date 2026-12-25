"""IS-IS Flex-Algo: a definition made unencodable must not be advertised.

Checks, each retried until it holds or times out:
1. every router has an Up adjacency on each of its links;
2. every router has every router's LSP and decodes its Router Capability;
3. every router elects the definition of extra.renumbered, which fits;
4. extra.renumber changes affinity-map bit positions on that router, which
   is accepted and makes its definition too large to encode;
5. every router still decodes every Router Capability;
6. every router elects the definition of extra.elected instead;
7. the renumbered router logged that its definition is too large;
8. extra.restore puts the maps back: that definition is elected again and
   every router installs the other routers' Flex-Algo labels;
9. extra.elected stops advertising its definition: the labels stay;
10. extra.renumber again: no definition is left, so no router elects one and
    every Flex-Algo label is withdrawn;
11. extra.restore again: the labels come back.
"""

import json

import re

# wait_for is injected by runner.py
CAPTURE = {
    "isis-neighbors": "vtysh -c 'show isis neighbor'",
    "isis-database": "vtysh -c 'show isis database detail'",
    "flex-algo": "vtysh -c 'show isis flex-algo'",
    "mpls-table": "vtysh -c 'show mpls table'",
}


def check_adjacencies(guest, links):
    output = guest.vtysh("show isis neighbor")
    up = [line for line in output.splitlines() if re.search(r"\bUp\b", line)]
    assert len(up) == len(links), f"{guest.name}: {len(up)}/{len(links)} adjacencies Up:\n{output}"


def check_lsps(guest, names):
    database = guest.vtysh("show isis database")
    for name in names:
        lsp = f"{name}.00-00"
        assert lsp in database, f"{guest.name}: no LSP {lsp}:\n{database}"
        detail = guest.vtysh(f"show isis database detail {lsp}")
        assert "Router Capability:" in detail, (
            f"{guest.name}: LSP {lsp} has no decodable Router Capability:\n{detail}"
        )


def elected_source(guest, algorithm):
    output = guest.vtysh(f"show isis flex-algo {algorithm}")
    match = re.search(r"Source:\s*(\S+)", output)
    assert match, f"{guest.name}: no elected definition:\n{output}"
    return match.group(1)


def check_election(lab, names, algorithm, expected):
    sources = {name: elected_source(lab[name], algorithm) for name in names}
    wrong = {name: source for name, source in sources.items() if source != expected}
    assert not wrong, f"Flex-Algo {algorithm}: expected every router to elect {expected}, got {sources}"


def check_no_election(guest, algorithm):
    output = guest.vtysh(f"show isis flex-algo {algorithm}")
    assert not re.search(r"Source:\s*\S+", output), f"{guest.name}: still elects a definition:\n{output}"


def check_labels(lab, names, base, installed):
    for name in names:
        guest = lab[name]
        table = json.loads(guest.vtysh("show mpls table json"))
        others = [base + lab.topology[other]["index"] for other in names if other != name]
        if installed:
            missing = [label for label in others if str(label) not in table]
            assert not missing, f"{name}: Flex-Algo labels {missing} missing: {sorted(table)}"
        else:
            stale = [label for label in others if str(label) in table]
            assert not stale, f"{name}: Flex-Algo labels {stale} still installed: {sorted(table)}"


def set_maps(guest, maps):
    commands = [f"affinity-map {name} bit-position {bit}" for name, bit in sorted(maps.items())]
    output = guest.vtysh("configure terminal", *commands)
    assert "%" not in output, f"{guest.name}: renumber refused:\n{output}"


def run(lab):
    topology = lab.topology
    names = sorted(topology)
    algorithm = lab.extra["algorithm"]
    renumbered = lab[lab.extra["renumbered"]]
    before = topology[lab.extra["renumbered"]]["sysid"]
    after = topology[lab.extra["elected"]]["sysid"]

    for name in names:
        wait_for(lambda name=name: check_adjacencies(lab[name], topology[name]["links"]), timeout=180)
    print("adjacencies: all Up", flush=True)

    for name in names:
        wait_for(lambda name=name: check_lsps(lab[name], names), timeout=120)
    print("LSPs: every router decodes every Router Capability", flush=True)

    wait_for(lambda: check_election(lab, names, algorithm, before), timeout=60)
    print(f"election: every router elects {before}", flush=True)

    commands = [
        f"affinity-map {name} bit-position {bit}"
        for name, bit in sorted(lab.extra["renumber"].items())
    ]
    output = renumbered.vtysh("configure terminal", *commands)
    assert "%" not in output, f"{renumbered.name}: renumber refused:\n{output}"
    print(f"{renumbered.name}: renumbered {', '.join(sorted(lab.extra['renumber']))}", flush=True)

    # Give LSP generation and the election time to settle before comparing.
    wait_for(lambda: check_election(lab, names, algorithm, after), timeout=60)
    print(f"election: every router elects {after}", flush=True)

    for name in names:
        wait_for(lambda name=name: check_lsps(lab[name], names), timeout=60)
    print("LSPs: every router still decodes every Router Capability", flush=True)

    journal = renumbered.succeed("journalctl -b -u frr-isisd --no-pager")
    assert "too large to advertise" in journal, (
        f"{renumbered.name}: no warning about the oversized definition"
    )
    print(f"{renumbered.name}: warned about its oversized definition", flush=True)

    base = lab.extra["algorithmLabelBase"]
    set_maps(renumbered, lab.extra["restore"])
    wait_for(lambda: check_election(lab, names, algorithm, before), timeout=60)
    wait_for(lambda: check_labels(lab, names, base, True), timeout=60)
    print(f"{renumbered.name}: maps restored, elected again, Flex-Algo labels installed", flush=True)

    other = lab[lab.extra["elected"]]
    output = other.vtysh("configure terminal", "router isis 1", "flex-algo 128", "no advertise-definition")
    assert "%" not in output, f"{other.name}: no advertise-definition refused:\n{output}"
    wait_for(lambda: check_election(lab, names, algorithm, before), timeout=60)
    wait_for(lambda: check_labels(lab, names, base, True), timeout=60)
    print(f"{other.name}: definition removed, {renumbered.name} is the only source, labels stay", flush=True)

    set_maps(renumbered, lab.extra["renumber"])
    for name in names:
        wait_for(lambda name=name: check_no_election(lab[name], algorithm), timeout=60)
    wait_for(lambda: check_labels(lab, names, base, False), timeout=60)
    print(f"{renumbered.name}: renumbered again, no definition left, Flex-Algo labels withdrawn", flush=True)

    set_maps(renumbered, lab.extra["restore"])
    wait_for(lambda: check_election(lab, names, algorithm, before), timeout=60)
    wait_for(lambda: check_labels(lab, names, base, True), timeout=60)
    print(f"{renumbered.name}: maps restored, Flex-Algo labels back", flush=True)
