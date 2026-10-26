# SPDX-License-Identifier: GPL-2.0-or-later
#
# Link the out-of-tree fuzz harnesses against an FRR build tree.
# Used as:  make -f Makefile -f nix/analysis/fuzz/fuzz.mk FUZZ_SRC=... fuzz-all
# so the harnesses compile with exactly FRR's own COMPILE flags and link the
# same libraries the tests/ programs do (see BGP_TEST_LDADD in
# tests/bgpd/subdir.am and ISISD_TEST_LDADD in tests/isisd/subdir.am).

FUZZ_SRC ?= nix/analysis/fuzz
FUZZ_OUT ?= fuzz-out

FUZZ_COMPILE = $(COMPILE) -I$(FUZZ_SRC) -Wno-error -Wno-missing-prototypes \
	-Wno-missing-declarations -Wno-unused-parameter
FUZZ_LINK = $(LIBTOOL) --tag=CC --mode=link $(CCLD) $(CFLAGS) $(LDFLAGS) -static

# whole-archive: printfrr extensions (%pLS, %pFX, ...) register from
# constructors in objects nothing references; a plain static link drops them
# and the formatters print raw pointers. One -Wl word so libtool keeps it intact.
LIB_FUZZ_LIBS = -Wl,--whole-archive,lib/.libs/libfrr.a,--no-whole-archive \
	lib/libfrr.la $(LIBCAP) $(LIBYANG_LIBS) -lm
BGP_FUZZ_LIBS = bgpd/libbgp.a $(RFPLDADD) $(LIB_FUZZ_LIBS) $(UST_LIBS)
ISIS_FUZZ_LIBS = isisd/libisis.a $(LIB_FUZZ_LIBS)

fuzz_bgp_attr_LIBS = $(BGP_FUZZ_LIBS)
fuzz_bgp_open_LIBS = $(BGP_FUZZ_LIBS)
fuzz_bgp_packet_LIBS = $(BGP_FUZZ_LIBS)
fuzz_isis_tlvs_LIBS = $(ISIS_FUZZ_LIBS)
fuzz_zapi_LIBS = $(LIB_FUZZ_LIBS)
fuzz_prefix_LIBS = $(LIB_FUZZ_LIBS)
fuzz_vrrp_LIBS = $(LIB_FUZZ_LIBS)

FUZZERS = fuzz_bgp_attr fuzz_bgp_open fuzz_bgp_packet fuzz_isis_tlvs \
	fuzz_zapi fuzz_prefix fuzz_vrrp

FUZZ_BINS = $(addprefix $(FUZZ_OUT)/bin/,$(FUZZERS))
REPLAY_BINS = $(addprefix $(FUZZ_OUT)/bin/replay_,$(patsubst fuzz_%,%,$(FUZZERS)))

.PHONY: fuzz-all
fuzz-all: $(FUZZ_BINS) $(REPLAY_BINS)

$(FUZZ_OUT)/obj/%.o: $(FUZZ_SRC)/%.c $(FUZZ_SRC)/fuzz_harness.h
	@mkdir -p $(@D)
	$(FUZZ_COMPILE) -c -o $@ $<

$(FUZZ_OUT)/obj/vrrp_packet.o: vrrpd/vrrp_packet.c
	@mkdir -p $(@D)
	$(FUZZ_COMPILE) -Ivrrpd -c -o $@ $<

$(FUZZ_OUT)/bin/fuzz_vrrp $(FUZZ_OUT)/bin/replay_vrrp: $(FUZZ_OUT)/obj/vrrp_packet.o

$(FUZZ_OUT)/obj/fuzz_bgp_attr.o $(FUZZ_OUT)/obj/fuzz_bgp_open.o \
$(FUZZ_OUT)/obj/fuzz_bgp_packet.o: $(FUZZ_SRC)/fuzz_bgp_common.h

# libFuzzer binaries
$(FUZZ_OUT)/bin/fuzz_%: $(FUZZ_OUT)/obj/fuzz_%.o
	@mkdir -p $(@D)
	$(FUZZ_LINK) -fsanitize=fuzzer -o $@ $^ $(fuzz_$*_LIBS)

# plain-main replay binaries over the same objects
$(FUZZ_OUT)/bin/replay_%: $(FUZZ_OUT)/obj/fuzz_%.o $(FUZZ_OUT)/obj/replay_main.o
	@mkdir -p $(@D)
	$(FUZZ_LINK) -o $@ $^ $(fuzz_$*_LIBS)
