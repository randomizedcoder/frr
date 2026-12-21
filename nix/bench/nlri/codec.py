"""Minimal BGP-4 message encoder and decoder for the benchmark harness.

Covers what the generator, the replay speaker and their tests need: OPEN
with capabilities, KEEPALIVE, NOTIFICATION, and UPDATE with IPv4 NLRI or
IPv6 MP_REACH_NLRI, ORIGIN, 4-byte AS_PATH, NEXT_HOP, MED and End-of-RIB.
It is not a general BGP implementation.
"""

import ipaddress
import struct

MARKER = b"\xff" * 16
HEADER = 19
MAX_MSG = 4096
MAX_EXT_MSG = 65535

OPEN, UPDATE, NOTIFICATION, KEEPALIVE = 1, 2, 3, 4

ORIGIN, AS_PATH, NEXT_HOP, MED = 1, 2, 3, 4
MP_REACH, MP_UNREACH = 14, 15
AS_SEQUENCE = 2

CAP_MP, CAP_EXT_MSG, CAP_AS4 = 1, 6, 65
AFI_IPV4, AFI_IPV6, SAFI_UNICAST = 1, 2, 1
AS_TRANS = 23456

FLAG_OPTIONAL, FLAG_TRANSITIVE, FLAG_EXTLEN = 0x80, 0x40, 0x10


class DecodeError(ValueError):
    pass


def message(msg_type, body=b""):
    return MARKER + struct.pack("!HB", HEADER + len(body), msg_type) + body


def keepalive():
    return message(KEEPALIVE)


def notification(code, subcode, data=b""):
    return message(NOTIFICATION, bytes([code, subcode]) + data)


def capability(code, value=b""):
    return bytes([code, len(value)]) + value


def open_msg(asn, router_id, hold, caps):
    """caps: list of (code, value bytes)."""
    params = b"".join(bytes([2, len(c)]) + c for c in (capability(code, v) for code, v in caps))
    body = struct.pack(
        "!BHH4sB",
        4,
        asn if asn <= 0xFFFF else AS_TRANS,
        hold,
        ipaddress.IPv4Address(router_id).packed,
        len(params),
    )
    return message(OPEN, body + params)


def default_caps(asn, ext_msg=False):
    caps = [
        (CAP_MP, struct.pack("!HBB", AFI_IPV4, 0, SAFI_UNICAST)),
        (CAP_MP, struct.pack("!HBB", AFI_IPV6, 0, SAFI_UNICAST)),
        (CAP_AS4, struct.pack("!I", asn)),
    ]
    if ext_msg:
        caps.append((CAP_EXT_MSG, b""))
    return caps


def attribute(flags, code, value):
    if len(value) > 255:
        flags |= FLAG_EXTLEN
    if flags & FLAG_EXTLEN:
        return struct.pack("!BBH", flags, code, len(value)) + value
    return struct.pack("!BBB", flags, code, len(value)) + value


def encode_prefix(network):
    length = network.prefixlen
    return bytes([length]) + network.network_address.packed[: (length + 7) // 8]


def path_attributes(asns, med, nexthop=None, origin=0):
    """Common attributes; NEXT_HOP only for IPv4 (nexthop given)."""
    segment = struct.pack("!BB", AS_SEQUENCE, len(asns)) + b"".join(
        struct.pack("!I", a) for a in asns
    )
    attrs = attribute(FLAG_TRANSITIVE, ORIGIN, bytes([origin]))
    attrs += attribute(FLAG_TRANSITIVE, AS_PATH, segment)
    if nexthop is not None:
        attrs += attribute(FLAG_TRANSITIVE, NEXT_HOP, ipaddress.IPv4Address(nexthop).packed)
    if med is not None:
        attrs += attribute(FLAG_OPTIONAL, MED, struct.pack("!I", med))
    return attrs


def mp_reach(nexthops, nlri):
    nh = b"".join(ipaddress.IPv6Address(n).packed for n in nexthops)
    value = struct.pack("!HBB", AFI_IPV6, SAFI_UNICAST, len(nh)) + nh + b"\x00" + nlri
    return attribute(FLAG_OPTIONAL | FLAG_EXTLEN, MP_REACH, value)


def update(attrs=b"", nlri=b"", withdrawn=b""):
    body = struct.pack("!H", len(withdrawn)) + withdrawn
    body += struct.pack("!H", len(attrs)) + attrs + nlri
    return message(UPDATE, body)


def mp_unreach(afi, nlri=b""):
    value = struct.pack("!HB", afi, SAFI_UNICAST) + nlri
    return attribute(FLAG_OPTIONAL | FLAG_EXTLEN, MP_UNREACH, value)


def end_of_rib(afi):
    if afi == AFI_IPV4:
        return update()
    return update(mp_unreach(afi))


# --- decoding ---------------------------------------------------------------


def split_messages(stream, max_len=MAX_EXT_MSG):
    """Yield (type, body, raw) for each message in a byte stream."""
    offset = 0
    while offset < len(stream):
        if len(stream) - offset < HEADER:
            raise DecodeError(f"truncated header at offset {offset}")
        if stream[offset : offset + 16] != MARKER:
            raise DecodeError(f"bad marker at offset {offset}")
        length, msg_type = struct.unpack_from("!HB", stream, offset + 16)
        if length < HEADER or length > max_len:
            raise DecodeError(f"bad length {length} at offset {offset}")
        if offset + length > len(stream):
            raise DecodeError(f"truncated message at offset {offset}")
        yield msg_type, stream[offset + HEADER : offset + length], stream[offset : offset + length]
        offset += length


def decode_prefixes(data, afi):
    width = 4 if afi == AFI_IPV4 else 16
    family = ipaddress.IPv4Network if afi == AFI_IPV4 else ipaddress.IPv6Network
    prefixes = []
    i = 0
    while i < len(data):
        length = data[i]
        nbytes = (length + 7) // 8
        if length > width * 8 or i + 1 + nbytes > len(data):
            raise DecodeError(f"bad prefix at {i}")
        raw = data[i + 1 : i + 1 + nbytes] + b"\x00" * (width - nbytes)
        prefixes.append(family((raw, length)))
        i += 1 + nbytes
    return prefixes


def decode_update(body):
    """Return a dict: withdrawn, attrs {code: value}, nlri, mp_nexthop, eor."""
    (wlen,) = struct.unpack_from("!H", body, 0)
    withdrawn = decode_prefixes(body[2 : 2 + wlen], AFI_IPV4)
    (alen,) = struct.unpack_from("!H", body, 2 + wlen)
    attr_data = body[4 + wlen : 4 + wlen + alen]
    nlri = decode_prefixes(body[4 + wlen + alen :], AFI_IPV4)
    attrs = {}
    i = 0
    while i < len(attr_data):
        flags, code = attr_data[i], attr_data[i + 1]
        if flags & FLAG_EXTLEN:
            (length,) = struct.unpack_from("!H", attr_data, i + 2)
            i += 4
        else:
            length = attr_data[i + 2]
            i += 3
        attrs[code] = attr_data[i : i + length]
        i += length
    result = {"withdrawn": withdrawn, "attrs": attrs, "nlri": nlri, "mp_nexthop": None, "eor": None}
    if MP_REACH in attrs:
        value = attrs[MP_REACH]
        afi, _safi, nhlen = struct.unpack_from("!HBB", value, 0)
        result["mp_nexthop"] = value[4 : 4 + nhlen]
        result["nlri"] = decode_prefixes(value[5 + nhlen :], afi)
    if MP_UNREACH in attrs and len(attrs[MP_UNREACH]) > 3:
        value = attrs[MP_UNREACH]
        (afi,) = struct.unpack_from("!H", value, 0)
        result["withdrawn"] = withdrawn + decode_prefixes(value[3:], afi)
    if not withdrawn and not attrs and not nlri:
        result["eor"] = AFI_IPV4
    elif set(attrs) == {MP_UNREACH} and len(attrs[MP_UNREACH]) == 3:
        result["eor"] = struct.unpack_from("!H", attrs[MP_UNREACH], 0)[0]
    return result


def decode_open(body):
    version, asn, hold, rid, plen = struct.unpack_from("!BHH4sB", body, 0)
    caps = []
    params = body[10 : 10 + plen]
    i = 0
    while i < len(params):
        ptype, length = params[i], params[i + 1]
        if ptype == 2:
            data = params[i + 2 : i + 2 + length]
            j = 0
            while j < len(data):
                code, clen = data[j], data[j + 1]
                caps.append((code, data[j + 2 : j + 2 + clen]))
                j += 2 + clen
        i += 2 + length
    four = [v for c, v in caps if c == CAP_AS4]
    if four:
        (asn,) = struct.unpack("!I", four[0])
    return {
        "version": version,
        "asn": asn,
        "hold": hold,
        "router_id": str(ipaddress.IPv4Address(rid)),
        "caps": caps,
    }
