# FRR fuzz harnesses

Out-of-tree libFuzzer harnesses. They link FRR's internal libraries the same
way `tests/` does, so FRR sources stay unmodified. `../fuzz.nix` builds them.

```sh
nix build .#fuzz                                   # harnesses + seeds + runner
FUZZ_TIME=1800 FUZZ_FORK=4 ./result/bin/run-fuzzers # long run, outside the sandbox
nix build .#fuzz-run && cat result/summary.txt     # 20 s per harness, sandboxed
nix build .#checks.x86_64-linux.fuzz-replay        # seeds through replay_* builds
```

`run-fuzzers` writes the following into `$FUZZ_WORKDIR/<harness>/`:

- `corpus/`
- `crashes/` (crash, timeout and oom inputs)
- `repro/<input>.txt` (symbolized reproduction)
- `fuzz.log`

It also writes `$FUZZ_WORKDIR/summary.txt`.

To reproduce one input, run `./result/bin/fuzz_<h> <input>` or `./result/bin/replay_<h> <input>`.

## Harnesses

Every harness takes its first input byte as a selector or control byte. The
harness source documents what that byte does.

| harness | entry point | reachable from |
|---|---|---|
| `fuzz_bgp_attr` | `bgp_attr_parse()` + `bgp_nlri_parse()` (MP_REACH/UNREACH for every AFI/SAFI) | any established BGP peer (UPDATE) |
| `fuzz_bgp_open` | `bgp_open_option_parse()`, `bgp_capability_receive()` | any TCP peer that passes the OPEN header checks; established peer (CAPABILITY) |
| `fuzz_bgp_packet` | `bgp_process_packet()`: UPDATE, ROUTE-REFRESH/ORF, CAPABILITY, KEEPALIVE | established BGP peer |
| `fuzz_isis_tlvs` | `isis_unpack_tlvs()` + pack/unpack round-trip oracle | any IS-IS neighbor on the link (LSP/IIH/SNP) |
| `fuzz_zapi` | 22 `lib/zclient.c` decoders (route, nexthop, labels, SR policy, SRv6, opaque, neigh, notify, interface) | local zserv clients (zebra side), zebra (daemon side) |
| `fuzz_vrrp` | `vrrp_pkt_parse_datagram()` + `vrrp_pkt_adver_dump()` | any host on the VRRP segment |
| `fuzz_prefix` | `str2prefix`, `str2sockunion`, `prefix_str2mac`, `str2ipaddr`, `str_to_esi`, `mpls_str2label`, ... | CLI / northbound config input |

## Seeds

`gen_seeds.py` hand-builds well-formed seeds for each harness, such as UPDATEs
for v4, v6, VPNv4, EVPN and flowspec, and OPENs that carry every capability.
The VRRP seeds have valid checksums.

`isis_seeds.py` extracts the 405 inputs from FRR's own
`tests/isisd/test_fuzz_isis_tlv_tests.h.gz`.

## Adding a harness

1. Add `fuzz_<name>.c`, which defines `LLVMFuzzerTestOneInput`. Put one-time
   setup behind `FUZZ_ONCE`.
2. In `fuzz.mk`, add the harness to `FUZZERS` and give it a `fuzz_<name>_LIBS`
   line.
3. In `../fuzz.nix`, add it to `harnesses` and `maxLen`.
4. Add seeds to `gen_seeds.py`.

## Not fuzzed yet

The following need a running daemon instance and interface state that the
harnesses don't fake yet:

- OSPFv2/v3 packet and LSA parsing
- PIM
- LDP
- babel
- EIGRP
- zebra's own `zapi_msg.c` handlers, whose decoders are static
