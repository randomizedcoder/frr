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
| `analysis-sanitizers` | ASan, LSan and UBSan build (FRR's `--enable-*-sanitizer`), running `make check`. |
| `analysis-tsan` | TSan build (clang), running `make check`. |
| `analysis-valgrind` | Unit tests under valgrind memcheck. |
| `fuzz` | libFuzzer harnesses, seed corpora and `bin/run-fuzzers` (see `analysis/fuzz/README.md`). |
| `fuzz-run` | Runs each harness for 20 s in the sandbox and collects crashes and reproductions. |
| `frr-configure`, `frr-build`, `frr-check`, `frr-compdb`, `frr-help` | Dev-shell helper commands. |

Each analysis output contains:

- `report.*`, the raw tool output
- `count.txt`, the number of findings
- `summary.txt`

Findings never fail a build. Only a tool that failed to run does.

The aggregates also contain `triage/`. Its `high-confidence.txt` lists
findings in security-relevant code (the protocol parsers, ZAPI and netlink)
that more than one tool flagged, or that a high-signal checker flagged.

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
