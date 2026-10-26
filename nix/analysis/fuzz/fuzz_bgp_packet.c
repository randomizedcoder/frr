// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: whole BGP messages through bgp_process_packet().
 *
 * Input: one selector byte, then the message body (everything after the
 * 19-byte header). The harness writes the marker, length and type itself
 * so libFuzzer spends no effort on framing.
 *   selector % 4:  0 UPDATE, 1 ROUTE-REFRESH (with ORF), 2 CAPABILITY,
 *                  3 KEEPALIVE
 *
 * OPEN and NOTIFICATION are excluded: they drive the FSM to tear the
 * session down, which needs the real event loop. The peer is a configured
 * neighbor with all AFI/SAFIs negotiated, set back to Established before
 * every message, using the queueing pattern of tests/bgpd/test_orf_defer.c.
 */
#include "fuzz_bgp_common.h"

static struct peer *peer;

static const uint8_t msg_types[] = {
	BGP_MSG_UPDATE,
	BGP_MSG_ROUTE_REFRESH_NEW,
	BGP_MSG_CAPABILITY,
	BGP_MSG_KEEPALIVE,
};

static void setup(void)
{
	union sockunion su;

	fuzz_bgp_init();

	str2sockunion("192.0.2.2", &su);
	peer = peer_create(&su, NULL, fuzz_bgp, 65001, fuzz_asn, AS_SPECIFIED,
			   NULL, true, NULL, CONNECTION_OUTGOING);
	if (!peer)
		abort();
	/* afindex() folds invalid pairs (e.g. IPv6/BGP-LS) onto one slot. */
	for (afi_t afi = AFI_IP; afi < AFI_MAX; afi++)
		for (safi_t safi = SAFI_UNICAST; safi < SAFI_MAX; safi++)
			if (afindex(afi, safi) < BGP_AF_MAX &&
			    !peer_af_find(peer, afi, safi))
				peer_activate(peer, afi, safi);

	SET_FLAG(peer->cap, PEER_CAP_REFRESH_ADV | PEER_CAP_REFRESH_RCV |
				    PEER_CAP_AS4_ADV | PEER_CAP_AS4_RCV |
				    PEER_CAP_DYNAMIC_ADV | PEER_CAP_DYNAMIC_RCV);
	for (afi_t afi = AFI_IP; afi < AFI_MAX; afi++)
		for (safi_t safi = SAFI_UNICAST; safi < SAFI_MAX; safi++)
			if (afindex(afi, safi) < BGP_AF_MAX)
				SET_FLAG(peer->af_cap[afi][safi],
					 PEER_CAP_ORF_PREFIX_RM_ADV |
						 PEER_CAP_ORF_PREFIX_SM_RCV);
	fuzz_bgp_enable_afs(peer, true);
}

static bool min_size_ok(uint8_t type, size_t size)
{
	switch (type) {
	case BGP_MSG_UPDATE:
		return size >= BGP_MSG_UPDATE_MIN_SIZE;
	case BGP_MSG_ROUTE_REFRESH_NEW:
	case BGP_MSG_ROUTE_REFRESH_OLD:
		return size >= BGP_MSG_ROUTE_REFRESH_MIN_SIZE;
	case BGP_MSG_CAPABILITY:
		return size >= BGP_MSG_CAPABILITY_MIN_SIZE;
	case BGP_MSG_KEEPALIVE:
		return size == BGP_MSG_KEEPALIVE_MIN_SIZE;
	}
	return true;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	struct event t = { .yield = EVENT_YIELD_TIME_SLOT };
	struct stream *s;
	uint8_t type;

	FUZZ_ONCE(setup());

	type = msg_types[fuzz_take_byte(&data, &size) % array_size(msg_types)];
	if (size > BGP_EXTENDED_MESSAGE_MAX_PACKET_SIZE - BGP_HEADER_SIZE)
		return 0;

	/* bgp_io.c validate_header() enforces these before dispatch. */
	if (!min_size_ok(type, BGP_HEADER_SIZE + size))
		return 0;

	if (size > BGP_STANDARD_MESSAGE_MAX_PACKET_SIZE - BGP_HEADER_SIZE)
		SET_FLAG(peer->cap, PEER_CAP_EXTENDED_MESSAGE_ADV |
					    PEER_CAP_EXTENDED_MESSAGE_RCV);
	peer->connection->status = Established;

	s = stream_new(BGP_HEADER_SIZE + size);
	bgp_packet_set_marker(s, type);
	stream_put(s, data, size);
	bgp_packet_set_size(s);

	t.master = master;
	monotime(&t.real);
	frr_with_mutex (&peer->connection->io_mtx) {
		stream_fifo_push(peer->connection->ibuf, s);
	}
	frr_with_mutex (&bm->peer_connection_mtx) {
		peer_connection_fifo_add_tail(&bm->connection_fifo,
					      peer->connection);
	}
	bgp_process_packet(&t);

	/* The event loop never runs: drop anything re-queued. */
	frr_with_mutex (&bm->peer_connection_mtx) {
		while (peer_connection_fifo_pop(&bm->connection_fifo))
			;
	}
	frr_with_mutex (&peer->connection->io_mtx) {
		stream_fifo_clean(peer->connection->ibuf);
	}
	return 0;
}
