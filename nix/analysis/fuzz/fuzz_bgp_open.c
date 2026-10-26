// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: BGP OPEN optional parameters and dynamic capabilities.
 *
 * Input: one control byte, then the payload.
 *   bit 0    0: payload is the OPEN Optional Parameters field, parsed by
 *               bgp_open_option_parse() (capabilities, AS4, add-path,
 *               graceful restart, role, FQDN, software version, ...)
 *            1: payload is a CAPABILITY message body (RFC draft dynamic
 *               capability), parsed by bgp_capability_receive()
 *   bit 1    use the RFC 9072 extended optional-parameters length format
 *
 * Peer capability state is reset before every input so each run is
 * independent of the previous one.
 */
#include "fuzz_bgp_common.h"

static struct peer *peer;

static void setup(void)
{
	fuzz_bgp_init();
	peer = fuzz_bgp_accept_peer();
}

static void reset_peer(void)
{
	peer->cap = PEER_CAP_AS4_ADV | PEER_CAP_DYNAMIC_ADV;
	for (afi_t afi = AFI_IP; afi < AFI_MAX; afi++)
		for (safi_t safi = SAFI_UNICAST; safi < SAFI_MAX; safi++) {
			peer->af_cap[afi][safi] = 0;
			peer->afc_recv[afi][safi] = 0;
			peer->afc_nego[afi][safi] = 0;
		}
	UNSET_FLAG(peer->sflags, PEER_STATUS_EXT_OPT_PARAMS_LENGTH);
	peer->connection->status = Established;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	int capability = 0;
	uint8_t ctl;

	FUZZ_ONCE(setup());

	ctl = fuzz_take_byte(&data, &size);
	if (size > BGP_MAX_PACKET_SIZE - BGP_HEADER_SIZE)
		return 0;

	reset_peer();
	if (ctl & 0x02)
		SET_FLAG(peer->sflags, PEER_STATUS_EXT_OPT_PARAMS_LENGTH);
	fuzz_bgp_load(peer, data, size);

	if (ctl & 0x01) {
		fuzz_bgp_enable_afs(peer, true);
		bgp_capability_receive(peer->connection, size);
	} else {
		bgp_open_option_parse(peer->connection, size, &capability);
	}
	return 0;
}
