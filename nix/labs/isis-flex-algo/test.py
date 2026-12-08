"""IS-IS Flex-Algo: a definition made unencodable must not be advertised.

Checks, each retried until it holds or times out:
1. every router has an Up adjacency on each of its links;
2. every router has every router's LSP and decodes its Router Capability;
3. every router elects the definition of extra.renumbered, which fits;
4. extra.renumber changes affinity-map bit positions on that router, which
   is accepted and makes its definition too large to encode;
5. every router still decodes every Router Capability;
6. every router elects the definition of extra.elected instead;
7. the renumbered router logged that its definition is too large.
"""

import re

# wait_for is injected by runner.py
CAPTURE = {
    "isis-neighbors": "vtysh -c 'show isis neighbor'",
    "isis-database": "vtysh -c 'show isis database detail'",
    "flex-algo": "vtysh -c 'show isis flex-algo'",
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
