// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: BGP UPDATE path attributes.
 *
 * Input: one control byte, then the Path Attributes field of an UPDATE.
 *   bit 0    peer is eBGP (else iBGP)
 *   bit 1    2-octet AS peer (AS4 capability not negotiated)
 *   bit 2    message carries NLRI (affects mandatory-attribute checks)
 *   bit 3    feed MP_REACH/MP_UNREACH NLRI to bgp_nlri_parse() on success
 *
 * Drives bgp_attr_parse() (all attribute decoders: AS_PATH, communities,
 * MP_REACH/UNREACH, prefix-SID, AIGP, tunnel encap, BGP-LS, OTC, ...) and
 * optionally the per-AFI NLRI decoders it hands off to.
 */
#include "fuzz_bgp_common.h"

static struct peer *peer;

/*
 * Full bgp_init(): the MP NLRI path reaches bgp_update() and from there
 * RFAPI/VNC, which needs vnc_zebra_init() (the lighter test_attr_parse.c
 * init leaves zclient_vnc NULL and crashes in vnc_zebra_add_del_prefix()).
 */
static void setup(void)
{
	fuzz_bgp_init();
	peer = fuzz_bgp_accept_peer();
	SET_FLAG(peer->af_flags[AFI_IP][SAFI_UNICAST], PEER_FLAG_SEND_COMMUNITY);
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	struct attr attr = {};
	struct bgp_nlri mp_update = {};
	struct bgp_nlri mp_withdraw = {};
	enum bgp_attr_parse_ret ret;
	uint8_t ctl;

	FUZZ_ONCE(setup());

	ctl = fuzz_take_byte(&data, &size);
	if (size > BGP_MAX_PACKET_SIZE - BGP_HEADER_SIZE)
		return 0;

	peer->as = (ctl & 0x01) ? 65001 : fuzz_asn;
	peer->sort = (ctl & 0x01) ? BGP_PEER_EBGP : BGP_PEER_IBGP;
	if (ctl & 0x02)
		UNSET_FLAG(peer->cap, PEER_CAP_AS4_RCV | PEER_CAP_AS4_ADV);
	else
		SET_FLAG(peer->cap, PEER_CAP_AS4_RCV | PEER_CAP_AS4_ADV);

	fuzz_bgp_load(peer, data, size);
	ret = bgp_attr_parse(peer->connection, &attr, size, &mp_update,
			     &mp_withdraw, !!(ctl & 0x04));

	/* bgp_update_receive() skips NLRI for AFI/SAFIs not enabled on the peer. */
	if ((ctl & 0x08) && ret == BGP_ATTR_PARSE_PROCEED) {
		if (mp_update.length && peer->afc[mp_update.afi][mp_update.safi])
			bgp_nlri_parse(peer, &attr, &mp_update, 0);
		if (mp_withdraw.length &&
		    peer->afc[mp_withdraw.afi][mp_withdraw.safi])
			bgp_nlri_parse(peer, &attr, &mp_withdraw, 1);
	}

	bgp_attr_unintern_sub(&attr);
	return 0;
}
