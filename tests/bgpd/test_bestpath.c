// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * bgp_best_selection() against a brute-force reference.
 *
 * Copyright (C) 2026 Dave Seddon
 *
 * Check incremental selection against pairwise comparisons after each
 * update. Compare router IDs to bypass the oldest-path rule.
 */

#include <zebra.h>

#include "frr_pthread.h"
#include "privs.h"
#include "prng.h"
#include "sockunion.h"
#include "vrf.h"

#include "bgpd/bgpd.h"
#include "bgpd/bgp_attr.h"
#include "bgpd/bgp_aspath.h"
#include "bgpd/bgp_network.h"
#include "bgpd/bgp_route.h"
#include "bgpd/bgp_table.h"

struct zebra_privs_t bgpd_privs = {};
struct event_loop *master;

#define MAX_PATHS 255
#define MED_NONE  -1

#define BEST_CYCLE     -1 /* no path beats both others */
#define BEST_REFERENCE -2 /* winner checked against the reference only */

enum peer_state {
	UP,
	DOWN,
	NSF, /* down, PEER_STATUS_NSF_WAIT, path BGP_PATH_STALE */
};

struct path_spec {
	as_t as; /* neighbour AS; the AS path when aspath is NULL */
	const char *aspath;
	uint32_t lpref; /* 0: not sent */
	int64_t med;	/* MED_NONE: not sent */
	uint8_t origin;
	const char *rid; /* NULL: 1.0.0.<index + 1> */
	enum peer_state state;
	bool local; /* bgp->peer_self, BGP_ROUTE_STATIC */
};

struct bestpath_case {
	const char *description;
	struct path_spec paths[MAX_PATHS];
	unsigned int npaths;
	uint64_t flags;	   /* BGP_FLAG_* */
	uint16_t maxpaths; /* 0: no multipath */
	int remove;	   /* path withdrawn after all inserts, -1: none */
	bool check_comparisons;
	unsigned int orders; /* shuffles when npaths > 6 */
	void (*generate)(struct bestpath_case *c);
	int expected_best;
	enum bgp_path_selection_reason expected_reason; /* after all inserts */
	enum bgp_path_selection_reason withdraw_reason; /* after withdrawal */
	uint32_t expected_mpath_mask;			/* 0: not checked */
};

static void generate_local_pref(struct bestpath_case *c)
{
	for (unsigned int i = 0; i < c->npaths; i++) {
		c->paths[i].as = 65001 + i;
		c->paths[i].lpref = 100 * (c->npaths - i);
		c->paths[i].med = MED_NONE;
	}
}

static void generate_255(struct bestpath_case *c);
static void generate_dmed(struct bestpath_case *c);

/* clang-format off */
static struct bestpath_case cases[] = {
	/*
	 * deterministic-med: C beats A in AS 65001 on MED, then B beats C
	 * on router-id (no MED across neighbour ASes), in every order.
	 */
	{
		.description = "deterministic-med, MED cycle",
		.paths = { { .as = 65001, .med = 10, .rid = "1.1.1.1" },
			   { .as = 65002, .med = MED_NONE, .rid = "2.2.2.2" },
			   { .as = 65001, .med = 5, .rid = "3.3.3.3" } },
		.npaths = 3, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_reason = bgp_path_selection_router_id,
		.expected_best = 1,
	},
	{
		.description = "deterministic-med, two of three ASes tie on local-pref",
		.paths = { { .as = 65001, .lpref = 200, .med = MED_NONE },
			   { .as = 65002, .lpref = 200, .med = MED_NONE },
			   { .as = 65003, .lpref = 100, .med = MED_NONE } },
		.npaths = 3, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 0,
	},
	{
		.description = "deterministic-med, only one AS left after withdrawal",
		.paths = { { .as = 65001, .med = 10, .rid = "2.2.2.2" },
			   { .as = 65002, .med = 30, .rid = "3.3.3.3" },
			   { .as = 65001, .med = 20, .rid = "1.1.1.1" } },
		.npaths = 3, .remove = 1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_reason = bgp_path_selection_router_id,
		.withdraw_reason = bgp_path_selection_med,
		.expected_best = 0,
	},
	{
		.description = "higher local-pref wins",
		.paths = { { .as = 65001, .lpref = 100, .med = MED_NONE },
			   { .as = 65002, .lpref = 200, .med = MED_NONE } },
		.npaths = 2, .remove = -1,
		.expected_best = 1,
	},
	{
		.description = "shorter AS path wins",
		.paths = { { .as = 65001, .aspath = "65001 65010 65020", .med = MED_NONE },
			   { .as = 65002, .aspath = "65002 65020", .med = MED_NONE } },
		.npaths = 2, .remove = -1,
		.expected_best = 1,
	},
	{
		.description = "origin IGP beats incomplete",
		.paths = { { .as = 65001, .origin = BGP_ORIGIN_INCOMPLETE, .med = MED_NONE },
			   { .as = 65002, .origin = BGP_ORIGIN_IGP, .med = MED_NONE } },
		.npaths = 2, .remove = -1,
		.expected_best = 1,
	},
	{
		.description = "non-best path removed",
		.generate = generate_local_pref, .npaths = 4, .remove = 3,
		.expected_best = 0,
	},
	{
		.description = "best removed, 3 paths left",
		.generate = generate_local_pref, .npaths = 4, .remove = 0,
		.expected_best = 1,
	},
	/* A beats B and B beats C on router ID, but C beats A on MED. */
	{
		.description = "MED cycle, no deterministic-med",
		.paths = { { .as = 65001, .med = 10, .rid = "1.1.1.1" },
			   { .as = 65002, .med = MED_NONE, .rid = "2.2.2.2" },
			   { .as = 65001, .med = 5, .rid = "3.3.3.3" } },
		.npaths = 3, .remove = -1,
		.expected_best = BEST_CYCLE,
	},
	/* AS 65001 -> 1 (MED 10), AS 65002 -> 2 (MED 0); 2 wins on router-id. */
	{
		.description = "deterministic-med, two paths in each of two ASes",
		.paths = { { .as = 65001, .med = 50, .rid = "1.1.1.1" },
			   { .as = 65001, .med = 10, .rid = "4.4.4.4" },
			   { .as = 65002, .med = 0, .rid = "3.3.3.3" },
			   { .as = 65002, .med = 20, .rid = "2.2.2.2" } },
		.npaths = 4, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 2,
	},
	{
		.description = "deterministic-med, MED not compared across neighbour ASes",
		.paths = { { .as = 65001, .med = 100, .rid = "1.1.1.1" },
			   { .as = 65002, .med = 0, .rid = "2.2.2.2" } },
		.npaths = 2, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 0,
	},
	{
		.description = "deterministic-med, lowest MED from a non-established peer",
		.paths = { { .as = 65001, .med = 0, .state = DOWN },
			   { .as = 65001, .med = 50, .rid = "1.1.1.1" },
			   { .as = 65002, .med = MED_NONE, .rid = "2.2.2.2" } },
		.npaths = 3, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 1,
	},
	{
		.description = "MED cycle, always-compare-med",
		.paths = { { .as = 65001, .med = 10, .rid = "1.1.1.1" },
			   { .as = 65002, .med = MED_NONE, .rid = "2.2.2.2" },
			   { .as = 65001, .med = 5, .rid = "3.3.3.3" } },
		.npaths = 3, .remove = -1,
		.flags = BGP_FLAG_ALWAYS_COMPARE_MED,
		.expected_best = 1,
	},
	{
		.description = "path from a non-established peer",
		.paths = { { .as = 65001, .lpref = 200, .med = MED_NONE, .state = DOWN },
			   { .as = 65002, .lpref = 100, .med = MED_NONE } },
		.npaths = 2, .remove = -1,
		.expected_best = 1,
	},
	{
		.description = "single path",
		.paths = { { .as = 65001, .med = MED_NONE } },
		.npaths = 1, .remove = -1,
		.expected_best = 0,
	},
	{
		.description = "two equal paths",
		.paths = { { .as = 65001, .med = MED_NONE, .rid = "2.2.2.2" },
			   { .as = 65002, .med = MED_NONE, .rid = "1.1.1.1" } },
		.npaths = 2, .remove = -1,
		.expected_best = 1,
	},
	{
		.description = "255 paths and insertion comparison bound",
		.npaths = MAX_PATHS, .remove = -1, .orders = 20,
		.flags = BGP_FLAG_ALWAYS_COMPARE_MED,
		.generate = generate_255, .check_comparisons = true,
		.expected_best = BEST_REFERENCE,
	},
	{
		.description = "deterministic-med, single path",
		.paths = { { .as = 65001, .med = 10 } },
		.npaths = 1, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 0,
	},
	{
		.description = "deterministic-med, one neighbour AS",
		.paths = { { .as = 65001, .med = 30 },
			   { .as = 65001, .med = 10 },
			   { .as = 65001, .med = 20 },
			   { .as = 65001, .med = 40 } },
		.npaths = 4, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 1,
	},
	{
		.description = "deterministic-med, 64 paths in 8 ASes",
		.npaths = 64, .remove = -1, .orders = 200,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.generate = generate_dmed,
		.expected_best = BEST_REFERENCE,
	},
	{
		.description = "MED extremes, same neighbour AS",
		.paths = { { .as = 65001, .med = 4294967295 },
			   { .as = 65001, .med = 0 } },
		.npaths = 2, .remove = -1,
		.expected_best = 1,
	},
	{
		.description = "missing MED, med missing-as-worst",
		.paths = { { .as = 65001, .med = MED_NONE, .rid = "1.1.1.1" },
			   { .as = 65001, .med = 100, .rid = "2.2.2.2" } },
		.npaths = 2, .remove = -1,
		.flags = BGP_FLAG_MED_MISSING_AS_WORST,
		.expected_best = 1,
	},
	{
		.description = "maximum-paths 4, 4 equal paths",
		.paths = { { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE } },
		.npaths = 4, .remove = -1, .maxpaths = 4,
		.expected_best = 0, .expected_mpath_mask = 0xf,
	},
	{
		.description = "best removed, only GR-stale paths left",
		.paths = { { .as = 65001, .lpref = 200, .med = MED_NONE },
			   { .as = 65002, .lpref = 100, .med = MED_NONE, .rid = "2.2.2.2",
			     .state = NSF },
			   { .as = 65003, .lpref = 100, .med = MED_NONE, .rid = "1.1.1.1",
			     .state = NSF } },
		.npaths = 3, .remove = 0,
		.expected_best = 2,
	},
	{
		.description = "same interned attr from two peers",
		.paths = { { .as = 65001, .med = MED_NONE, .rid = "9.9.9.9" },
			   { .as = 65001, .med = MED_NONE, .rid = "9.9.9.9" } },
		.npaths = 2, .remove = -1,
		.expected_best = 0,
	},
	{
		.description = "maximum-paths 4, 5 equal paths",
		.paths = { { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE },
			   { .as = 65001, .med = MED_NONE } },
		.npaths = 5, .remove = -1, .maxpaths = 4,
		.expected_best = 0, .expected_mpath_mask = 0xf,
	},
	/* After withdrawal, path 2 beats path 1 on router ID. */
	{
		.description = "deterministic-med, AS winner removed",
		.paths = { { .as = 65001, .med = 0, .rid = "1.1.1.1" },
			   { .as = 65001, .med = 10, .rid = "3.3.3.3" },
			   { .as = 65002, .med = MED_NONE, .rid = "2.2.2.2" } },
		.npaths = 3, .remove = 0,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 2,
	},
	{
		.description = "deterministic-med, maximum-paths 4, multipath-relax",
		.paths = { { .as = 65001, .med = 10 },
			   { .as = 65001, .med = 20 },
			   { .as = 65002, .med = 10 } },
		.npaths = 3, .remove = -1, .maxpaths = 4,
		.flags = BGP_FLAG_DETERMINISTIC_MED | BGP_FLAG_ASPATH_MULTIPATH_RELAX,
		.expected_best = 0, .expected_mpath_mask = 0x5,
	},
	{
		.description = "deterministic-med, local path and iBGP paths",
		.paths = { { .aspath = "", .med = MED_NONE, .local = true },
			   { .as = 100, .aspath = "", .med = 0, .rid = "1.1.1.1" },
			   { .as = 100, .aspath = "", .med = 10, .rid = "2.2.2.2" } },
		.npaths = 3, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 0,
	},
	{
		.description = "deterministic-med, local path and eBGP paths",
		.paths = { { .aspath = "", .med = MED_NONE, .local = true },
			   { .as = 65001, .med = 0 },
			   { .as = 65001, .med = 10 },
			   { .as = 65002, .med = 5 } },
		.npaths = 4, .remove = -1,
		.flags = BGP_FLAG_DETERMINISTIC_MED,
		.expected_best = 0,
	},
};
/* clang-format on */

static struct bgp *bgp;
static as_t asn = 100;
static uint32_t peer_count;
static uint32_t prefix_count;

/* Seeded attrs; always-compare-med keeps the order total. */
static void generate_255(struct bestpath_case *c)
{
	static char aspaths[MAX_PATHS][32];
	struct prng *rng = prng_new(255);

	for (unsigned int i = 0; i < c->npaths; i++) {
		struct path_spec *s = &c->paths[i];

		s->as = 65001 + prng_rand(rng) % 5;
		switch (prng_rand(rng) % 3) {
		case 0:
			snprintfrr(aspaths[i], sizeof(aspaths[i]), "%u", s->as);
			break;
		case 1:
			snprintfrr(aspaths[i], sizeof(aspaths[i]), "%u 65100", s->as);
			break;
		default:
			snprintfrr(aspaths[i], sizeof(aspaths[i]), "%u 65100 65200", s->as);
		}
		s->aspath = aspaths[i];
		s->lpref = prng_rand(rng) % 2 ? 200 : 100;
		s->med = prng_rand(rng) % 1000;
		s->origin = prng_rand(rng) % 3;
	}
	prng_free(rng);
}

/* Seeded MEDs in 8 neighbour ASes: MED cycles across ASes are likely. */
static void generate_dmed(struct bestpath_case *c)
{
	struct prng *rng = prng_new(64);

	for (unsigned int i = 0; i < c->npaths; i++) {
		c->paths[i].as = 65001 + prng_rand(rng) % 8;
		c->paths[i].med = prng_rand(rng) % 100;
	}
	prng_free(rng);
}

static struct peer *peer_setup(const struct path_spec *s, unsigned int index)
{
	union sockunion su = {};
	struct peer *peer;

	if (s->local)
		return bgp->peer_self;
	peer_count++;
	su.sin.sin_family = AF_INET;
	su.sin.sin_addr.s_addr = htonl(0x0a000000 | peer_count);
	peer = peer_create(&su, NULL, bgp, asn, s->as, AS_SPECIFIED, NULL, true, NULL,
			   CONNECTION_OUTGOING);
	assert(peer);
	peer->connection->su_remote = sockunion_dup(&su);
	if (s->rid)
		assert(inet_pton(AF_INET, s->rid, &peer->remote_id) == 1);
	else
		peer->remote_id.s_addr = htonl(0x01000000 | (index + 1));
	if (s->state == UP)
		peer->connection->status = Established;
	else if (s->state == NSF)
		SET_FLAG(peer->sflags, PEER_STATUS_NSF_WAIT);
	return peer;
}

static struct attr *attr_setup(const struct path_spec *s)
{
	struct attr attr = {};
	char as[16];

	snprintfrr(as, sizeof(as), "%u", s->as);
	attr.origin = s->origin;
	attr.aspath = aspath_str2aspath(s->aspath ? s->aspath : as, ASNOTATION_PLAIN);
	assert(attr.aspath);
	assert(inet_pton(AF_INET, "192.0.2.1", &attr.nexthop) == 1);
	bgp_attr_set(&attr, BGP_ATTR_ORIGIN);
	bgp_attr_set(&attr, BGP_ATTR_AS_PATH);
	bgp_attr_set(&attr, BGP_ATTR_NEXT_HOP);
	if (s->lpref) {
		attr.local_pref = s->lpref;
		bgp_attr_set(&attr, BGP_ATTR_LOCAL_PREF);
	}
	if (s->med != MED_NONE) {
		attr.med = s->med;
		bgp_attr_set(&attr, BGP_ATTR_MULTI_EXIT_DISC);
	}
	return bgp_attr_intern(&attr);
}

static bool eligible(struct bgp_path_info *pi)
{
	if (BGP_PATH_HOLDDOWN(pi))
		return false;
	return pi->peer == bgp->peer_self || CHECK_FLAG(pi->peer->sflags, PEER_STATUS_NSF_WAIT) ||
	       peer_established(pi->peer->connection);
}

static bool prefers(struct bgp_path_info *a, struct bgp_path_info *b)
{
	enum bgp_path_selection_reason reason = bgp_path_selection_none;
	char pfx[PREFIX2STR_BUFFER] = {};
	int paths_eq;

	return bgp_path_info_cmp(bgp, a, b, &paths_eq, &bgp->maxpaths[AFI_IP][SAFI_UNICAST], false,
				 pfx, AFI_IP, SAFI_UNICAST, &reason);
}

/* The eligible path preferred over every other eligible path, if any. */
static struct bgp_path_info *reference_best(struct bgp_dest *dest)
{
	struct bgp_path_info *a, *b;

	for (a = bgp_dest_get_bgp_path_info(dest); a; a = a->next) {
		if (!eligible(a))
			continue;
		for (b = bgp_dest_get_bgp_path_info(dest); b; b = b->next)
			if (b != a && eligible(b) && !prefers(a, b))
				break;
		if (!b)
			return a;
	}
	return NULL;
}

static bool same_neighbour_as(struct bgp_path_info *a, struct bgp_path_info *b)
{
	return aspath_cmp_left(a->attr->aspath, b->attr->aspath) ||
	       aspath_cmp_left_confed(a->attr->aspath, b->attr->aspath);
}

/* Pick each AS winner, then compare those winners. */
static struct bgp_path_info *reference_best_dmed(struct bgp_dest *dest,
						 struct bgp_path_info **mismatch)
{
	struct bgp_path_info *winners[MAX_PATHS], *a, *b;
	unsigned int n = 0, i, j;

	for (a = bgp_dest_get_bgp_path_info(dest); a; a = a->next) {
		bool winner = eligible(a);

		if (winner) {
			for (b = bgp_dest_get_bgp_path_info(dest); b; b = b->next)
				if (b != a && eligible(b) && same_neighbour_as(a, b) &&
				    !prefers(a, b))
					break;
			winner = !b;
		}
		if (winner != !!CHECK_FLAG(a->flags, BGP_PATH_DMED_SELECTED)) {
			*mismatch = a;
			return NULL;
		}
		if (winner)
			winners[n++] = a;
	}
	for (i = 0; i < n; i++) {
		for (j = 0; j < n; j++)
			if (j != i && !prefers(winners[i], winners[j]))
				break;
		if (j == n)
			return winners[i];
	}
	return NULL;
}

static bool sorted(struct bgp_dest *dest)
{
	struct bgp_path_info *pi, *prev = NULL;

	for (pi = bgp_dest_get_bgp_path_info(dest); pi; pi = pi->next) {
		if (!eligible(pi))
			continue;
		if (prev && prefers(pi, prev))
			return false;
		prev = pi;
	}
	return true;
}

/* Mirror how bgp_process schedules a change and applies the result. */
static const char *process(struct bgp_dest *dest, struct bgp_path_info *pi,
			   struct bgp_path_info **best, uint64_t *comparisons)
{
	struct bgp_path_info_pair result = {};
	const char *broken = NULL;
	uint64_t runs;

	SET_FLAG(pi->flags, BGP_PATH_UNSORTED);
	bgp_path_info_move_to_head(dest, pi);

	runs = bgp->bestpath_runs;
	bgp_best_selection(bgp, dest, &bgp->maxpaths[AFI_IP][SAFI_UNICAST], &result, AFI_IP,
			   SAFI_UNICAST);
	*comparisons = bgp->bestpath_runs - runs;

	if (result.old != *best)
		broken = "old best is not the previous winner";
	else if (result.new && result.new != bgp_dest_get_bgp_path_info(dest))
		broken = "new best is not at the head of the list";

	if (result.old)
		bgp_path_info_unset_flag(dest, result.old, BGP_PATH_SELECTED);
	if (result.new)
		bgp_path_info_set_flag(dest, result.new, BGP_PATH_SELECTED);
	if (result.old && CHECK_FLAG(result.old->flags, BGP_PATH_REMOVED))
		bgp_path_info_reap(dest, result.old);
	*best = result.new;
	return broken;
}

static int index_of(struct bgp_path_info **pis, unsigned int n, struct bgp_path_info *pi)
{
	for (unsigned int i = 0; pi && i < n; i++)
		if (pis[i] == pi)
			return i;
	return -1;
}

/* Validate membership before using the list as the reference. */
static const char *check_paths(struct bgp_dest *dest, struct bgp_path_info **pis, unsigned int n,
			       bool *corrupt)
{
	struct bgp_path_info *pi, *prev = NULL;
	const char *error = NULL;
	bool seen[MAX_PATHS] = {};
	unsigned int walked = 0;

	*corrupt = true;
	for (pi = bgp_dest_get_bgp_path_info(dest); pi; pi = pi->next) {
		int i = index_of(pis, n, pi);

		if (pi->prev != prev)
			return "inconsistent previous link";
		if (++walked > n + 1 || (i >= 0 && seen[i]))
			return "cycle in path list";
		if (i < 0)
			error = "unexpected path";
		else
			seen[i] = true;
		prev = pi;
	}
	*corrupt = false;
	for (unsigned int i = 0; i < n && !error; i++)
		if (pis[i] && !seen[i])
			error = "missing path";
	return error;
}

struct outcome {
	int best;
	uint32_t mpath_mask;
	bool corrupt;
};

static bool run_order(const struct bestpath_case *c, struct peer **peers, struct attr **attrs,
		      const unsigned int *order, struct outcome *out, char *why, size_t whylen)
{
	struct bgp_path_info *pis[MAX_PATHS] = {};
	struct bgp_path_info *best = NULL, *ref, *pi;
	const char *broken, *error;
	char op[24];
	struct bgp_dest *dest;
	struct prefix p = { .family = AF_INET, .prefixlen = 32 };
	uint64_t comparisons;
	bool ok = true;
	bool dmed = CHECK_FLAG(c->flags, BGP_FLAG_DETERMINISTIC_MED);

	p.u.prefix4.s_addr = htonl(0x64400000 | ++prefix_count);
	dest = bgp_node_get(bgp->rib[AFI_IP][SAFI_UNICAST], &p);

	for (unsigned int step = 0; step <= c->npaths && ok; step++) {
		enum bgp_path_selection_reason expected = bgp_path_selection_none;

		if (step < c->npaths) {
			unsigned int k = order[step];

			snprintfrr(op, sizeof(op), "insert %u", k);

			pis[k] = info_make(ZEBRA_ROUTE_BGP,
					   c->paths[k].local ? BGP_ROUTE_STATIC : BGP_ROUTE_NORMAL,
					   0, peers[k], bgp_attr_intern(attrs[k]), dest);
			SET_FLAG(pis[k]->flags, BGP_PATH_VALID);
			if (c->paths[k].state == NSF)
				SET_FLAG(pis[k]->flags, BGP_PATH_STALE);
			bgp_path_info_add(dest, pis[k]);
			broken = process(dest, pis[k], &best, &comparisons);
			if (step + 1 == c->npaths)
				expected = c->expected_reason;
		} else if (c->remove >= 0) {
			pi = pis[c->remove];
			snprintfrr(op, sizeof(op), "withdraw %d", c->remove);
			bgp_path_info_mark_for_delete(dest, pi);
			broken = process(dest, pi, &best, &comparisons);
			pis[c->remove] = NULL;
			expected = c->withdraw_reason;
		} else
			break;

		error = check_paths(dest, pis, c->npaths, &out->corrupt);
		if (error)
			broken = error;
		if (broken) {
			snprintfrr(why, whylen, "%s: %s", op, broken);
			/* A corrupt list cannot safely be walked during cleanup. */
			if (out->corrupt)
				return false;
			ok = false;
			break;
		}
		if (c->check_comparisons && comparisons > step) {
			snprintfrr(why, whylen, "%s: %" PRIu64 " comparisons, expected at most %u",
				   op, comparisons, step);
			ok = false;
			break;
		}

		if (dmed) {
			struct bgp_path_info *mismatch = NULL;

			ref = reference_best_dmed(dest, &mismatch);
			if (mismatch) {
				snprintfrr(why, whylen, "%s: wrong per-AS winner flag on path %d",
					   op, index_of(pis, c->npaths, mismatch));
				ok = false;
				break;
			}
		} else
			ref = reference_best(dest);
		if (c->expected_best == BEST_CYCLE && step + 1 == c->npaths) {
			if (ref || !best || !eligible(best)) {
				snprintfrr(why, whylen,
					   "%s: expected a cycle and an eligible winner", op);
				ok = false;
			}
			continue;
		}
		if (best != ref) {
			snprintfrr(why, whylen, "%s: best %d, reference %d", op,
				   index_of(pis, c->npaths, best), index_of(pis, c->npaths, ref));
			ok = false;
		} else if (expected && dest->reason != expected) {
			snprintfrr(why, whylen, "%s: selection reason %s, expected %s", op,
				   bgp_path_selection_reason2str(dest->reason),
				   bgp_path_selection_reason2str(expected));
			ok = false;
		} else if (!dmed && !sorted(dest)) {
			snprintfrr(why, whylen, "%s: list not sorted", op);
			ok = false;
		}
	}

	out->best = index_of(pis, c->npaths, best);
	out->mpath_mask = 0;
	for (unsigned int i = 0; i < c->npaths && i < 32; i++)
		if (pis[i] && (pis[i] == best || CHECK_FLAG(pis[i]->flags, BGP_PATH_MULTIPATH)))
			out->mpath_mask |= 1U << i;

	while ((pi = bgp_dest_get_bgp_path_info(dest)))
		bgp_path_info_reap(dest, pi);
	bgp_dest_unlock_node(dest);
	return ok;
}

static bool next_permutation(unsigned int *a, unsigned int n)
{
	unsigned int i, j, t;

	if (n < 2)
		return false;
	for (i = n - 1; i > 0 && a[i - 1] >= a[i]; i--)
		;
	if (i == 0)
		return false;
	for (j = n - 1; a[j] <= a[i - 1]; j--)
		;
	t = a[i - 1], a[i - 1] = a[j], a[j] = t;
	for (j = n - 1; i < j; i++, j--)
		t = a[i], a[i] = a[j], a[j] = t;
	return true;
}

static void shuffle(struct prng *rng, unsigned int *a, unsigned int n)
{
	for (unsigned int i = n - 1; i > 0; i--) {
		unsigned int j = prng_rand(rng) % (i + 1), t = a[i];

		a[i] = a[j];
		a[j] = t;
	}
}

static void add_order(const struct bestpath_case *c, const unsigned int *order, unsigned int k,
		      char *why, size_t whylen)
{
	char reason[160];

	strlcpy(reason, why, sizeof(reason));
	if (c->npaths <= 6) {
		snprintfrr(why, whylen, "order");
		for (unsigned int i = 0; i < c->npaths; i++)
			csnprintfrr(why, whylen, " %u", order[i]);
	} else
		snprintfrr(why, whylen, "shuffle %u", k);
	csnprintfrr(why, whylen, ", %s", reason);
}

static bool run_case(struct bestpath_case *c, char *why, size_t whylen)
{
	struct peer *peers[MAX_PATHS];
	struct attr *attrs[MAX_PATHS];
	unsigned int order[MAX_PATHS];
	unsigned int orders = 0;
	bool ok = true, exhaustive = c->npaths <= 6;
	struct prng *rng = exhaustive ? NULL : prng_new(0x9e3779b97f4a7c15ULL);
	int expected = c->expected_best;
	struct outcome out = {};

	if (c->generate)
		c->generate(c);

	UNSET_FLAG(bgp->flags, BGP_FLAG_DETERMINISTIC_MED | BGP_FLAG_ALWAYS_COMPARE_MED |
				       BGP_FLAG_MED_MISSING_AS_WORST);
	SET_FLAG(bgp->flags, BGP_FLAG_COMPARE_ROUTER_ID | c->flags);
	bgp->maxpaths[AFI_IP][SAFI_UNICAST].maxpaths_ebgp = c->maxpaths ? c->maxpaths : 1;
	bgp->maxpaths[AFI_IP][SAFI_UNICAST].maxpaths_ibgp = c->maxpaths ? c->maxpaths : 1;

	for (unsigned int i = 0; i < c->npaths; i++) {
		peers[i] = peer_setup(&c->paths[i], i);
		attrs[i] = attr_setup(&c->paths[i]);
		order[i] = i;
	}

	do {
		if (!exhaustive)
			shuffle(rng, order, c->npaths);
		if (!run_order(c, peers, attrs, order, &out, why, whylen)) {
			ok = false;
			break;
		}
		if (out.best < 0) {
			snprintfrr(why, whylen, "no winner");
			ok = false;
			break;
		}
		if (expected == BEST_REFERENCE)
			expected = out.best;

		if (expected >= 0 && out.best != expected) {
			snprintfrr(why, whylen, "best %d, expected %d", out.best, expected);
			ok = false;
			break;
		}
		if (c->expected_mpath_mask && out.mpath_mask != c->expected_mpath_mask) {
			snprintfrr(why, whylen, "multipath set 0x%x, expected 0x%x",
				   out.mpath_mask, c->expected_mpath_mask);
			ok = false;
			break;
		}
		orders++;
	} while (exhaustive ? next_permutation(order, c->npaths) : orders < c->orders);

	prng_free(rng);
	if (!ok) {
		add_order(c, order, orders, why, whylen);
		if (out.corrupt) {
			printf("%s: failed (%s)\n", c->description, why);
			exit(EXIT_FAILURE);
		}
	}

	for (unsigned int i = 0; i < c->npaths; i++)
		bgp_attr_unintern(&attrs[i]);
	UNSET_FLAG(bgp->flags, c->flags);
	return ok;
}

int main(int argc, char **argv)
{
	int failed = 0;
	char why[160];

	setvbuf(stdout, NULL, _IONBF, 0);
	qobj_init();
	cmd_init(1);
	zlog_aux_init("NONE: ", LOG_ERR);
	master = event_master_create(NULL);
	bgp_master_init(master, BGP_SOCKET_SNDBUF_SIZE, list_new());
	bgp_option_set(BGP_OPT_NO_LISTEN);
	vrf_init(NULL, NULL, NULL, NULL);
	frr_pthread_init();
	bgp_init(0);
	bgp_pthreads_run();

	if (bgp_get(&bgp, &asn, NULL, BGP_INSTANCE_TYPE_DEFAULT, NULL, ASNOTATION_PLAIN) < 0)
		return 1;

	for (size_t i = 0; i < array_size(cases); i++) {
		why[0] = '\0';
		if (run_case(&cases[i], why, sizeof(why)))
			printf("%s: OK\n", cases[i].description);
		else {
			printf("%s: failed (%s)\n", cases[i].description, why);
			failed = 1;
		}
	}

	bgp_delete(bgp);
	bgp_pthreads_finish();
	return failed;
}
