// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * BGP Flowspec PBR debug output, ICMP expansion and withdrawal.
 *
 * Include bgp_pbr.c to capture debug output and stub Zebra sends.
 * Run each dump case in a child process to isolate crashes.
 */

#include <zebra.h>

#include <sys/wait.h>

#include "prefix.h"
#include "zclient.h"
#include "jhash.h"
#include "pbr.h"
#include "lib/printfrr.h"
#include "lib/lib_errors.h"
#include "bgpd/bgpd.h"
#include "bgpd/bgp_pbr.h"
#include "bgpd/bgp_debug.h"
#include "bgpd/bgp_flowspec_util.h"
#include "bgpd/bgp_ecommunity.h"
#include "bgpd/bgp_route.h"
#include "bgpd/bgp_attr.h"
#include "bgpd/bgp_zebra.h"
#include "bgpd/bgp_mplsvpn.h"
#include "bgpd/bgp_flowspec_private.h"
#include "bgpd/bgp_errors.h"

static char captured[512];

static void test_zlog_debug(const char *fmt, ...) PRINTFRR(1, 2);
static void test_zlog_debug(const char *fmt, ...)
{
	va_list ap;

	va_start(ap, fmt);
	vsnprintfrr(captured, sizeof(captured), fmt, ap);
	va_end(ap);
}

/* The ipset entry encodes ICMP type and code as source and destination
 * port ranges. A zero maximum denotes an exact match, including exact 0.
 */
struct icmp_entry {
	uint16_t type, type_max, code, code_max;
	uint8_t dscp;
};

struct sent_entry {
	uint16_t src_min, src_max, dst_min, dst_max;
	uint8_t protocol, dscp;
};

static struct sent_entry entries[4];
static size_t nentries;

static struct sent_entry entry_values(const struct bgp_pbr_match_entry *entry)
{
	return (struct sent_entry){
		.src_min = entry->src_port_min,
		.src_max = entry->src_port_max,
		.dst_min = entry->dst_port_min,
		.dst_max = entry->dst_port_max,
		.protocol = entry->proto,
		.dscp = entry->backpointer->dscp_value,
	};
}

/* Record the action reference count at each Zebra delete. */
static char removals[128];

static void record_removal(const char *what, const struct bgp_pbr_action *action)
{
	char event[32];

	snprintfrr(event, sizeof(event), "%s(%u) ", what, action->refcnt);
	strlcat(removals, event, sizeof(removals));
}

static void record_entry(struct bgp_pbr_match_entry *entry, bool install)
{
	if (!install) {
		record_removal("entry", entry->backpointer->action);
		return;
	}

	if (nentries < array_size(entries))
		entries[nentries] = entry_values(entry);
	nentries++;
}

static void record_set(struct bgp_pbr_match *match, bool install)
{
	if (!install)
		record_removal("set", match->action);
}

static void record_table(struct bgp_pbr_action *action, struct bgp_pbr_match *match, bool install)
{
	if (!install)
		record_removal("table", action);
}

#define bgp_send_pbr_ipset_match		     record_set
#define bgp_send_pbr_iptable			     record_table
#define bgp_send_pbr_ipset_entry_match		     record_entry
#undef zlog_debug
#define zlog_debug test_zlog_debug
#include "bgpd/bgp_pbr.c"
#undef zlog_debug
#undef bgp_send_pbr_ipset_entry_match
#undef bgp_send_pbr_iptable
#undef bgp_send_pbr_ipset_match

/* need these to link in libbgp */
struct zebra_privs_t bgpd_privs = {};
struct event_loop *master;

enum kind { POSITIVE, NEGATIVE, BOUNDARY, CORNER };
static const char *const kind2str[] = { "positive", "negative", "boundary", "corner" };

/* Child exit codes, distinct from the sanitizers' error exit code (1). */
#define EXIT_MATCH    10
#define EXIT_MISMATCH 11
#define EXIT_BAD_ROW  12

struct range {
	bool set;
	uint16_t min, max;
};

struct valmask {
	bool set;
	uint16_t val, mask;
};

struct tcase {
	const char *description;
	enum kind kind;
	bool null_filter;
	bool add;
	const char *src;
	uint8_t protocol;
	struct range src_port, dst_port, pkt_len;
	struct valmask tcp_flags, dscp, flow_label, pkt_len_val;
	/* expected protocol text and match text; the match text is the part
	 * built in the 64-byte buffer, and match_len is its length
	 */
	const char *proto;
	const char *match;
	size_t match_len;
};

/* 52 characters: TCP source, destination and packet length ranges */
#define RANGES_52 "from [65535:65535]to [65535:65535] len [65535:65535]"
/* 51 characters: the same with a 4-digit packet length minimum */
#define RANGES_51 "from [65535:65535]to [65535:65535] len [6553:65535]"

static const struct tcase tcases[] = {
	{ .description = "TCP source and destination port ranges",
	  .kind = POSITIVE,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 80, 80 },
	  .dst_port = { true, 1024, 2048 },
	  .proto = "proto 6",
	  .match = "from [80:80]to [1024:2048]",
	  .match_len = 26 },
	{ .description = "ICMP type and code",
	  .kind = POSITIVE,
	  .add = true,
	  .protocol = IPPROTO_ICMP,
	  .src_port = { true, 8, 0 },
	  .dst_port = { true, 0, 0 },
	  .proto = "proto 1",
	  .match = "type 8, code 0",
	  .match_len = 14 },
	{ .description = "UDP packet length range",
	  .kind = POSITIVE,
	  .add = true,
	  .protocol = IPPROTO_UDP,
	  .pkt_len = { true, 64, 1500 },
	  .proto = "proto 17",
	  .match = " len [64:1500]",
	  .match_len = 14 },
	{ .description = "DSCP and flow label are both shown",
	  .kind = POSITIVE,
	  .add = true,
	  .dscp = { true, 10, 0 },
	  .flow_label = { true, 5, 1 },
	  .proto = "",
	  .match = " dscp 10! flow_label 5",
	  .match_len = 22 },
	{ .description = "negated packet length value",
	  .kind = NEGATIVE,
	  .add = true,
	  .protocol = IPPROTO_UDP,
	  .pkt_len_val = { true, 1500, 1 },
	  .proto = "proto 17",
	  .match = " ! len 1500",
	  .match_len = 11 },
	{ .description = "ports are not shown for a protocol other than TCP, UDP or ICMP",
	  .kind = NEGATIVE,
	  .add = true,
	  .protocol = IPPROTO_GRE,
	  .src_port = { true, 80, 80 },
	  .proto = "proto 47",
	  .match = "",
	  .match_len = 0 },
	{ .description = "NULL filter logs nothing", .kind = NEGATIVE, .null_filter = true },
	{ .description = "63-character match text fits",
	  .kind = BOUNDARY,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 65535, 65535 },
	  .dst_port = { true, 65535, 65535 },
	  .pkt_len = { true, 6553, 65535 },
	  .tcp_flags = { true, 1, 1 },
	  .proto = "proto 6",
	  .match = RANGES_51 "tcpflags 1/1",
	  .match_len = 63 },
	{ .description = "64-character match text is not truncated",
	  .kind = BOUNDARY,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 65535, 65535 },
	  .dst_port = { true, 65535, 65535 },
	  .pkt_len = { true, 65535, 65535 },
	  .tcp_flags = { true, 1, 1 },
	  .proto = "proto 6",
	  .match = RANGES_52 "tcpflags 1/1",
	  .match_len = 64 },
	{ .description = "64-character match text followed by DSCP",
	  .kind = BOUNDARY,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 65535, 65535 },
	  .dst_port = { true, 65535, 65535 },
	  .pkt_len = { true, 65535, 65535 },
	  .tcp_flags = { true, 1, 1 },
	  .dscp = { true, 46, 0 },
	  .proto = "proto 6",
	  .match = RANGES_52 "tcpflags 1/1 dscp 46",
	  .match_len = 72 },
	{ .description = "65-character match text followed by DSCP",
	  .kind = BOUNDARY,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 65535, 65535 },
	  .dst_port = { true, 65535, 65535 },
	  .pkt_len = { true, 65535, 65535 },
	  .tcp_flags = { true, 16, 1 },
	  .dscp = { true, 46, 0 },
	  .proto = "proto 6",
	  .match = RANGES_52 "tcpflags 10/1 dscp 46",
	  .match_len = 73 },
	{ .description = "every field at its maximum gives the longest match text",
	  .kind = BOUNDARY,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 65535, 65535 },
	  .dst_port = { true, 65535, 65535 },
	  .pkt_len = { true, 65535, 65535 },
	  .tcp_flags = { true, 0xffff, 0xffff },
	  .dscp = { true, 65535, 1 },
	  .flow_label = { true, 65535, 1 },
	  .proto = "proto 6",
	  .match = RANGES_52 "tcpflags ffff/ffff! dscp 65535! flow_label 65535",
	  .match_len = 100 },
	{ .description = "default route source prefix /0",
	  .kind = BOUNDARY,
	  .add = true,
	  .src = "0.0.0.0/0",
	  .proto = "",
	  .match = "",
	  .match_len = 0 },
	{ .description = "host source prefix /32",
	  .kind = BOUNDARY,
	  .add = true,
	  .src = "192.0.2.1/32",
	  .proto = "",
	  .match = "",
	  .match_len = 0 },
	{ .description = "TCP flags imply TCP only in debug output",
	  .kind = CORNER,
	  .add = true,
	  .tcp_flags = { true, 2, 2 },
	  .proto = "proto 6",
	  .match = "tcpflags 2/2",
	  .match_len = 12 },
	{ .description = "port range with max 0 shows min twice",
	  .kind = CORNER,
	  .add = true,
	  .protocol = IPPROTO_TCP,
	  .src_port = { true, 22, 0 },
	  .proto = "proto 6",
	  .match = "from [22:22]",
	  .match_len = 12 },
	{ .description = "removal with a source prefix and no match fields",
	  .kind = CORNER,
	  .add = false,
	  .src = "10.0.0.0/8",
	  .proto = "",
	  .match = "",
	  .match_len = 0 },
	{ .description = "IPv6 source prefix",
	  .kind = CORNER,
	  .add = true,
	  .src = "2001:db8::/32",
	  .proto = "",
	  .match = "",
	  .match_len = 0 },
};

static struct bgp_pbr_range_port *set_range(const struct range *r, struct bgp_pbr_range_port *out)
{
	if (!r->set)
		return NULL;
	out->min_port = r->min;
	out->max_port = r->max;
	return out;
}

static struct bgp_pbr_val_mask *set_valmask(const struct valmask *v, struct bgp_pbr_val_mask *out)
{
	if (!v->set)
		return NULL;
	out->val = v->val;
	out->mask = v->mask;
	return out;
}

/* the whole log line the case should produce ("" when nothing is logged) */
static void expected_line(const struct tcase *tc, char *buf, size_t size)
{
	if (tc->null_filter) {
		buf[0] = '\0';
		return;
	}
	snprintfrr(buf, size, "BGP: %s FS PBR from %s to <all>, %s %s",
		   tc->add ? "adding" : "removing", tc->src ? tc->src : "<all>", tc->proto,
		   tc->match);
}

static int run_case(const struct tcase *tc)
{
	struct bgp_pbr_filter bpf = {};
	struct bgp_pbr_range_port src_port, dst_port, pkt_len;
	struct bgp_pbr_val_mask tcp_flags, dscp, flow_label, pkt_len_val;
	struct prefix src;
	char expected[512];

	bpf.protocol = tc->protocol;
	if (tc->src) {
		if (!str2prefix(tc->src, &src))
			return EXIT_BAD_ROW;
		bpf.src = &src;
	}
	bpf.src_port = set_range(&tc->src_port, &src_port);
	bpf.dst_port = set_range(&tc->dst_port, &dst_port);
	bpf.pkt_len = set_range(&tc->pkt_len, &pkt_len);
	bpf.tcp_flags = set_valmask(&tc->tcp_flags, &tcp_flags);
	bpf.dscp = set_valmask(&tc->dscp, &dscp);
	bpf.flow_label = set_valmask(&tc->flow_label, &flow_label);
	bpf.pkt_len_val = set_valmask(&tc->pkt_len_val, &pkt_len_val);

	captured[0] = '\0';
	bgp_pbr_dump_entry(tc->null_filter ? NULL : &bpf, tc->add);
	if (bpf.protocol != tc->protocol) {
		printf("    filter protocol changed from %u to %u\n", tc->protocol, bpf.protocol);
		return EXIT_MISMATCH;
	}

	expected_line(tc, expected, sizeof(expected));
	printf("    got: \"%s\"\n", captured);
	return strcmp(captured, expected) ? EXIT_MISMATCH : EXIT_MATCH;
}

struct icmp_case {
	const char *description;
	enum kind kind;
	struct bgp_pbr_entry_main rule;
	struct icmp_entry expected[array_size(entries)];
	size_t count;
	bool rejected;
};

#define EQ(v)                                                                                     \
	{ .value = (v),                                                                           \
	  .compare_operator = OPERATOR_COMPARE_EQUAL_TO,                                          \
	  .unary_operator = OPERATOR_UNARY_OR }

#define ICMP_RANGE(lo, hi)                                                                         \
	{                                                                                          \
		{ .value = (lo),                                                                   \
		  .compare_operator = OPERATOR_COMPARE_GREATER_THAN | OPERATOR_COMPARE_EQUAL_TO }, \
		{                                                                                  \
			.value = (hi),                                                             \
			.compare_operator = OPERATOR_COMPARE_LESS_THAN |                           \
					    OPERATOR_COMPARE_EQUAL_TO,                             \
			.unary_operator = OPERATOR_UNARY_AND                                       \
		}                                                                                  \
	}

/* Two DSCP values cause the same filter to be expanded twice. */
static const struct icmp_case icmp_cases[] = {
	{ .description = "ICMP type and code lists give every combination",
	  .kind = POSITIVE,
	  .rule = { .match_icmp_type_num = 2,
		    .icmp_type = { EQ(3), EQ(11) },
		    .match_icmp_code_num = 2,
		    .icmp_code = { EQ(1), EQ(2) } },
	  .expected = { { .type = 3, .code = 1 },
			{ .type = 3, .code = 2 },
			{ .type = 11, .code = 1 },
			{ .type = 11, .code = 2 } },
	  .count = 4 },
	{ .description = "ICMP type list without a code matches any code",
	  .kind = BOUNDARY,
	  .rule = { .match_icmp_type_num = 2, .icmp_type = { EQ(3), EQ(11) } },
	  .expected = { { .type = 3, .code_max = 255 }, { .type = 11, .code_max = 255 } },
	  .count = 2 },
	{ .description = "ICMP code list without a type matches any type",
	  .kind = BOUNDARY,
	  .rule = { .match_icmp_code_num = 2, .icmp_code = { EQ(1), EQ(2) } },
	  .expected = { { .type_max = 255, .code = 1 }, { .type_max = 255, .code = 2 } },
	  .count = 2 },
	{ .description = "ICMP code list keeps the type for both DSCP values",
	  .kind = CORNER,
	  .rule = { .match_icmp_type_num = 1,
		    .icmp_type = { EQ(3) },
		    .match_icmp_code_num = 2,
		    .icmp_code = { EQ(1), EQ(2) },
		    .match_dscp_num = 2,
		    .dscp = { EQ(10), EQ(20) } },
	  .expected = { { .type = 3, .code = 1, .dscp = 10 },
			{ .type = 3, .code = 2, .dscp = 10 },
			{ .type = 3, .code = 1, .dscp = 20 },
			{ .type = 3, .code = 2, .dscp = 20 } },
	  .count = 4 },
	{ .description = "ICMP type list keeps the code for both DSCP values",
	  .kind = CORNER,
	  .rule = { .match_icmp_type_num = 2,
		    .icmp_type = { EQ(3), EQ(11) },
		    .match_icmp_code_num = 1,
		    .icmp_code = { EQ(1) },
		    .match_dscp_num = 2,
		    .dscp = { EQ(10), EQ(20) } },
	  .expected = { { .type = 3, .code = 1, .dscp = 10 },
			{ .type = 11, .code = 1, .dscp = 10 },
			{ .type = 3, .code = 1, .dscp = 20 },
			{ .type = 11, .code = 1, .dscp = 20 } },
	  .count = 4 },
	{ .description = "ICMP type list with code zero matches only code zero",
	  .kind = BOUNDARY,
	  .rule = { .match_icmp_type_num = 2,
		    .icmp_type = { EQ(3), EQ(11) },
		    .match_icmp_code_num = 1,
		    .icmp_code = { EQ(0) } },
	  .expected = { { .type = 3, .code = 0 }, { .type = 11, .code = 0 } },
	  .count = 2 },
	{ .description = "ICMP type list preserves the code range",
	  .kind = BOUNDARY,
	  .rule = { .match_icmp_type_num = 2,
		    .icmp_type = { EQ(3), EQ(11) },
		    .match_icmp_code_num = 2,
		    .icmp_code = ICMP_RANGE(1, 5) },
	  .expected = { { .type = 3, .code = 1, .code_max = 5 },
			{ .type = 11, .code = 1, .code_max = 5 } },
	  .count = 2 },
	{ .description = "ICMP type range with a code list is rejected",
	  .kind = NEGATIVE,
	  .rejected = true,
	  .rule = { .match_icmp_type_num = 2,
		    .icmp_type = ICMP_RANGE(3, 5),
		    .match_icmp_code_num = 2,
		    .icmp_code = { EQ(1), EQ(2) } } },
};
#undef ICMP_RANGE

static int hash_alloc_walk(void *arg, struct memgroup *mg, struct memtype *mt)
{
	if (!mt || strcmp(mt->name, "Hash"))
		return 0;

	*(size_t *)arg = mtype_stats_alloc(mt);
	return 1;
}

/* LeakSanitizer misses a lost hash: lib/hash.c keeps every hash on a list. */
static size_t hash_allocs(void)
{
	size_t count = 0;

	if (!qmem_walk(hash_alloc_walk, &count)) {
		fprintf(stderr, "Hash allocation counter not found\n");
		exit(EXIT_FAILURE);
	}
	return count;
}

static bool check_hash_allocs(size_t before)
{
	size_t after = hash_allocs();

	if (after == before)
		return true;

	printf("    hash allocations before: %zu, after: %zu\n", before, after);
	return false;
}

static bool prepare_drop_rule(struct bgp_pbr_entry_main *api)
{
	api->type = BGP_PBR_IPSET;
	api->afi = AFI_IP;
	api->match_bitmask = PREFIX_SRC_PRESENT;
	str2prefix("192.0.2.0/24", &api->src_prefix);
	api->action_num = 1;
	api->actions[0].action = ACTION_TRAFFICRATE; /* zero rate means drop */
	return bgp_pbr_validate_policy_route(api);
}

/* Every row installs these three rules for one prefix, then withdraws some. */
enum rule { RULE_ANY, RULE_TCP, RULE_UDP, RULE_COUNT };
static const char *const rule2str[] = { "any", "TCP", "UDP" };
static const uint8_t rule2proto[] = { 0, IPPROTO_TCP, IPPROTO_UDP };

struct protocol_case {
	const char *description;
	enum kind kind;
	enum rule withdraw[RULE_COUNT];
	size_t nwithdraw;
	unsigned int expected[RULE_COUNT]; /* entries per protocol */
};

static const struct protocol_case protocol_cases[] = {
	{ .description = "TCP withdrawal leaves UDP and any protocol",
	  .kind = POSITIVE,
	  .withdraw = { RULE_TCP },
	  .nwithdraw = 1,
	  .expected = { [RULE_ANY] = 1, [RULE_UDP] = 1 } },
	{ .description = "UDP withdrawal leaves TCP and any protocol",
	  .kind = POSITIVE,
	  .withdraw = { RULE_UDP },
	  .nwithdraw = 1,
	  .expected = { [RULE_ANY] = 1, [RULE_TCP] = 1 } },
	{ .description = "any-protocol withdrawal leaves TCP and UDP",
	  .kind = POSITIVE,
	  .withdraw = { RULE_ANY },
	  .nwithdraw = 1,
	  .expected = { [RULE_TCP] = 1, [RULE_UDP] = 1 } },
	{ .description = "withdrawing all three rules leaves nothing",
	  .kind = BOUNDARY,
	  .withdraw = { RULE_ANY, RULE_TCP, RULE_UDP },
	  .nwithdraw = 3 },
	{ .description = "a repeated TCP withdrawal removes nothing more",
	  .kind = CORNER,
	  .withdraw = { RULE_TCP, RULE_TCP },
	  .nwithdraw = 2,
	  .expected = { [RULE_ANY] = 1, [RULE_UDP] = 1 } },
};

static bool check_rules(struct bgp *bgp, const char *stage, const unsigned int *expected)
{
	struct list *matches = hash_to_list(bgp->pbr_match_hash);
	struct bgp_pbr_match *match;
	struct listnode *node;
	unsigned int count[RULE_COUNT] = {};
	bool ok = true;

	for (ALL_LIST_ELEMENTS_RO(matches, node, match)) {
		size_t r;

		for (r = 0; r < RULE_COUNT; r++)
			if (match->protocol == rule2proto[r])
				break;
		if (r == RULE_COUNT) {
			printf("    %s: unexpected protocol %u\n", stage, match->protocol);
			ok = false;
			continue;
		}
		count[r]++;
		if (hashcount(match->entry_hash) != expected[r]) {
			printf("    %s: %s has %lu entries, expected %u\n", stage, rule2str[r],
			       hashcount(match->entry_hash), expected[r]);
			ok = false;
		}
	}
	list_delete(&matches);

	for (size_t r = 0; r < RULE_COUNT; r++)
		if (count[r] != !!expected[r]) {
			printf("    %s: got %u %s rules, expected %d\n", stage, count[r],
			       rule2str[r], !!expected[r]);
			ok = false;
		}
	return ok;
}

static bool run_protocol_case(const struct protocol_case *tc)
{
	static struct bgp bgp;
	struct bgp_pbr_entry_main api[RULE_COUNT] = {
		[RULE_TCP] = { .match_protocol_num = 1, .protocol = { EQ(IPPROTO_TCP) } },
		[RULE_UDP] = { .match_protocol_num = 1, .protocol = { EQ(IPPROTO_UDP) } },
	};
	struct bgp_path_info path[RULE_COUNT] = {};
	static const unsigned int all[RULE_COUNT] = { 1, 1, 1 };
	size_t hashes = hash_allocs();
	unsigned long leftover;
	bool ok;

	for (size_t r = 0; r < RULE_COUNT; r++) {
		api[r].match_dscp_num = 1;
		api[r].dscp[0] = (struct bgp_pbr_match_val)EQ(10);
		if (!prepare_drop_rule(&api[r])) {
			printf("    %s rule rejected\n", rule2str[r]);
			return false;
		}
	}

	bgp_pbr_init(&bgp);
	for (size_t r = 0; r < RULE_COUNT; r++)
		bgp_pbr_handle_entry(&bgp, &path[r], &api[r], true);
	ok = check_rules(&bgp, "after install", all);
	for (size_t i = 0; i < tc->nwithdraw; i++)
		bgp_pbr_handle_entry(&bgp, &path[tc->withdraw[i]], &api[tc->withdraw[i]], false);
	if (!check_rules(&bgp, "after withdrawal", tc->expected))
		ok = false;

	for (size_t r = 0; r < RULE_COUNT; r++)
		bgp_pbr_handle_entry(&bgp, &path[r], &api[r], false);
	leftover = hashcount(bgp.pbr_match_hash);
	bgp_pbr_cleanup(&bgp);

	if (leftover) {
		printf("    teardown: %lu ipsets remaining\n", leftover);
		ok = false;
	}
	if (!check_hash_allocs(hashes))
		ok = false;
	return ok;
}

struct port_case {
	const char *description;
	enum kind kind;
	enum rule protocol;
	struct bgp_pbr_match_val src[2];
	uint8_t nsrc;
	struct bgp_pbr_match_val dst[2];
	uint8_t ndst;
	struct sent_entry expected;
	enum rule sibling;
	uint16_t sibling_max;
};

#define LE(v)                                                                                     \
	{ .value = (v),                                                                           \
	  .compare_operator = OPERATOR_COMPARE_LESS_THAN | OPERATOR_COMPARE_EQUAL_TO }
#define LT(v) { .value = (v), .compare_operator = OPERATOR_COMPARE_LESS_THAN }
#define GE(v)                                                                                     \
	{ .value = (v),                                                                           \
	  .compare_operator = OPERATOR_COMPARE_GREATER_THAN | OPERATOR_COMPARE_EQUAL_TO }

static const struct port_case port_cases[] = {
	{ "withdraw TCP source port 443", POSITIVE, RULE_TCP, .src = { EQ(443) }, .nsrc = 1,
	  .expected = { .src_min = 443 } },
	{ "withdraw TCP source port up to 443", BOUNDARY, RULE_TCP, .src = { LE(443) }, .nsrc = 1,
	  .expected = { .src_max = 443 } },
	{ "withdraw TCP destination port 443", POSITIVE, RULE_TCP, .dst = { EQ(443) }, .ndst = 1,
	  .expected = { .dst_min = 443 } },
	{ "withdraw TCP destination port up to 443", BOUNDARY, RULE_TCP, .dst = { LE(443) },
	  .ndst = 1, .expected = { .dst_max = 443 } },
	{ "withdraw source port 443 without a protocol", POSITIVE, RULE_ANY, .src = { EQ(443) },
	  .nsrc = 1, .expected = { .src_min = 443 } },
	{ "withdraw source port up to 443 without a protocol", BOUNDARY, RULE_ANY,
	  .src = { LE(443) }, .nsrc = 1, .expected = { .src_max = 443 } },
	{ "withdraw destination port 443 without a protocol", POSITIVE, RULE_ANY,
	  .dst = { EQ(443) }, .ndst = 1, .expected = { .dst_min = 443 } },
	{ "withdraw destination port up to 443 without a protocol", BOUNDARY, RULE_ANY,
	  .dst = { LE(443) }, .ndst = 1, .expected = { .dst_max = 443 } },
	{ "withdraw TCP destination ports 80 to 443", POSITIVE, RULE_TCP,
	  .dst = { GE(80), LE(443) }, .ndst = 2, .expected = { .dst_min = 80, .dst_max = 443 } },
	{ "withdraw TCP destination ports from 443", BOUNDARY, RULE_TCP, .dst = { GE(443) },
	  .ndst = 1, .expected = { .dst_min = 443 } },
	{ "withdraw TCP destination ports below 444", BOUNDARY, RULE_TCP, .dst = { LT(444) },
	  .ndst = 1, .expected = { .dst_max = 443 } },
	{ "withdrawing TCP ports up to 443 leaves TCP ports up to 80", CORNER, RULE_TCP,
	  .dst = { LE(443) }, .ndst = 1, .expected = { .dst_max = 443 }, .sibling = RULE_TCP,
	  .sibling_max = 80 },
	{ "withdrawing TCP ports up to 443 leaves UDP ports up to 443", NEGATIVE, RULE_TCP,
	  .dst = { LE(443) }, .ndst = 1, .expected = { .dst_max = 443 }, .sibling = RULE_UDP,
	  .sibling_max = 443 },
};

static bool check_ports(struct sent_entry got, struct sent_entry want)
{
	if (got.protocol == want.protocol && got.src_min == want.src_min &&
	    got.src_max == want.src_max && got.dst_min == want.dst_min &&
	    got.dst_max == want.dst_max)
		return true;

	printf("    got proto %u %u:%u -> %u:%u, expected proto %u %u:%u -> %u:%u\n", got.protocol,
	       got.src_min, got.src_max, got.dst_min, got.dst_max, want.protocol, want.src_min,
	       want.src_max, want.dst_min, want.dst_max);
	return false;
}

static void *only_item(struct hash *hash)
{
	struct list *items;
	void *item;

	if (hashcount(hash) != 1)
		return NULL;
	items = hash_to_list(hash);
	item = listgetdata(listhead(items));
	list_delete(&items);
	return item;
}

static bool run_port_case(const struct port_case *tc)
{
	static struct bgp bgp;
	struct bgp_path_info path[2] = {};
	struct bgp_pbr_entry_main api[2] = {};
	struct sent_entry expected[] = { tc->expected, { .dst_max = tc->sibling_max } };
	const enum rule rules[] = { tc->protocol, tc->sibling };
	size_t nrules = tc->sibling_max ? 2 : 1;
	unsigned int installed[RULE_COUNT] = {};
	size_t hashes = hash_allocs();
	bool ok;

	api[0].match_src_port_num = tc->nsrc;
	memcpy(api[0].src_port, tc->src, sizeof(tc->src));
	api[0].match_dst_port_num = tc->ndst;
	memcpy(api[0].dst_port, tc->dst, sizeof(tc->dst));
	api[1].match_dst_port_num = 1;
	api[1].dst_port[0] = (struct bgp_pbr_match_val)LE(expected[1].dst_max);
	for (size_t i = 0; i < nrules; i++) {
		installed[rules[i]]++;
		expected[i].protocol = rule2proto[rules[i]];
		api[i].match_protocol_num = expected[i].protocol != 0;
		api[i].protocol[0] = (struct bgp_pbr_match_val)EQ(expected[i].protocol);
		if (!prepare_drop_rule(&api[i])) {
			printf("    rule rejected\n");
			return false;
		}
	}

	nentries = 0;
	bgp_pbr_init(&bgp);
	for (size_t i = 0; i < nrules; i++)
		bgp_pbr_handle_entry(&bgp, &path[i], &api[i], true);
	ok = nentries == nrules;
	if (!ok)
		printf("    sent %zu entries, expected %zu\n", nentries, nrules);
	for (size_t i = 0; i < nrules && ok; i++)
		ok = check_ports(entries[i], expected[i]);

	if (!check_rules(&bgp, "after install", installed))
		ok = false;

	bgp_pbr_handle_entry(&bgp, &path[0], &api[0], false);
	if (nrules == 2) {
		struct bgp_pbr_match *match = only_item(bgp.pbr_match_hash);
		struct bgp_pbr_match_entry *entry = match ? only_item(match->entry_hash) : NULL;

		if (!entry || match->protocol != expected[1].protocol ||
		    !check_ports(entry_values(entry), expected[1])) {
			printf("    expected only the second range to remain\n");
			ok = false;
		}
		bgp_pbr_handle_entry(&bgp, &path[1], &api[1], false);
	}
	if (hashcount(bgp.pbr_match_hash)) {
		printf("    ipsets remaining after withdrawal\n");
		ok = false;
	}
	bgp_pbr_cleanup(&bgp);
	return check_hash_allocs(hashes) && ok;
}

static bool run_cleanup_case(bool bulk)
{
	static struct bgp bgp;
	struct bgp_pbr_entry_main api[2] = {};
	struct bgp_path_info path[2] = {};
	struct bgp_path_info_extra extra[2] = {};
	struct bgp_path_info_extra_fs fs[2] = {};
	struct bgp_pbr_match *match;
	struct bgp_pbr_match_entry *entry;
	struct list *items;
	struct listnode *node;
	size_t hashes = hash_allocs();
	bool ok = true;

	for (size_t i = 0; i < array_size(api); i++) {
		api[i].match_protocol_num = 1;
		api[i].protocol[0] = (struct bgp_pbr_match_val)EQ(IPPROTO_TCP);
		api[i].match_dst_port_num = 1;
		api[i].dst_port[0] = (struct bgp_pbr_match_val)EQ(80 + i);
		if (!prepare_drop_rule(&api[i]))
			return false;
		path[i].extra = &extra[i];
		extra[i].flowspec = &fs[i];
	}

	nentries = 0;
	removals[0] = '\0';
	bgp_pbr_init(&bgp);
	for (size_t i = 0; i < array_size(api); i++)
		bgp_pbr_handle_entry(&bgp, &path[i], &api[i], true);
	match = only_item(bgp.pbr_match_hash);
	if (!match || hashcount(match->entry_hash) != 2 || match->action->refcnt) {
		printf("    expected one ipset with two pending entries\n");
		bgp_pbr_cleanup(&bgp);
		return false;
	}

	/* Mirror Zebra acknowledgments for the set, its entries and one table rule. */
	match->installed = true;
	match->installed_in_iptable = true;
	match->action->refcnt++;
	items = hash_to_list(match->entry_hash);
	for (ALL_LIST_ELEMENTS_RO(items, node, entry)) {
		struct bgp_path_info *pi = entry->path;

		entry->installed = true;
		listnode_add_force(&pi->extra->flowspec->bgp_fs_pbr, entry);
	}
	list_delete(&items);

	if (!bulk) {
		bgp_pbr_handle_entry(&bgp, &path[0], &api[0], false);
		if (strcmp(removals, "entry(1) ") || only_item(bgp.pbr_match_hash) != match ||
		    hashcount(match->entry_hash) != 1 || match->action->refcnt != 1 ||
		    listcount(fs[0].bgp_fs_pbr) || listcount(fs[1].bgp_fs_pbr) != 1) {
			printf("    first withdrawal: %s\n", removals);
			ok = false;
		}
		bgp_pbr_handle_entry(&bgp, &path[1], &api[1], false);
		if (hashcount(bgp.pbr_match_hash) || listcount(fs[1].bgp_fs_pbr)) {
			printf("    last withdrawal left an ipset or a path link\n");
			ok = false;
		}
	}
	bgp_pbr_cleanup(&bgp);
	for (size_t i = 0; i < array_size(fs); i++)
		list_delete(&fs[i].bgp_fs_pbr);
	if (strcmp(removals, "entry(1) entry(1) table(1) set(0) ")) {
		printf("    unexpected removals: %s\n", removals);
		ok = false;
	}
	return check_hash_allocs(hashes) && ok;
}

#undef LE
#undef LT
#undef GE
#undef EQ

static bool run_icmp_case(const struct icmp_case *tc)
{
	static struct bgp bgp;
	struct bgp_path_info path = {};
	struct bgp_pbr_entry_main api = tc->rule;
	unsigned long leftover;
	size_t hashes = hash_allocs();

	if (prepare_drop_rule(&api) == tc->rejected) {
		printf("    rule %s\n", tc->rejected ? "accepted" : "rejected");
		return false;
	}
	if (tc->rejected)
		return true;

	nentries = 0;
	bgp_pbr_init(&bgp);
	bgp_pbr_handle_entry(&bgp, &path, &api, true);
	bgp_pbr_handle_entry(&bgp, &path, &api, false);
	leftover = hashcount(bgp.pbr_match_hash);
	bgp_pbr_cleanup(&bgp);

	if (leftover) {
		printf("    ipsets remaining after withdrawal: %lu\n", leftover);
		return false;
	}
	if (!check_hash_allocs(hashes))
		return false;
	if (nentries != tc->count) {
		printf("    got %zu entries, expected %zu\n", nentries, tc->count);
		return false;
	}
	/* Each expected entry must occur exactly once, in any order. */
	for (size_t i = 0; i < tc->count; i++) {
		const struct icmp_entry *want = &tc->expected[i];
		unsigned int matches = 0;

		for (size_t j = 0; j < nentries; j++) {
			const struct sent_entry *got = &entries[j];

			if (got->src_min == want->type && got->src_max == want->type_max &&
			    got->dst_min == want->code && got->dst_max == want->code_max &&
			    got->dscp == want->dscp)
				matches++;
		}
		if (matches != 1) {
			printf("    expected type %u:%u code %u:%u DSCP %u once, got %u\n",
			       want->type, want->type_max, want->code, want->code_max, want->dscp,
			       matches);
			for (size_t j = 0; j < nentries; j++) {
				const struct sent_entry *got = &entries[j];

				printf("    sent type %u:%u code %u:%u DSCP %u\n", got->src_min,
				       got->src_max, got->dst_min, got->dst_max, got->dscp);
			}
			return false;
		}
	}
	return true;
}

struct debug_case {
	const char *description;
	bool add, withdraw;
};

static const struct debug_case debug_cases[] = {
	{ "TCP flags with Zebra debugging off", false, false },
	{ "TCP flags with Zebra debugging on", true, true },
	{ "TCP flags with Zebra debugging enabled before withdrawal", false, true },
	{ "TCP flags with Zebra debugging disabled before withdrawal", true, false },
};

static bool run_debug_case(const struct debug_case *tc)
{
	static struct bgp bgp;
	static const unsigned int installed[RULE_COUNT] = { [RULE_ANY] = 1 };
	static const unsigned int empty[RULE_COUNT] = {};
	struct bgp_pbr_entry_main api = {
		.match_tcpflags_num = 1,
		.tcpflags = { { .value = 2, .compare_operator = OPERATOR_COMPARE_EXACT_MATCH } },
	};
	struct bgp_path_info path = {};
	unsigned long saved = term_bgp_debug_zebra;
	size_t hashes = hash_allocs();
	bool ok;

	if (!prepare_drop_rule(&api)) {
		printf("    TCP flags rule rejected\n");
		return false;
	}

	bgp_pbr_init(&bgp);
	term_bgp_debug_zebra = tc->add ? BGP_DEBUG_ZEBRA : 0;
	bgp_pbr_handle_entry(&bgp, &path, &api, true);
	ok = check_rules(&bgp, "after install", installed);
	term_bgp_debug_zebra = tc->withdraw ? BGP_DEBUG_ZEBRA : 0;
	bgp_pbr_handle_entry(&bgp, &path, &api, false);
	term_bgp_debug_zebra = saved;
	if (!check_rules(&bgp, "after withdrawal", empty))
		ok = false;
	bgp_pbr_cleanup(&bgp);
	return check_hash_allocs(hashes) && ok;
}

static bool test_protocol_withdrawal(void)
{
	static struct bgp bgp;
	struct bgp_path_info tcp_path = {}, udp_path = {};
	struct nexthop nh = { .type = NEXTHOP_TYPE_BLACKHOLE };
	struct prefix src;
	struct bgp_pbr_filter tcp = {
		.type = BGP_PBR_IPSET, .family = AF_INET, .src = &src, .protocol = IPPROTO_TCP
	};
	struct bgp_pbr_filter udp = tcp;
	struct list *matches;
	struct bgp_pbr_match *remaining;
	unsigned long installed, after_tcp, after_udp;
	bool udp_only;

	udp.protocol = IPPROTO_UDP;
	str2prefix("192.0.2.0/24", &src);
	bgp_pbr_init(&bgp);
	bgp_pbr_policyroute_add_to_zebra_unit(&bgp, &tcp_path, &tcp, &nh, NULL);
	bgp_pbr_policyroute_add_to_zebra_unit(&bgp, &udp_path, &udp, &nh, NULL);
	installed = hashcount(bgp.pbr_match_hash);

	bgp_pbr_policyroute_remove_from_zebra_unit(&bgp, &tcp_path, &tcp);
	matches = hash_to_list(bgp.pbr_match_hash);
	after_tcp = listcount(matches);
	remaining = listnode_head(matches);
	udp_only = after_tcp == 1 && remaining->protocol == IPPROTO_UDP;
	list_delete(&matches);

	bgp_pbr_policyroute_remove_from_zebra_unit(&bgp, &udp_path, &udp);
	after_udp = hashcount(bgp.pbr_match_hash);
	bgp_pbr_cleanup(&bgp);

	if (installed == 2 && udp_only && after_udp == 0)
		return true;

	printf("    ipsets after add, TCP and UDP withdrawal: %lu, %lu, %lu (expected 2, 1, 0)\n",
	       installed, after_tcp, after_udp);
	return false;
}

/* waitpid(), retried if a signal interrupts it */
static int wait_child(pid_t pid, int *status)
{
	int rc;

	do {
		rc = waitpid(pid, status, 0);
	} while (rc < 0 && errno == EINTR);
	return rc;
}

int main(int argc, char **argv)
{
	static const char *const cleanup_cases[] = {
		"withdraw installed entries individually",
		"clean up installed entries in bulk",
	};
	int failures = 0;
	bool ok;

	printf("BGP Flowspec PBR tests\n\n");

	for (size_t i = 0; i < array_size(tcases); i++) {
		const struct tcase *tc = &tcases[i];
		char expected[512], why[600] = "";
		int status;
		pid_t pid;

		/* the table states each match text length; check it is right */
		if (tc->match && strlen(tc->match) != tc->match_len) {
			printf("[%-8s] %s ... failed (table: match length %zu, not %zu)\n",
			       kind2str[tc->kind], tc->description, strlen(tc->match),
			       tc->match_len);
			failures++;
			continue;
		}

		fflush(stdout);
		pid = fork();
		if (pid == 0) {
			int rc = run_case(tc);

			fflush(stdout);
			_exit(rc);
		}

		if (pid < 0)
			snprintfrr(why, sizeof(why), " (fork failed: %m)");
		else if (wait_child(pid, &status) < 0)
			snprintfrr(why, sizeof(why), " (waitpid failed: %m)");
		else if (WIFSIGNALED(status))
			snprintfrr(why, sizeof(why), " (crashed: signal %d)", WTERMSIG(status));
		else if (WEXITSTATUS(status) == EXIT_MISMATCH) {
			expected_line(tc, expected, sizeof(expected));
			snprintfrr(why, sizeof(why), " (expected \"%s\")", expected);
		} else if (WEXITSTATUS(status) == EXIT_BAD_ROW)
			snprintfrr(why, sizeof(why), " (table: bad source prefix \"%s\")", tc->src);
		else if (WEXITSTATUS(status) != EXIT_MATCH)
			snprintfrr(why, sizeof(why), " (abnormal exit %d)", WEXITSTATUS(status));

		printf("[%-8s] %s ... %s%s\n", kind2str[tc->kind], tc->description,
		       why[0] ? "failed" : "OK", why);
		if (why[0])
			failures++;
	}

	for (size_t i = 0; i < array_size(icmp_cases); i++) {
		const struct icmp_case *tc = &icmp_cases[i];

		ok = run_icmp_case(tc);
		printf("[%-8s] %s ... %s\n", kind2str[tc->kind], tc->description,
		       ok ? "OK" : "failed");
		if (!ok)
			failures++;
	}

	for (size_t i = 0; i < array_size(protocol_cases); i++) {
		const struct protocol_case *tc = &protocol_cases[i];

		ok = run_protocol_case(tc);
		printf("[%-8s] %s ... %s\n", kind2str[tc->kind], tc->description,
		       ok ? "OK" : "failed");
		if (!ok)
			failures++;
	}

	for (size_t i = 0; i < array_size(port_cases); i++) {
		const struct port_case *tc = &port_cases[i];

		ok = run_port_case(tc);
		printf("[%-8s] %s ... %s\n", kind2str[tc->kind], tc->description,
		       ok ? "OK" : "failed");
		if (!ok)
			failures++;
	}

	for (size_t i = 0; i < array_size(debug_cases); i++) {
		const struct debug_case *tc = &debug_cases[i];

		ok = run_debug_case(tc);
		printf("[%-8s] %s ... %s\n", kind2str[CORNER], tc->description,
		       ok ? "OK" : "failed");
		if (!ok)
			failures++;
	}

	for (size_t i = 0; i < array_size(cleanup_cases); i++) {
		ok = run_cleanup_case(i == 1);
		printf("[%-8s] %s ... %s\n", kind2str[POSITIVE], cleanup_cases[i],
		       ok ? "OK" : "failed");
		if (!ok)
			failures++;
	}

	ok = test_protocol_withdrawal();
	printf("[positive] TCP withdrawal leaves UDP ... %s\n", ok ? "OK" : "failed");
	if (!ok)
		failures++;

	printf("\n%d of %zu cases failed\n", failures,
	       array_size(tcases) + array_size(icmp_cases) + array_size(protocol_cases) +
		       array_size(port_cases) + array_size(debug_cases) +
		       array_size(cleanup_cases) + 1);
	return failures ? 1 : 0;
}
