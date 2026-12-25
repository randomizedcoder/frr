"""OSPF MPLS-TE: an ordinary AS-scope RI LSA must not crash the receiver.

extra.sender originates an AS-scope Router Information LSA ("router-info
as") without MPLS-TE; extra.receiver runs "mpls-te on". Checks:
1. the adjacency is Full on both routers;
2. the receiver installs the sender's AS-scope RI LSA, its ospfd stays up
   and the sender is a vertex in its TED;
3. the sender flushes the RI LSA ("no router-info"): the receiver drops it
   and stays up;
4. the sender originates it again: the receiver installs it again, still
   has the sender's loopback route, and its ospfd PID never changed.
"""

import re

# wait_for is injected by runner.py
CAPTURE = {
    "ospf-neighbors": "vtysh -c 'show ip ospf neighbor'",
    "ospf-opaque-as": "vtysh -c 'show ip ospf database opaque-as'",
    "ospf-te-database": "vtysh -c 'show ip ospf mpls-te database'",
    "ospfd-journal": "journalctl -b -u frr-ospfd --no-pager",
}


class Crashed(Exception):
    """ospfd is no longer running; not retried by wait_for."""


def ospfd_pid(guest):
    pid = guest.succeed("systemctl show -p MainPID --value frr-ospfd").strip()
    state = guest.execute("systemctl is-active frr-ospfd", check=False)["stdout"].strip()
    if state != "active" or pid in ("", "0"):
        journal = guest.succeed("journalctl -b -u frr-ospfd --no-pager | tail -n 40")
        raise Crashed(f"{guest.name}: ospfd is {state}:\n{journal}")
    return pid


def check_full(guest):
    output = guest.vtysh("show ip ospf neighbor")
    assert re.search(r"\bFull/", output), f"{guest.name}: adjacency not Full:\n{output}"


def has_as_ri(guest, adv_router):
    output = guest.vtysh("show ip ospf database opaque-as")
    for block in output.split("LS age:")[1:]:
        if "Router Information" in block and f"Advertising Router: {adv_router}" in block:
            return True
    return False


def check_as_ri(guest, adv_router, present, pid):
    assert ospfd_pid(guest) == pid, f"{guest.name}: ospfd restarted"
    assert has_as_ri(guest, adv_router) == present, (
        f"{guest.name}: AS-scope RI LSA from {adv_router} "
        f"{'missing' if present else 'still installed'}"
    )


def check_ted_vertex(guest, router_id):
    output = guest.vtysh("show ip ospf mpls-te database vertex")
    assert router_id in output, f"{guest.name}: {router_id} not in the TED:\n{output}"


def check_route(guest, prefix):
    output = guest.vtysh(f"show ip route {prefix}")
    assert '"ospf"' in output or "Known via \"ospf\"" in output, (
        f"{guest.name}: no OSPF route to {prefix}:\n{output}"
    )


def run(lab):
    topology = lab.topology
    sender = lab[lab.extra["sender"]]
    receiver = lab[lab.extra["receiver"]]
    sender_id = topology[lab.extra["sender"]]["loopback"]

    for guest in (sender, receiver):
        wait_for(lambda guest=guest: check_full(guest), timeout=120)
    print("adjacency: Full", flush=True)

    pid = ospfd_pid(receiver)

    wait_for(lambda: check_as_ri(receiver, sender_id, True, pid), timeout=60)
    wait_for(lambda: check_ted_vertex(receiver, sender_id), timeout=30)
    print(f"{receiver.name}: installed AS-scope RI from {sender_id}, ospfd up, "
          f"{sender_id} in TED", flush=True)

    sender.vtysh("configure terminal", "router ospf", "no router-info")
    wait_for(lambda: check_as_ri(receiver, sender_id, False, pid), timeout=90)
    print(f"{receiver.name}: flushed RI LSA removed, ospfd up", flush=True)

    sender.vtysh("configure terminal", "router ospf", "router-info as")
    wait_for(lambda: check_as_ri(receiver, sender_id, True, pid), timeout=60)
    wait_for(lambda: check_route(receiver, f"{sender_id}/32"), timeout=30)
    assert ospfd_pid(receiver) == pid, f"{receiver.name}: ospfd restarted"
    print(f"{receiver.name}: re-originated RI installed, route to {sender_id}/32, "
          f"ospfd PID {pid} unchanged", flush=True)
