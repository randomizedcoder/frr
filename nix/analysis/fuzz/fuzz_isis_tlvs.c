// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: IS-IS TLV decoding with a pack/unpack round-trip oracle.
 *
 * Input: raw TLV bytes, as found after the PDU header of a received LSP,
 * IIH or SNP. Port of tests/isisd/test_fuzz_isis_tlv.c (the file-replay
 * test FRR already ships) to libFuzzer:
 *   1. isis_unpack_tlvs() + isis_format_tlvs() on the input
 *   2. copy, re-pack and re-unpack; the text form must match (else abort)
 *   3. fragment to 550 bytes and pack every fragment
 * Step 2 turns silent encode/decode asymmetries into crashes.
 */
#include <zebra.h>

#include "memory.h"
#include "sbuf.h"
#include "stream.h"

#include "isisd/isisd.h"
#include "isisd/isis_circuit.h"
#include "isisd/isis_network.h"
#include "isisd/isis_tlvs.h"

#include "fuzz_harness.h"

/* need these to link in libisis (tests/isisd/test_common.c) */
struct event_loop *master;
struct zebra_privs_t isisd_privs;

int isis_sock_init(struct isis_circuit *circuit)
{
	return 0;
}

#define FUZZ_STREAM_SIZE 1500

static void __attribute__((noreturn)) roundtrip_fail(const char *what, const char *a, const char *b)
{
	fprintf(stderr, "isis round-trip mismatch (%s)\n--- first:\n%s\n--- second:\n%s\n",
		what, a, b);
	abort();
}

/* Pack tlvs and unpack the result; any failure is a finding. */
static struct isis_tlvs *roundtrip(struct isis_tlvs *tlvs, const char *ctx,
				   const char *pass)
{
	struct stream *s = stream_new(FUZZ_STREAM_SIZE);
	struct isis_tlvs *out;
	const char *log;

	if (isis_pack_tlvs(tlvs, s, (size_t)-1, false, false))
		roundtrip_fail(pass, ctx ? ctx : "", "pack failed");
	stream_set_getp(s, 0);
	if (isis_unpack_tlvs(STREAM_READABLE(s), s, &out, &log))
		roundtrip_fail(pass, ctx ? ctx : "", log);
	stream_free(s);
	return out;
}

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	struct isis_tlvs *tlvs, *copy;
	struct isis_item *orig_auth;
	struct stream *s;
	struct list *fragments;
	struct listnode *node;
	const char *log;
	char *first;

	if (size > FUZZ_STREAM_SIZE)
		return 0;

	s = stream_new(FUZZ_STREAM_SIZE);
	stream_put(s, data, size);
	stream_set_getp(s, 0);

	if (isis_unpack_tlvs(STREAM_READABLE(s), s, &tlvs, &log)) {
		isis_free_tlvs(tlvs);
		stream_free(s);
		return 0;
	}

	(void)isis_format_tlvs(tlvs, NULL);

	/*
	 * Oracle: one pack/unpack pass may normalise (unknown sub-TLVs and auth
	 * are dropped, some SR router-capability state is not re-encoded), but
	 * a second pass must be a fixpoint. Auth TLVs are not re-encoded
	 * verbatim, so they are left out.
	 */
	orig_auth = tlvs->isis_auth.head;
	tlvs->isis_auth.head = NULL;
	copy = isis_copy_tlvs(tlvs);
	tlvs->isis_auth.head = orig_auth;
	isis_free_tlvs(tlvs);

	tlvs = roundtrip(copy, NULL, "first");
	isis_free_tlvs(copy);
	first = XSTRDUP(MTYPE_TMP, isis_format_tlvs(tlvs, NULL));
	copy = roundtrip(tlvs, first, "second");
	isis_free_tlvs(tlvs);
	tlvs = copy;
	if (strcmp(first, isis_format_tlvs(tlvs, NULL)))
		roundtrip_fail("re-unpacked TLVs differ", first,
			       isis_format_tlvs(tlvs, NULL));

	fragments = isis_fragment_tlvs(tlvs, 550);
	isis_free_tlvs(tlvs);
	if (fragments) {
		struct stream *fs = stream_new(550);
		struct isis_tlvs *frag;

		for (ALL_LIST_ELEMENTS_RO(fragments, node, frag)) {
			stream_reset(fs);
			if (isis_pack_tlvs(frag, fs, (size_t)-1, false, false))
				roundtrip_fail("fragment too large to pack",
					       first, isis_format_tlvs(frag, NULL));
			isis_free_tlvs(frag);
		}
		list_delete(&fragments);
		stream_free(fs);
	}

	XFREE(MTYPE_TMP, first);
	stream_free(s);
	return 0;
}
