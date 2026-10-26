// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * libFuzzer harness: lib string parsers used on CLI, northbound (YANG) and
 * config input: prefixes, addresses, MAC/ESI, route distinguishers, labels.
 *
 * Input: one selector byte, then a string (NUL-terminated by the harness).
 * Parsed values are formatted back with the printfrr extensions (%pFX, %pSU,
 * %pEA, %pIA, ...), which exercises lib/printfrr.c and prefix.c's printers.
 */
#include <zebra.h>

#include "ipaddr.h"
#include "memory.h"
#include "mpls.h"
#include "prefix.h"
#include "printfrr.h"
#include "sockunion.h"

#include "fuzz_harness.h"

struct event_loop *master;

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size)
{
	char out[PREFIX_STRLEN * 4];
	char *str;
	uint8_t sel;

	sel = fuzz_take_byte(&data, &size);
	if (size > 512)
		return 0;
	str = malloc(size + 1);
	memcpy(str, data, size);
	str[size] = '\0';

	switch (sel % 8) {
	case 0: {
		struct prefix p;

		if (str2prefix(str, &p) > 0) {
			snprintfrr(out, sizeof(out), "%pFX", &p);
			apply_mask(&p);
		}
		break;
	}
	case 1: {
		union sockunion su;

		if (str2sockunion(str, &su) == 0)
			snprintfrr(out, sizeof(out), "%pSU", &su);
		break;
	}
	case 2: {
		struct ethaddr mac;

		if (prefix_str2mac(str, &mac))
			snprintfrr(out, sizeof(out), "%pEA", &mac);
		break;
	}
	case 3: {
		struct ipaddr ip;

		if (str2ipaddr(str, &ip) == 0)
			snprintfrr(out, sizeof(out), "%pIA", &ip);
		break;
	}
	case 4: {
		esi_t esi;

		if (str_to_esi(str, &esi))
			esi_to_str(&esi, out, sizeof(out));
		break;
	}
	case 5: {
		mpls_label_t labels[MPLS_MAX_LABELS];
		uint8_t num = 0;

		if (mpls_str2label(str, &num, labels) == 0)
			mpls_label2str(num, labels, out, sizeof(out), ZEBRA_LSP_NONE, 1);
		break;
	}
	case 6: {
		struct prefix_ipv4 p4;

		if (str2prefix_ipv4(str, &p4) > 0)
			snprintfrr(out, sizeof(out), "%pFX", &p4);
		break;
	}
	case 7: {
		struct prefix_eth pe;

		if (str2prefix_eth(str, &pe) > 0)
			snprintfrr(out, sizeof(out), "%pFX", &pe);
		break;
	}
	}

	free(str);
	return 0;
}
