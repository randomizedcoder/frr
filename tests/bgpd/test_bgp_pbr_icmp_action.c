// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * BGP Flowspec PBR: enumeration of ICMP type and code components.
 *
 * bgp_pbr_icmp_action() temporarily points bpf->src_port and
 * bpf->dst_port at two of its own stack locals, so that the zebra update
 * sent for each ICMP entry reads the type (as a source port) and the code
 * (as a destination port). Those pointers must not outlive the call:
 * the filter is kept and read again by later updates, and a stale
 * pointer dereferences a dead stack frame. A Flowspec filter that lists
 * ICMP codes without an ICMP type returns from the middle of the
 * function.
 *
 * bgp_pbr.c is included so the static function can be called directly.
 * The removal path only walks the (empty) pbr hashes, so no zebra
 * connection is needed. Each case runs in a child process so that a
 * crash fails only that case.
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

#include "bgpd/bgp_pbr.c"

/* need these to link in libbgp */
struct zebra_privs_t bgpd_privs = {};
struct event_loop *master;

enum kind { POSITIVE, NEGATIVE, BOUNDARY, CORNER };
static const char *const kind2str[] = { "positive", "negative", "boundary", "corner" };

/* Child exit codes, distinct from the sanitizers' error exit code (1). */
#define EXIT_MATCH    10
#define EXIT_MISMATCH 11

struct tcase {
	const char *description;
	enum kind kind;
	bool add;
	uint8_t protocol;
	/* the ICMP type values of the filter, NULL for no list at all */
	const uint16_t *types;
	size_t n_types;
	/* the ICMP code values of the filter, NULL for no list at all */
	const uint16_t *codes;
	size_t n_codes;
	/* give icmp_type a list with no entries */
	bool empty_types;
	/* a non-ICMP protocol returns early: pre-set pointers stay as set */
	bool keep_ports;
};

static const uint16_t types_echo[] = { 8 };
static const uint16_t types_two[] = { 8, 0 };
static const uint16_t codes_one[] = { 0 };
static const uint16_t codes_two[] = { 0, 5 };

static const struct tcase tcases[] = {
	{ .description = "ICMP type without code clears the port pointers",
	  .kind = POSITIVE,
	  .types = types_echo, .n_types = 1 },
	{ .description = "ICMP type and code both clear the port pointers",
	  .kind = POSITIVE,
	  .types = types_echo, .n_types = 1,
	  .codes = codes_one, .n_codes = 1 },
	{ .description = "ICMP code without type clears the port pointers",
	  .kind = NEGATIVE,
	  .codes = codes_one, .n_codes = 1 },
	{ .description = "no ICMP type and no code clears the port pointers",
	  .kind = NEGATIVE },
	{ .description = "two ICMP types without code clear the port pointers",
	  .kind = BOUNDARY,
	  .types = types_two, .n_types = 2 },
	{ .description = "two ICMP codes without type clear the port pointers",
	  .kind = BOUNDARY,
	  .codes = codes_two, .n_codes = 2 },
	{ .description = "empty ICMP type list clears the port pointers",
	  .kind = CORNER,
	  .empty_types = true },
	{ .description = "adding without any ICMP component clears the port pointers",
	  .kind = CORNER,
	  .add = true },
	{ .description = "a non-ICMP protocol leaves the port pointers set",
	  .kind = BOUNDARY,
	  .protocol = IPPROTO_UDP,
	  .keep_ports = true },
};

/* a list of ICMP values, as bgp_pbr_extract_enumerate_unary() builds them */
static struct list *make_list(const uint16_t *vals, size_t n)
{
	struct list *l = list_new();

	for (size_t i = 0; i < n; i++) {
		struct bgp_pbr_val_mask *vm;

		vm = XCALLOC(MTYPE_PBR_VALMASK, sizeof(*vm));
		vm->val = vals[i];
		listnode_add(l, vm);
	}
	return l;
}

static void free_list(struct list **l)
{
	struct listnode *node, *nnode;
	struct bgp_pbr_val_mask *vm;

	if (!*l)
		return;
	for (ALL_LIST_ELEMENTS(*l, node, nnode, vm))
		XFREE(MTYPE_PBR_VALMASK, vm);
	list_delete(l);
}

static int run_case(const struct tcase *tc)
{
	static struct bgp bgp;
	struct bgp_pbr_filter bpf = {};
	struct bgp_pbr_or_filter bpof = {};
	struct bgp_pbr_range_port keep_src, keep_dst;
	struct list *type_list = NULL, *code_list = NULL;
	uint8_t protocol = tc->protocol ?: IPPROTO_ICMP;
	int rc;

	bpf.protocol = protocol;
	bpf.family = AF_INET;
	if (tc->keep_ports) {
		bpf.src_port = &keep_src;
		bpf.dst_port = &keep_dst;
	}
	if (tc->types)
		bpof.icmp_type = type_list = make_list(tc->types, tc->n_types);
	else if (tc->empty_types)
		bpof.icmp_type = type_list = list_new();
	if (tc->codes)
		bpof.icmp_code = code_list = make_list(tc->codes, tc->n_codes);

	bgp_pbr_init(&bgp);
	bgp_pbr_icmp_action(&bgp, NULL, &bpf, &bpof, tc->add, NULL, NULL);
	bgp_pbr_cleanup(&bgp);
	free_list(&type_list);
	free_list(&code_list);

	if (tc->keep_ports)
		rc = (bpf.src_port == &keep_src && bpf.dst_port == &keep_dst)
			     ? EXIT_MATCH
			     : EXIT_MISMATCH;
	else
		rc = (!bpf.src_port && !bpf.dst_port) ? EXIT_MATCH
						       : EXIT_MISMATCH;

	printf("    got: src_port %s, dst_port %s\n",
	       tc->keep_ports ? (bpf.src_port == &keep_src ? "kept" : "changed")
			      : (bpf.src_port ? "stale" : "NULL"),
	       tc->keep_ports ? (bpf.dst_port == &keep_dst ? "kept" : "changed")
			      : (bpf.dst_port ? "stale" : "NULL"));
	return rc;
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
	int failures = 0;

	printf("BGP Flowspec PBR ICMP action tests\n\n");

	for (size_t i = 0; i < array_size(tcases); i++) {
		const struct tcase *tc = &tcases[i];
		char why[256] = "";
		int status;
		pid_t pid;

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
		else if (WEXITSTATUS(status) == EXIT_MISMATCH)
			snprintfrr(why, sizeof(why), " (port pointers not cleared)");
		else if (WEXITSTATUS(status) != EXIT_MATCH)
			snprintfrr(why, sizeof(why), " (abnormal exit %d)", WEXITSTATUS(status));

		printf("[%-8s] %s ... %s%s\n", kind2str[tc->kind], tc->description,
		       why[0] ? "failed" : "OK", why);
		if (why[0])
			failures++;
	}

	printf("\n%d of %zu cases failed\n", failures, array_size(tcases));
	return failures ? 1 : 0;
}
