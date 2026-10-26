// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: VRRP datagram validation (vrrp_pkt_parse_datagram).
 *
 * Input: one control byte, then the datagram as recvmsg() returns it
 * (IPv4: IP header + VRRP; IPv6: VRRP only).
 *   bit 0    family: 0 IPv4, 1 IPv6
 *   bit 1    VRRP version: 0 v3, 1 v2
 *   bit 2    IPv4 pseudo-header in checksum (v3 over IPv4)
 *   bit 3    IPv6: omit the IPV6_HOPLIMIT control message
 *
 * vrrpd has no convenience library, so vrrpd/vrrp_packet.c is compiled
 * into this harness directly. The harness also calls vrrp_pkt_adver_dump()
 * on parsed packets to cover the formatter that runs under debug.
 */
#include <zebra.h>
#include <netinet/ip.h>
#include <netinet/ip6.h>

#include "lib/ipaddr.h"
#include "lib/memory.h"
#include "vrrpd/vrrp.h"
#include "vrrpd/vrrp_packet.h"

#include "fuzz_harness.h"

/* normally in vrrpd/vrrp_main.c, which can't be linked (has main) */
DEFINE_MGROUP(VRRPD, "vrrpd");

#define FUZZ_MAX_DGRAM 1500

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	uint8_t buf[FUZZ_MAX_DGRAM];
	uint8_t cbuf[CMSG_SPACE(sizeof(int))];
	struct sockaddr_storage from = {};
	struct iovec iov = { .iov_base = buf };
	struct msghdr m = { .msg_name = &from, .msg_iov = &iov, .msg_iovlen = 1 };
	struct ipaddr src = {};
	struct vrrp_pkt *pkt = NULL;
	char errmsg[256];
	char dump[BUFSIZ];
	ssize_t pktsize;
	uint8_t ctl;
	int family;

	ctl = fuzz_take_byte(&data, &size);
	if (size > sizeof(buf))
		return 0;
	memcpy(buf, data, size);
	iov.iov_len = size;

	family = (ctl & 0x01) ? AF_INET6 : AF_INET;
	if (family == AF_INET) {
		struct sockaddr_in *sin = (struct sockaddr_in *)&from;

		sin->sin_family = AF_INET;
		inet_pton(AF_INET, "192.0.2.1", &sin->sin_addr);
		m.msg_namelen = sizeof(*sin);
	} else {
		struct sockaddr_in6 *sin6 = (struct sockaddr_in6 *)&from;

		sin6->sin6_family = AF_INET6;
		inet_pton(AF_INET6, "fe80::1", &sin6->sin6_addr);
		m.msg_namelen = sizeof(*sin6);
		if (!(ctl & 0x08)) {
			struct cmsghdr *c;
			int hoplimit = 255;

			m.msg_control = cbuf;
			m.msg_controllen = sizeof(cbuf);
			c = CMSG_FIRSTHDR(&m);
			c->cmsg_level = IPPROTO_IPV6;
			c->cmsg_type = IPV6_HOPLIMIT;
			c->cmsg_len = CMSG_LEN(sizeof(int));
			memcpy(CMSG_DATA(c), &hoplimit, sizeof(int));
		}
	}

	pktsize = vrrp_pkt_parse_datagram(family, (ctl & 0x02) ? 2 : 3,
					  !!(ctl & 0x04), &m, size, &src, &pkt,
					  errmsg, sizeof(errmsg));
	if (pktsize > 0 && pkt)
		vrrp_pkt_adver_dump(dump, sizeof(dump), pkt);
	return 0;
}
