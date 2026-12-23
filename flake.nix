#
# flake.nix for FRRouting
#
# A reproducible development environment, a hermetic build, and a suite of
# static, dynamic, and fuzz analysis targets. This slim flake wires together
# single-purpose modules under nix/ (see nix/README.md).
#
# Enter the development shell:
#   nix develop                       # then: frr-help
#
# Build the daemons (unit tests run as part of the build):
#   nix build .#frr && ./result/sbin/bgpd --version
#
# Run the analysis (nix/README.md lists every target):
#   nix build .#analysis-deep && cat result/summary.txt
#   nix build .#fuzz && FUZZ_TIME=300 ./result/bin/run-fuzzers
#
# NOTE: flakes only see git-tracked files. After adding or editing files
# under nix/, `git add` them before `nix build` / `nix develop`.
#
{
  description = "FRRouting — build, dev shell, static analysis and fuzzing";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
    microvm = {
      url = "github:astro/microvm.nix/4876e2ae2de6ce225f4ccf664ae441128aa3f03a";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # FRR source for the microVM labs (nix/labs/isis-flex-algo). Override
    # it to test a branch without touching this checkout, e.g.
    #   --override-input frr-lab-src 'git+file:///path/to/frr?ref=my-branch'
    frr-lab-src = {
      url = "github:FRRouting/frr";
      flake = false;
    };
    # BGP benchmark sides (nix/bench): base is pinned upstream, cand is the
    # change under test. Both default to the frr-lab-src revision; point
    # cand at a branch with
    #   --override-input frr-bench-cand 'git+file:///path/to/frr?ref=perf/x'
    frr-bench-base = {
      url = "github:FRRouting/frr/6cbbd54cc3d0db962e0a8a5453b57564aecd6edb";
      flake = false;
    };
    frr-bench-cand = {
      url = "github:FRRouting/frr/6cbbd54cc3d0db962e0a8a5453b57564aecd6edb";
      flake = false;
    };
    # semgrep from nixos-unstable currently fails to build (patchelf on
    # semgrep-core); take it from the stable channel until that is fixed.
    nixpkgs-semgrep.url = "github:NixOS/nixpkgs/nixos-26.05";
    # LLVM-IR borrow checker (nix/analysis/borrir.nix), pinned by rev.
    borrir = {
      url = "github:fzakaria/borrir/1790d74c7335ebb0fed9173d60cffad94fcecd02";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  # Linux-only: zebra's netlink dataplane, libcap and the sanitizer /
  # valgrind tooling don't apply to Darwin, so don't generate those attrs.
  outputs =
    {
      self,
      nixpkgs,
      flake-utils,
      nixpkgs-semgrep,
      microvm,
      frr-lab-src,
      frr-bench-base,
      frr-bench-cand,
      borrir,
    }:
    flake-utils.lib.eachSystem [ "x86_64-linux" "aarch64-linux" ] (
      system:
      let
        pkgs = import nixpkgs {
          inherit system;
          overlays = [
            (_final: _prev: { inherit (nixpkgs-semgrep.legacyPackages.${system}) semgrep; })
          ];
        };
        inherit (nixpkgs) lib;
        # The FRR tree without the Nix files, so editing nix/ doesn't
        # invalidate every FRR build. Modules reference their own helper
        # files (harnesses, rules, triage) as Nix paths instead.
        src = lib.cleanSourceWith {
          src = self;
          filter =
            path: fileType:
            let
              rel = lib.removePrefix (toString self + "/") (toString path);
            in
            lib.cleanSourceFilter path fileType
            && !(rel == "nix" || lib.hasPrefix "nix/" rel || rel == "flake.nix" || rel == "flake.lock");
        };

        ctx = import ./nix/lib.nix { inherit pkgs lib src; };

        frr = import ./nix/derivation.nix { inherit ctx src; };

        shellCommands = import ./nix/shell-commands.nix { inherit ctx; };
        devshell = import ./nix/devshell.nix { inherit ctx shellCommands; };

        analysis = import ./nix/analysis {
          inherit ctx src;
          borrir = borrir.packages.${system}.default;
        };
        # The same analysis of frr-lab-src, i.e. of any branch or revision.
        labAnalysis = import ./nix/analysis {
          ctx = labCtx;
          src = frr-lab-src;
          borrir = borrir.packages.${system}.default;
        };

        checks = import ./nix/checks {
          inherit pkgs;
          src = self;
        };

        bench = import ./nix/bench { inherit pkgs lib ctx; };

        bgpLab = import ./nix/labs/bgp-link-bandwidth {
          inherit
            ctx
            frr
            microvm
            nixpkgs
            ;
        };

        # Multi-router labs (nix/microvm), running FRR built from frr-lab-src.
        microvmLib = import ./nix/microvm {
          inherit
            pkgs
            lib
            microvm
            nixpkgs
            ;
        };
        labCtx = import ./nix/lib.nix {
          inherit pkgs lib;
          src = frr-lab-src;
        };
        frrLab = import ./nix/derivation.nix {
          ctx = labCtx;
          src = frr-lab-src;
          doCheck = false;
          pnameSuffix = "-lab";
        };
        # Release-style builds (-O2 -g, frame pointers) of the two benchmark sides.
        mkBenchFrr =
          side: benchSrc:
          import ./nix/derivation.nix {
            ctx = import ./nix/lib.nix {
              inherit pkgs lib;
              src = benchSrc;
            };
            src = benchSrc;
            profile = "bench";
            doCheck = false;
            pnameSuffix = "-bench-${side}";
          };
        frrBenchBase = mkBenchFrr "base" frr-bench-base;
        frrBenchCand = mkBenchFrr "cand" frr-bench-cand;
        # feeders -> DUT -> sink labs per scenario and DUT, the bench-bgp
        # driver and checks.bench-smoke (nix/bench/bgp).
        benchBgp = import ./nix/bench/bgp {
          inherit pkgs lib microvmLib;
          inherit bench;
          scenarios = import ./nix/bench/scenarios.nix;
          frrBase = frrBenchBase;
          frrCand = frrBenchCand;
          revs = {
            frr-base = frr-bench-base.rev or "unknown";
            frr-cand = frr-bench-cand.rev or frr-bench-cand.dirtyRev or "unknown";
            bird2 = pkgs.bird2.version;
            bird3 = pkgs.bird3.version;
          };
        };
        # Layer B equivalence lab per DUT and the bench-equiv driver.
        benchEquiv = import ./nix/bench/equiv {
          inherit pkgs lib microvmLib;
          inherit (bench) python;
          frrBase = frrBenchBase;
          frrCand = frrBenchCand;
          revs = {
            frr-base = frr-bench-base.rev or "unknown";
            frr-cand = frr-bench-cand.rev or frr-bench-cand.dirtyRev or "unknown";
          };
        };
        isisFlexAlgoLab = import ./nix/labs/isis-flex-algo {
          inherit microvmLib;
          frr = frrLab;
        };
        # Labs that may not be committed yet. A git flake only sees tracked
        # files, so a missing one is skipped instead of breaking evaluation.
        newLabs = lib.filterAttrs (name: _: builtins.pathExists (./nix/labs + "/${name}")) {
          ospf-te-as-ri = import ./nix/labs/ospf-te-as-ri {
            inherit microvmLib;
            frr = frrLab;
          };
          bgp-rpki = import ./nix/labs/bgp-rpki {
            inherit microvmLib;
            frr = frrLab;
          };
        };
        # One topotest as root in a microVM; FRR and the test from frr-lab-src.
        # bgp_deterministic_med only exists on the fork's perf/fix-dmed branch.
        topotestLabs =
          map
            (
              topotest:
              import ./nix/labs/topotest {
                inherit pkgs microvmLib topotest;
                frr = frrLab;
                src = frr-lab-src;
              }
            )
            [
              "isis_flex_algo_fad_size"
              "bgp_deterministic_med"
            ];
      in
      {
        packages = {
          inherit frr;
          default = frr;

          # Compilation database (consumed by clang-tidy / cppcheck).
          compile-db = analysis.compileDb;

          # Aggregate analysis levels.
          analysis-quick = analysis.quick;
          analysis-standard = analysis.standard;
          analysis-deep = analysis.deep;

          # Per-tool static analysis.
          analysis-clang-tidy = analysis.clang-tidy;
          analysis-cppcheck = analysis.cppcheck;
          analysis-flawfinder = analysis.flawfinder;
          analysis-semgrep = analysis.semgrep;
          analysis-coccinelle = analysis.coccinelle;
          analysis-clang-analyzer = analysis.clang-analyzer;
          analysis-gcc-warnings = analysis.gcc-warnings;
          analysis-gcc-analyzer = analysis.gcc-analyzer;

          # LLVM-IR borrow checker: this tree, and frr-lab-src.
          analysis-borrir = analysis.borrir;
          analysis-borrir-lab = labAnalysis.borrir;

          # Dynamic analysis: sanitizer builds running `make check`.
          analysis-sanitizers = analysis.sanitizers;
          analysis-tsan = analysis.thread-sanitizer;
          analysis-valgrind = analysis.valgrind;

          # Fuzzing.
          fuzz = analysis.fuzzers; # harnesses + corpora + run-fuzzers
          inherit (analysis) fuzz-run; # bounded sandboxed run, collect crashes
        }
        // shellCommands.packages
        // lib.optionalAttrs (system == "x86_64-linux") {
          bgp-link-bandwidth = bgpLab.runner;
          frr-lab = frrLab;
          frr-bench-base = frrBenchBase;
          frr-bench-cand = frrBenchCand;
          isis-flex-algo = isisFlexAlgoLab.runner;
        }
        // lib.optionalAttrs (system == "x86_64-linux") benchBgp.packages
        // lib.optionalAttrs (system == "x86_64-linux") benchEquiv.packages
        // lib.optionalAttrs (system == "x86_64-linux") (lib.mapAttrs (_: lab: lab.runner) newLabs);

        checks =
          checks
          // {
            inherit frr;
            inherit (analysis) fuzz-replay triage-tests borrir-selftest;
            bench-unit = bench.unit;
          }
          // lib.optionalAttrs (system == "x86_64-linux") {
            bgp-link-bandwidth = bgpLab.check;
            isis-flex-algo = isisFlexAlgoLab.check;
            bench-smoke = benchBgp.smoke;
          }
          // lib.optionalAttrs (system == "x86_64-linux") (lib.mapAttrs (_: lab: lab.check) newLabs);

        apps = lib.optionalAttrs (system == "x86_64-linux") (
          isisFlexAlgoLab.apps
          // lib.concatMapAttrs (_: lab: lab.apps) newLabs
          // lib.foldl' (apps: lab: apps // lab.apps) { } topotestLabs
          // benchBgp.apps
          // benchEquiv.apps
          // {
            bgp-link-bandwidth = {
              type = "app";
              program = "${bgpLab.runner}/bin/bgp-link-bandwidth";
            };
            test-bgp-link-bandwidth = {
              type = "app";
              program = "${bgpLab.runner}/bin/test-bgp-link-bandwidth";
            };
          }
        );

        devShells.default = devshell;

        formatter = pkgs.nixfmt-tree;
      }
    );
}
