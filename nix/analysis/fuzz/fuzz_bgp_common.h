// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * BGP fuzz setup shared by the fuzz_bgp_* harnesses. The init sequence is
 * the one tests/bgpd/test_attr_parse.c, test_capability.c and
 * test_orf_defer.c use to drive bgpd's parsers without sockets or zebra.
 */
#ifndef FRR_NIX_FUZZ_BGP_COMMON_H
#define FRR_NIX_FUZZ_BGP_COMMON_H

#include <zebra.h>

#include "frr_pthread.h"
#include "memory.h"
#include "privs.h"
#include "qobj.h"
#include "sockunion.h"
#include "stream.h"
#include "vrf.h"
#include "vty.h"

#include "bgpd/bgpd.h"
#include "bgpd/bgp_attr.h"
#include "bgpd/bgp_community_alias.h"
#include "bgpd/bgp_debug.h"
#include "bgpd/bgp_label.h"
#include "bgpd/bgp_network.h"
#include "bgpd/bgp_open.h"
#include "bgpd/bgp_packet.h"
#include "bgpd/bgp_route.h"
#include "bgpd/bgp_updgrp.h"
#include "bgpd/bgp_vty.h"

#include "fuzz_harness.h"

/* need these to link in libbgp */
struct zebra_privs_t bgpd_privs = {};
struct event_loop *master;

static struct bgp *fuzz_bgp;
static as_t fuzz_asn = 65000;

/*
 * Enable every configurable AFI/SAFI so MP_REACH/UNREACH and capabilities are
 * accepted. Pairs afindex() rejects (e.g. L2VPN/MPLS-VPN) can never be
 * negotiated by bgpd; enabling them sends routes down paths that assume
 * otherwise (rfapi it_ce has no L2VPN table).
 */
static inline void fuzz_bgp_enable_afs(struct peer *peer, bool negotiated)
{
	for (afi_t afi = AFI_IP; afi < AFI_MAX; afi++)
		for (safi_t safi = SAFI_UNICAST; safi < SAFI_MAX; safi++) {
			if (afindex(afi, safi) >= BGP_AF_MAX)
				continue;
			peer->afc[afi][safi] = 1;
			peer->afc_adv[afi][safi] = 1;
			if (negotiated) {
				peer->afc_recv[afi][safi] = 1;
				peer->afc_nego[afi][safi] = 1;
			}
		}
}

/*
 * Full bgpd init (bgp_init + I/O pthreads) as in test_orf_defer.c; needed
 * once a harness reaches bgp_update() or bgp_process_packet().
 */
static inline void fuzz_bgp_init(void)
{
	qobj_init();
	cmd_init(1);
	zlog_aux_init("NONE: ", LOG_EMERG);
	master = event_master_create(NULL);
	bgp_master_init(master, BGP_SOCKET_SNDBUF_SIZE, list_new());
	bgp_option_set(BGP_OPT_NO_LISTEN);
	vrf_init(NULL, NULL, NULL, NULL);
	frr_pthread_init();
	bgp_init(0);
	bgp_pthreads_run();

	if (bgp_get(&fuzz_bgp, &fuzz_asn, NULL, BGP_INSTANCE_TYPE_DEFAULT, NULL,
		    ASNOTATION_PLAIN) < 0)
		abort();
}

/* An accepted (unconfigured) peer with a stream to parse from. */
static inline struct peer *fuzz_bgp_accept_peer(void)
{
	struct peer *peer = peer_create_accept(fuzz_bgp, NULL);

	peer->host = (char *)"fuzz";
	peer->connection = bgp_peer_connection_new(peer, NULL, UNKNOWN);
	peer->connection->status = Established;
	peer->connection->curr = stream_new(BGP_MAX_PACKET_SIZE);
	peer->local_as = fuzz_asn;
	peer->as_type = AS_SPECIFIED;
	SET_FLAG(peer->cap, PEER_CAP_AS4_RCV | PEER_CAP_AS4_ADV);
	fuzz_bgp_enable_afs(peer, false);
	return peer;
}

/*
 * Load data into the peer's current-packet stream as bgp_io would: header
 * included (NOTIFICATION paths stream_dup() the whole packet), getp past it.
 */
static inline void fuzz_bgp_load(struct peer *peer, const uint8_t *data, size_t size)
{
	struct stream *s = peer->connection->curr;

	stream_reset(s);
	bgp_packet_set_marker(s, BGP_MSG_OPEN);
	stream_write(s, data, size);
	bgp_packet_set_size(s);
	stream_set_getp(s, BGP_HEADER_SIZE);
}

#endif
