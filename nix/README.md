# Nix flake for FRR

[`../flake.nix`](../flake.nix) is thin wiring. Each concern lives in its own
module under `nix/`. The flake only sees **git-tracked** files, so `git add`
new or edited files before you `nix build`.

## Quick start

```sh
nix develop                         # dev shell; prints frr-help
frr-configure && frr-build && frr-check

nix build .#frr                     # hermetic build + `make check`
./result/sbin/bgpd --version

nix build .#analysis-quick  && cat result/summary.txt   # clang-tidy + cppcheck
nix build .#analysis-deep   && cat result/summary.txt   # every static tool
nix build .#analysis-sanitizers                         # make check under ASan+UBSan
nix build .#fuzz && FUZZ_TIME=600 ./result/bin/run-fuzzers

nix flake check                     # nix-fmt, deadnix, statix, frr, triage tests, fuzz replay
nix fmt                             # format the Nix files

nix run path:.#test-bgp-link-bandwidth -- --accel auto
nix run path:.#bgp-link-bandwidth     # interactive FRR and GoBGP microVMs
```

## Targets

| target | what it does |
|---|---|
| `frr` (default) | Builds FRR with the CI configure flags (`lib.nix`) and runs `make check`. |
| `compile-db` | Configured, built source tree with `compile_commands.json` (bear). |
| `analysis-quick` | Runs clang-tidy and cppcheck, then triage. |
| `analysis-standard` | quick, plus flawfinder, scan-build, gcc warnings and coccinelle. |
| `analysis-deep` | standard, plus `gcc -fanalyzer` and semgrep (FRR rules). |
| `analysis-<tool>` | One tool on its own: `clang-tidy`, `cppcheck`, `flawfinder`, `semgrep`, `coccinelle`, `clang-analyzer`, `gcc-warnings` or `gcc-analyzer`. |
| `analysis-borrir` | [borrIR](https://github.com/fzakaria/borrir) LLVM-IR borrow checker (use after free, double free, leaks, stack escapes), with FRR's alloc/free pairs from `analysis/borrir/ownership.json`. Not in the aggregates. |
| `analysis-borrir-lab` | The same over `frr-lab-src`; override that input to check another revision. |
| `analysis-sanitizers` | ASan, LSan and UBSan build (FRR's `--enable-*-sanitizer`), running `make check`. |
| `analysis-tsan` | TSan build (clang), running `make check`. |
| `analysis-valgrind` | Unit tests under valgrind memcheck. |
| `fuzz` | libFuzzer harnesses, seed corpora and `bin/run-fuzzers` (see `analysis/fuzz/README.md`). |
| `fuzz-run` | Runs each harness for 20 s in the sandbox and collects crashes and reproductions. |
| `frr-configure`, `frr-build`, `frr-check`, `frr-compdb`, `frr-help` | Dev-shell helper commands. |
| `bgp-link-bandwidth` | Builds the paired FRR/GoBGP microVM launcher; `nix run` starts an interactive lab. |
| `test-bgp-link-bandwidth` (app) | Boots the same guests, verifies both bandwidth communities and independent withdrawals, and saves evidence. |

## BGP interoperability lab

The x86_64 Linux lab uses `microvm.nix` and QEMU with an isolated Unix
datagram link between two guests. FRR comes from this checkout. GoBGP
advertises `5.5.5.0/24` with `LB:65001:750000000` (6 Gbit/s) and
`6.6.6.0/24` at 200 Gbit/s by default. The latter encodes as 24999999488 bytes/s
after IEEE binary32 rounding. These attributes do not require a 200 Gbit/s
host interface.

Set `bandwidth6Gbps` in [topology.nix](labs/bgp-link-bandwidth/topology.nix)
to the desired whole-number Gbit/s value (for example, `100` or `400`), then
rerun the lab. Nix converts it to bytes/s and the startup injector passes it
to gobgpd through `gobgp global rib add ... lb 65001 VALUE`. The automated
checks use the same value, including IEEE binary32 rounding. The bandwidth
for `5.5.5.0/24` is configured separately in the same file.

```sh
nix run path:.#test-bgp-link-bandwidth -- --accel auto
nix run path:.#test-bgp-link-bandwidth -- --accel tcg --output /tmp/bgp-evidence
nix build path:.#checks.x86_64-linux.bgp-link-bandwidth -L
nix run path:.#bgp-link-bandwidth
```

`auto` selects KVM when accessible and otherwise software emulation (TCG).
The cached flake check requires a builder with the `kvm` system feature.
Building `packages.bgp-link-bandwidth` prepares guests without booting them;
the test app always performs a fresh run. A new evidence directory contains
the summary, per-guest boot logs, command transcripts, initial RIB JSON,
configurations, daemon versions, and service journals. Without `--output`,
evidence goes under `$XDG_CACHE_HOME/frr-bgp-lab` or
`~/.cache/frr-bgp-lab`. `--timeout` sets the overall startup/test deadline
in seconds (default 600); interactive input begins after convergence and
has no time limit. `--output` must name a directory that does not yet exist.

At the interactive prompt, run commands in either guest:

```text
frr vtysh -c 'show bgp ipv4 unicast 6.6.6.0/24'
gobgp gobgp global rib
quit
```

The test also restarts gobgpd and verifies that both routes are injected
again. The launcher stops both guests on exit. It requires no host root, TAP
interfaces, bridge, or open management TCP ports. Its root command agent
is exposed only over per-run Unix sockets. Guests share `/nix/store` and
use disposable runtime state. The lab patches a GoBGP 4.10.0 CLI argument
count bug for `lb ASN BANDWIDTH` and runs a regression test during that
package's build. The daemon remains the pinned Nixpkgs GoBGP daemon.
See [the design](bgp-link-bandwidth-design.md) for the topology and encoding.

## Multi-router microVM labs

`nix/microvm` builds labs of N FRR routers joined by point-to-point links.
Each link is a pair of QEMU `dgram` netdevs over per-run Unix sockets, so a
lab needs `/dev/kvm` (or TCG) but no root, TAP, or bridge, and link-local
multicast (IS-IS, OSPF) passes untouched. The host drives each guest
through a virtio-serial command agent. `mkLab` takes the nodes (NixOS
modules setting `frrLab.package` and `frrLab.daemons.<daemon>`), the links
and a Python test module, and returns a runner, a `kvm` flake check and two
apps. Node *i* (sorted by name) gets loopback `10.0.0.i/32` and sysid
`0000.0000.00ii`; link *j* is `10.255.j.0/30`; the interface towards a peer
is `eth-<peer>`. mgmtd and zebra always run. Sanitizer reports from
ASan/UBSan builds are collected with the other evidence.

The labs run FRR built from the `frr-lab-src` input (pinned upstream
master; `nix build .#frr-lab`), so the same lab tests any branch:

```sh
nix run path:.#test-isis-flex-algo                 # pinned master
nix run path:.#test-isis-flex-algo --override-input frr-lab-src \
  'git+file:///home/das/Downloads/frr?ref=pr/isis-router-cap-fad-too-large'
nix run path:.#isis-flex-algo                      # interactive: rt1 vtysh -c '...'
```

`isis-flex-algo` (three routers in a triangle) checks that a Flex-Algo
definition too large to encode (rt1, priority 200, admin groups at bit
positions 1022/1023) is never advertised and never elected: every router
must decode every Router Capability and elect rt2's definition. Evidence
goes under `~/.cache/frr-microvm/<lab>/`.

`topotest-isis-flex-algo-fad-size` (one guest) runs the upstream topotest
`isis_flex_algo_fad_size` as root, with FRR and the test both taken from
`frr-lab-src`. The topotests are listed in `topotestLabs` in `flake.nix`;
`test-topotest-bgp-deterministic-med` is the other one:

```sh
nix run path:.#test-topotest-isis-flex-algo-fad-size --override-input frr-lab-src \
  'git+file:///home/das/Downloads/frr?ref=rework/isis-fad'
```

Each analysis output contains:

- `report.*`, the raw tool output
- `count.txt`, the number of findings
- `summary.txt`

Findings never fail a build. Only a tool that failed to run does.

The aggregates also contain `triage/`. Its `high-confidence.txt` lists
findings in security-relevant code (the protocol parsers, ZAPI and netlink)
that more than one tool flagged, or that a high-signal checker flagged.

## BGP benchmark

`nix/bench` measures how fast bgpd takes in, selects and sends on routes,
as a lab of `feeder1..N -> dut -> sink` microVMs (plan:
`doc/developer/bgp-fast-route-processing-plan.md` on `perf/doc`).

- Feeders replay a generated UPDATE stream (`nlri/gen.py`, cached as a
  store path) with a minimal speaker (`nlri/replay.py`).
- The DUT is `frr-base`, `frr-cand`, `bird2` or `bird3`. The two FRR
  sides are release-style builds (`-O2 -g`, frame pointers, unstripped) of
  the `frr-bench-base` and `frr-bench-cand` inputs.
- The sink is frr-base with `bgp no-rib`; it only counts.
- Phases: load (T0), converge (Loc-RIB, FIB, sink), churn (withdraw and
  re-announce a tenth), withdraw-all. Times are on the host clock.
- Each run writes `result.json` (bgpd CPU seconds, times per phase,
  UPDATEs to the sink, peak RSS) and the raw samples.

```sh
nix build .#checks.x86_64-linux.bench-unit    # pytest, no VM, seconds
nix build .#checks.x86_64-linux.bench-smoke   # 10k routes on frr-base, kvm

# base vs candidate, interleaved, 5 runs each; nix build args after --
nix run path:.#bench-bgp -- --scenario v4-1m-packed-1attr \
  --dut frr-base,frr-cand --repeat 5 --cpus 0-11 --load-guard \
  -- --override-input frr-bench-cand 'git+file:///home/das/Downloads/frr?ref=perf/x'

# A/A noise floor: the second frr-base is labelled frr-base#2
nix run path:.#bench-bgp -- --scenario v4-1m-packed-1attr --dut frr-base,frr-base --repeat 3

nix run path:.#bench-bgp-smoke-10k-bird2      # one run of one lab
```

Results go to `~/.cache/frr-bench/<time>/<dut>-<rep>/`. `report.txt` holds
the median, min, max and spread per metric and DUT, with the verdict of
each row in `nix/bench/scenarios.nix`. BIRD rows are recorded, never
judged. `--perf` adds `perf-report.txt` (bgpd from T0 to convergence).

Layer B (output equivalence, plan doc §5.2) runs every row of
`nix/bench/nlri/equiv.py` in one boot per DUT (2 feeders -> DUT -> sink)
and compares base and cand row by row: each row's own expectations, plus
identical normalised DUT RIB and FIB and sink RIB (IPv4 and IPv6):

```sh
nix run path:.#bench-equiv -- --dut frr-base,frr-base       # trust run, ~15 min
nix run path:.#bench-equiv -- --dut frr-base,frr-cand \
  -- --override-input frr-bench-cand 'git+file:///home/das/Downloads/frr?ref=perf/x'
nix run path:.#bench-equiv -- --dut frr-base,frr-base --only duplicate,flap-1k
```

Results go to `~/.cache/frr-bench/equiv-<time>/`: `report.txt`, and per
DUT `equiv.json` plus `<row>-dut.gz` / `<row>-sink.gz` (the normalised
tables, for diffing a FAIL).

## Module map

```
flake.nix                 inputs, per-system wiring, outputs
nix/
  lib.nix                 ctx: pkgs lib packages version configureFlags configureFrr
                          scrubStore mkAnalysisDrv
  packages.nix            build inputs, analysis tools, dev tools
  derivation.nix          the FRR package (also sanitizer variants via args)
  devshell.nix            mkShell + helpers
  shell-commands.nix      frr-* helper scripts (writeShellApplication)
  checks/                 nix-fmt, deadnix, statix
  labs/bgp-link-bandwidth/ microVM guests, isolated paired runner, BGP assertions
  microvm/                mkLab: N-router microVM labs (guest, frr module, agent, runner)
  labs/isis-flex-algo/    3-router IS-IS Flex-Algo election lab (PR #24057)
  labs/topotest/          one upstream topotest as root in a microVM
  bench/                  BGP benchmark: unit checks, NLRI generator, replay speaker
    bgp/                  feeders -> DUT -> sink labs, lab test (bench.py)
    equiv/                Layer B lab, lab test (test.py), bench-equiv driver (compare.py)
    nlri/equiv.py snapshot.py   Layer B rows and streams, normalised RIB/FIB snapshots
    scenarios.nix         Layer C scenarios and their compare rows
    probe.py compare.py driver.py   sampler, verdicts, interleaved runs
  analysis/
    default.nix           aggregator: mkCompileDbReport, mkSourceReport, mkAggregate
    roots.nix             analysed directories + generated-file regex
    compile-db.nix        bear over the full build
    clang-tidy.nix        bugprone/cert/clang-analyzer/misc checks
    cppcheck.nix          warning/style/performance/portability
    flawfinder.nix        libc hazard scan
    semgrep.nix           semgrep-rules.yaml (stream/length-handling rules) + fixtures
    coccinelle.nix        FRR's tools/coccinelle/*.cocci
    clang-analyzer.nix    scan-build with security/unix/taint checkers
    borrir.nix            borrIR borrow checker: report + selftest
    borrir/               driver, FRR ownership rules, selftest fixtures
    gcc.nix               gcc-warnings, gcc-analyzer
    sanitizers.nix        ASan+UBSan, TSan make-check runs
    valgrind.nix          memcheck make-check run
    fuzz.nix              fuzzers, fuzz-run, fuzz-replay
    fuzz/                 harness sources, fuzz.mk, seed generators
    triage/               finding parser/scorer (+ test_triage.py)
```

## Notes

- **Configure flags**: the flags in `lib.nix` mirror FRR CI, and include
  `--enable-dev-build`, `--enable-rpki`, `--enable-snmp` and
  `--enable-scripting`.
- **semgrep** comes from `nixpkgs-semgrep` (nixos-26.05), applied as an overlay,
  because the nixos-unstable build of semgrep is broken.
- **Sanitizer builds**: these set `ASAN_OPTIONS=detect_leaks=0` during the build,
  because `clippy` runs at build time and is built with the same flags.
- **gcc plugin**: gcc 16 can't build FRR's `frr-format` plugin. Configure
  reports it, and it does no harm.
