// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: ZAPI message body decoders in lib/zclient.c.
 *
 * Input: one selector byte, then a ZAPI message body (after the 10-byte
 * ZAPI header). The selector picks the decoder. Zebra itself runs most of
 * these on messages from client daemons (route, label, PBR, SR policy,
 * opaque, neighbor), so they are the zebra-side attack surface reachable
 * from any process that can connect to the zserv socket; the interface and
 * notify readers run in every daemon on messages from zebra.
 */
#include <zebra.h>

#include "if.h"
#include "memory.h"
#include "nexthop.h"
#include "prefix.h"
#include "srv6.h"
#include "stream.h"
#include "vrf.h"
#include "zclient.h"

#include "fuzz_harness.h"

struct event_loop *master;

static void setup(void)
{
	zlog_aux_init("NONE: ", LOG_EMERG);
	vrf_init(NULL, NULL, NULL, NULL);
}

static void decode(uint8_t sel, struct stream *s)
{
	switch (sel % 22) {
	case 0: {
		struct zapi_route api = {};

		zapi_route_decode(s, &api);
		break;
	}
	case 1: {
		struct zapi_nexthop nh = {};
		uint32_t flags, msg;

		/* stream_getl() asserts on short input; the daemon gets these from
		 * the already-validated route header. */
		if (STREAM_READABLE(s) < 8)
			break;
		flags = stream_getl(s);
		msg = stream_getl(s);
		zapi_nexthop_decode(s, &nh, flags, msg);
		break;
	}
	case 2: {
		struct zapi_labels zl = {};

		zapi_labels_decode(s, &zl);
		break;
	}
	case 3: {
		struct zapi_sr_policy zp = {};

		zapi_sr_policy_decode(s, &zp);
		break;
	}
	case 4: {
		struct zapi_sr_policy zp = {};

		zapi_sr_policy_notify_status_decode(s, &zp);
		break;
	}
	case 5: {
		struct srv6_locator loc = {};

		zapi_srv6_locator_decode(s, &loc);
		break;
	}
	case 6: {
		struct srv6_locator_chunk c = {};

		zapi_srv6_locator_chunk_decode(s, &c);
		break;
	}
	case 7: {
		struct zapi_opaque_msg info = {};

		zclient_opaque_decode(s, &info);
		break;
	}
	case 8: {
		struct zapi_opaque_reg_info info = {};

		zapi_opaque_reg_decode(s, &info);
		break;
	}
	case 9: {
		struct zapi_opaque_notif_info info = {};

		zclient_opaque_notif_decode(s, &info);
		break;
	}
	case 10: {
		struct zapi_neigh_ip api = {};

		zclient_neigh_ip_decode(s, &api);
		break;
	}
	case 11: {
		struct prefix p = {};
		uint32_t table;
		enum zapi_route_notify_owner note;
		afi_t afi;
		safi_t safi;

		zapi_route_notify_decode(s, &p, &table, &note, &afi, &safi);
		break;
	}
	case 12: {
		uint32_t seq, prio, unique;
		char ifname[IFNAMSIZ + 1];
		enum zapi_rule_notify_owner note;

		zapi_rule_notify_decode(s, &seq, &prio, &unique, ifname, &note);
		break;
	}
	case 13: {
		uint32_t id;
		enum zapi_nhg_notify_owner note;

		zapi_nhg_notify_decode(s, &id, &note);
		break;
	}
	case 14: {
		struct srv6_sid_ctx ctx = {};
		struct in6_addr sid;
		uint32_t func, wide;
		enum zapi_srv6_sid_notify note;
		char loc[SRV6_LOCNAME_SIZE];

		zapi_srv6_sid_notify_decode(s, &ctx, &sid, &func, &wide, &note,
					    loc, sizeof(loc));
		break;
	}
	case 15: {
		enum zebra_error_types err;

		zapi_error_decode(s, &err);
		break;
	}
	case 16: {
		struct zapi_cap api = {};

		zapi_capabilities_decode(s, &api);
		break;
	}
	case 17: {
		struct zapi_client_close_info info = {};

		zapi_client_close_notify_decode(s, &info);
		break;
	}
	case 18: {
		struct prefix rid;

		zebra_router_id_update_read(s, &rid);
		break;
	}
	case 19:
		zebra_interface_state_read(s, VRF_DEFAULT);
		break;
	case 20:
		zebra_interface_address_read(ZEBRA_INTERFACE_ADDRESS_ADD, s,
					     VRF_DEFAULT);
		break;
	case 21: {
		bool changed;

		zebra_interface_link_params_read(s, VRF_DEFAULT, &changed);
		break;
	}
	}
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	struct stream *s;
	uint8_t sel;

	FUZZ_ONCE(setup());

	sel = fuzz_take_byte(&data, &size);
	if (size > ZEBRA_MAX_PACKET_SIZ)
		return 0;

	s = stream_new(size ? size : 1);
	stream_put(s, data, size);
	decode(sel, s);
	stream_free(s);
	return 0;
}
