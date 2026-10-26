#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Write starter corpora for the FRR fuzz harnesses.

Usage: gen_seeds.py OUTDIR

Creates OUTDIR/<harness>/seed-<name> files. Each seed is a small,
well-formed input (with the harness's control/selector byte prepended) so
libFuzzer starts past the outer length and type checks. IS-IS seeds come from
tests/isisd/test_fuzz_isis_tlv_tests.h.gz and are extracted by fuzz.nix.
"""

import ipaddress
import os
import struct
import sys


def attr(flags, code, value):
    """One BGP path attribute; sets Extended Length when needed."""
    if len(value) > 255:
        return struct.pack("!BBH", flags | 0x10, code, len(value)) + value
    return struct.pack("!BBB", flags, code, len(value)) + value


def as_path(asns, four=True):
    fmt = "!I" if four else "!H"
    seg = struct.pack("!BB", 2, len(asns)) + b"".join(struct.pack(fmt, a) for a in asns)
    return attr(0x40, 2, seg)


def prefix(net):
    n = ipaddress.ip_network(net)
    nbytes = (n.prefixlen + 7) // 8
    return bytes([n.prefixlen]) + n.network_address.packed[:nbytes]


ORIGIN = attr(0x40, 1, b"\x00")
NEXT_HOP = attr(0x40, 3, ipaddress.ip_address("192.0.2.1").packed)
MED = attr(0x80, 4, struct.pack("!I", 100))
LOCAL_PREF = attr(0x40, 5, struct.pack("!I", 100))
COMMUNITIES = attr(0xC0, 8, struct.pack("!II", 0xFFFFFF01, (65000 << 16) | 1))
LARGE_COMM = attr(0xC0, 32, struct.pack("!III", 65000, 1, 2))
EXT_COMM = attr(0xC0, 16, bytes([0x00, 0x02]) + struct.pack("!HI", 65000, 1))
AIGP = attr(0x80, 26, struct.pack("!BHQ", 1, 11, 10))
OTC = attr(0xC0, 35, struct.pack("!I", 65001))


def mp_reach_v6(prefixes):
    nh = ipaddress.ip_address("2001:db8::1").packed
    body = struct.pack("!HBB", 2, 1, len(nh)) + nh + b"\x00"
    body += b"".join(prefix(p) for p in prefixes)
    return attr(0x80, 14, body)


def mp_reach_vpnv4():
    nh = bytes(8) + ipaddress.ip_address("192.0.2.1").packed
    label = struct.pack("!I", (100 << 4) | 1)[1:]
    rd = struct.pack("!HHI", 0, 65000, 1)
    nlri = bytes([24 + 64 + 24]) + label + rd + bytes([10, 1, 1])
    body = struct.pack("!HBB", 1, 128, len(nh)) + nh + b"\x00" + nlri
    return attr(0x80, 14, body)


def mp_reach_evpn_type2():
    nh = ipaddress.ip_address("192.0.2.1").packed
    rd = struct.pack("!HHI", 1, 0, 1)
    route = rd + bytes(10) + struct.pack("!I", 0) + bytes([48]) + bytes.fromhex("020000000001")
    route += bytes([32]) + nh + struct.pack("!I", 100 << 4)[1:]
    nlri = bytes([2, len(route)]) + route
    body = struct.pack("!HBB", 25, 70, len(nh)) + nh + b"\x00" + nlri
    return attr(0x80, 14, body)


def mp_reach_flowspec():
    comp = bytes([1]) + prefix("10.0.0.0/8") + bytes([3, 0x81, 6])
    nlri = bytes([len(comp)]) + comp
    body = struct.pack("!HBB", 1, 133, 0) + b"\x00" + nlri
    return attr(0x80, 14, body)


def mp_unreach_v6(prefixes):
    body = struct.pack("!HB", 2, 1) + b"".join(prefix(p) for p in prefixes)
    return attr(0x80, 15, body)


BASE = ORIGIN + as_path([65001, 65002]) + NEXT_HOP

BGP_ATTR = {
    # ctl: bit0 eBGP, bit1 AS2, bit2 has NLRI, bit3 parse MP NLRI
    "ebgp-basic": bytes([0x05]) + BASE + MED + COMMUNITIES,
    "ibgp-lp": bytes([0x04]) + ORIGIN + as_path([]) + NEXT_HOP + LOCAL_PREF,
    "as2-path": bytes([0x07]) + ORIGIN + as_path([65001], four=False) + NEXT_HOP,
    "all-comms": bytes([0x05]) + BASE + COMMUNITIES + LARGE_COMM + EXT_COMM + OTC,
    "aigp": bytes([0x04]) + BASE + AIGP,
    "mp-v6": bytes([0x09]) + ORIGIN + as_path([65001]) + mp_reach_v6(["2001:db8:1::/48", "2001:db8:2::/64"]),
    "mp-unreach-v6": bytes([0x09]) + mp_unreach_v6(["2001:db8:1::/48"]),
    "mp-vpnv4": bytes([0x09]) + ORIGIN + as_path([65001]) + EXT_COMM + mp_reach_vpnv4(),
    "mp-evpn": bytes([0x09]) + ORIGIN + as_path([65001]) + EXT_COMM + mp_reach_evpn_type2(),
    "mp-flowspec": bytes([0x09]) + ORIGIN + as_path([65001]) + mp_reach_flowspec(),
}


def cap(code, value=b""):
    return struct.pack("!BB", code, len(value)) + value


CAP_MP_V4 = cap(1, struct.pack("!HBB", 1, 0, 1))
CAP_MP_V6 = cap(1, struct.pack("!HBB", 2, 0, 1))
CAP_RR = cap(2)
CAP_EXTMSG = cap(6)
CAP_ROLE = cap(9, b"\x00")
CAP_GR = cap(64, struct.pack("!HHBB", 120, 1, 0, 0x80))
CAP_AS4 = cap(65, struct.pack("!I", 65001))
CAP_ADDPATH = cap(69, struct.pack("!HBB", 1, 1, 3))
CAP_ENHRR = cap(70)
CAP_LLGR = cap(71, struct.pack("!HBB", 1, 1, 0x80) + b"\x00\x00\x3c")
CAP_FQDN = cap(73, b"\x04host\x07example")
CAP_SOFTVER = cap(75, b"\x08FRR/10.9")
CAP_ENHE = cap(5, struct.pack("!HHH", 1, 1, 2))
CAP_ORF = cap(3, struct.pack("!HBBBBB", 1, 0, 1, 1, 64, 3))


def optparam(caps):
    body = b"".join(caps)
    return struct.pack("!BB", 2, len(body)) + body


def dyncap(action, c):
    return bytes([action]) + c


BGP_OPEN = {
    # ctl: bit0 dynamic CAPABILITY message, bit1 RFC 9072 extended length
    "basic": b"\x00" + optparam([CAP_MP_V4, CAP_RR, CAP_AS4]),
    "everything": b"\x00" + optparam([CAP_MP_V4, CAP_MP_V6, CAP_RR, CAP_EXTMSG, CAP_ROLE,
                                      CAP_GR, CAP_AS4, CAP_ADDPATH, CAP_ENHRR, CAP_LLGR,
                                      CAP_FQDN, CAP_SOFTVER, CAP_ENHE, CAP_ORF]),
    "split-params": b"\x00" + optparam([CAP_MP_V4]) + optparam([CAP_AS4]) + optparam([CAP_GR]),
    "extended-len": b"\x02" + struct.pack("!BH", 2, len(CAP_MP_V4 + CAP_AS4)) + CAP_MP_V4 + CAP_AS4,
    "dyncap-mp-set": b"\x01" + dyncap(0, CAP_MP_V6),
    "dyncap-gr-set": b"\x01" + dyncap(0, CAP_GR),
    "dyncap-addpath-unset": b"\x01" + dyncap(1, CAP_ADDPATH),
    "dyncap-softver": b"\x01" + dyncap(0, CAP_SOFTVER),
}


def update(withdrawn, attrs, nlri):
    return struct.pack("!H", len(withdrawn)) + withdrawn + struct.pack("!H", len(attrs)) + attrs + nlri


def refresh_orf(when, entries):
    orfs = b"".join(entries)
    return struct.pack("!HBBBBH", 1, 0, 1, when, 64, len(orfs)) + orfs


def orf_entry(action, seq, net):
    return bytes([action << 6]) + struct.pack("!I", seq) + b"\x00\x00" + prefix(net)


BGP_PACKET = {
    # selector % 4: 0 UPDATE, 1 ROUTE-REFRESH, 2 CAPABILITY, 3 KEEPALIVE
    "update-v4": b"\x00" + update(b"", BASE + MED, prefix("10.1.0.0/16") + prefix("10.2.2.0/24")),
    "update-withdraw": b"\x00" + update(prefix("10.1.0.0/16"), b"", b""),
    "update-eor": b"\x00" + update(b"", b"", b""),
    "update-mp-v6": b"\x00" + update(b"", ORIGIN + as_path([65001]) + mp_reach_v6(["2001:db8::/32"]), b""),
    "update-evpn": b"\x00" + update(b"", ORIGIN + as_path([65001]) + EXT_COMM + mp_reach_evpn_type2(), b""),
    "refresh": b"\x01" + struct.pack("!HBB", 1, 0, 1),
    "refresh-orf": b"\x01" + refresh_orf(1, [orf_entry(0, 5, "10.1.1.0/24"), orf_entry(1, 5, "10.1.1.0/24")]),
    "capability": b"\x02" + dyncap(0, CAP_MP_V6),
    "keepalive": b"\x03",
}


def inet_cksum(data):
    if len(data) % 2:
        data += b"\x00"
    s = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def vrrp_v3_v4(vrid, prio, addrs, pseudo=True):
    src = ipaddress.ip_address("192.0.2.1").packed
    dst = ipaddress.ip_address("224.0.0.18").packed
    ips = b"".join(ipaddress.ip_address(a).packed for a in addrs)
    hdr = struct.pack("!BBBBHH", 0x31, vrid, prio, len(addrs), 100, 0)
    pkt = hdr + ips
    ph = src + dst + struct.pack("!BBH", 0, 112, len(pkt)) if pseudo else b""
    ck = inet_cksum(ph + pkt)
    pkt = hdr[:6] + struct.pack("!H", ck) + ips
    total = 20 + len(pkt)
    iph = struct.pack("!BBHHHBBH4s4s", 0x45, 0, total, 0, 0, 255, 112, 0, src, dst)
    return iph + pkt


def vrrp_v2_v4(vrid, prio, addrs):
    src = ipaddress.ip_address("192.0.2.1").packed
    dst = ipaddress.ip_address("224.0.0.18").packed
    ips = b"".join(ipaddress.ip_address(a).packed for a in addrs)
    hdr = struct.pack("!BBBBBBH", 0x21, vrid, prio, len(addrs), 0, 1, 0)
    pkt = hdr + ips + bytes(8)
    ck = inet_cksum(pkt)
    pkt = hdr[:6] + struct.pack("!H", ck) + ips + bytes(8)
    iph = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(pkt), 0, 0, 255, 112, 0, src, dst)
    return iph + pkt


def vrrp_v3_v6(vrid, prio, addrs):
    src = ipaddress.ip_address("fe80::1").packed
    dst = ipaddress.ip_address("ff02::12").packed
    ips = b"".join(ipaddress.ip_address(a).packed for a in addrs)
    hdr = struct.pack("!BBBBHH", 0x31, vrid, prio, len(addrs), 100, 0)
    pkt = hdr + ips
    ph = src + dst + struct.pack("!I", len(pkt)) + b"\x00\x00\x00" + bytes([112])
    ck = inet_cksum(ph + pkt)
    return hdr[:6] + struct.pack("!H", ck) + ips


VRRP = {
    # ctl: bit0 IPv6, bit1 v2, bit2 IPv4 pseudo-header, bit3 drop hop-limit cmsg
    "v3-v4-ph": b"\x04" + vrrp_v3_v4(1, 100, ["192.0.2.10"]),
    "v3-v4-noph": b"\x00" + vrrp_v3_v4(1, 100, ["192.0.2.10", "192.0.2.11"], pseudo=False),
    "v2-v4": b"\x02" + vrrp_v2_v4(7, 254, ["192.0.2.10"]),
    "v3-v6": b"\x01" + vrrp_v3_v6(1, 100, ["fe80::10", "2001:db8::10"]),
}


def zapi_prefix(net):
    n = ipaddress.ip_network(net)
    fam = 2 if n.version == 4 else 10
    return struct.pack("!BB", fam, n.prefixlen) + n.network_address.packed[: (n.prefixlen + 7) // 8]


def zapi_route():
    # type, instance, flags, message(NEXTHOP|DISTANCE|METRIC), safi, prefix,
    # nexthop count, nexthop(vrf, type IPV4_IFINDEX, flags, gate, ifindex),
    # distance, metric
    msg = 0x01 | 0x02 | 0x04
    body = struct.pack("!BHIIB", 9, 0, 0, msg, 1) + zapi_prefix("10.0.0.0/24")
    body += struct.pack("!H", 1)
    body += struct.pack("!IBB", 0, 3, 0) + ipaddress.ip_address("192.0.2.1").packed + struct.pack("!I", 2)
    body += struct.pack("!BI", 20, 1)
    return body


ZAPI = {
    "route": b"\x00" + zapi_route(),
    "labels": b"\x02" + struct.pack("!BBI", 0, 1, 16) + struct.pack("!H", 1),
    "srv6-locator": b"\x05" + struct.pack("!H", 4) + b"loc1" + zapi_prefix("2001:db8::/48") + bytes(16),
    "opaque": b"\x07" + struct.pack("!IHBHIB", 1, 0, 9, 0, 0, 0) + b"data",
    "error": b"\x0f" + struct.pack("!I", 1),
    "router-id": b"\x12" + zapi_prefix("192.0.2.1/32"),
    "if-state": b"\x13" + b"eth0".ljust(20, b"\x00") + struct.pack("!I", 2) + bytes(32),
}

PREFIX = {
    "v4": b"\x00192.0.2.0/24",
    "v6": b"\x002001:db8::/32",
    "su": b"\x01fe80::1%eth0",
    "mac": b"\x0200:11:22:33:44:55",
    "ipaddr": b"\x03192.0.2.1",
    "esi": b"\x0400:11:22:33:44:55:66:77:88:99",
    "label": b"\x0516/17/18",
    "v4only": b"\x0610.0.0.0/8",
    "eth": b"\x0700:11:22:33:44:55/48",
}

CORPORA = {
    "fuzz_bgp_attr": BGP_ATTR,
    "fuzz_bgp_open": BGP_OPEN,
    "fuzz_bgp_packet": BGP_PACKET,
    "fuzz_vrrp": VRRP,
    "fuzz_zapi": ZAPI,
    "fuzz_prefix": PREFIX,
}


def main():
    out = sys.argv[1]
    for harness, seeds in CORPORA.items():
        d = os.path.join(out, harness)
        os.makedirs(d, exist_ok=True)
        for name, data in seeds.items():
            with open(os.path.join(d, "seed-" + name), "wb") as f:
                f.write(data)


if __name__ == "__main__":
    main()
