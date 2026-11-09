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
    # semgrep from nixos-unstable currently fails to build (patchelf on
    # semgrep-core); take it from the stable channel until that is fixed.
    nixpkgs-semgrep.url = "github:NixOS/nixpkgs/nixos-26.05";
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

        analysis = import ./nix/analysis { inherit ctx src; };

        checks = import ./nix/checks {
          inherit pkgs;
          src = self;
        };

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
        frrLab = import ./nix/derivation.nix {
          ctx = import ./nix/lib.nix {
            inherit pkgs lib;
            src = frr-lab-src;
          };
          src = frr-lab-src;
          doCheck = false;
          pnameSuffix = "-lab";
        };
        isisFlexAlgoLab = import ./nix/labs/isis-flex-algo {
          inherit microvmLib;
          frr = frrLab;
        };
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
          isis-flex-algo = isisFlexAlgoLab.runner;
        };

        checks =
          checks
          // {
            inherit frr;
            inherit (analysis) fuzz-replay triage-tests;
          }
          // lib.optionalAttrs (system == "x86_64-linux") {
            bgp-link-bandwidth = bgpLab.check;
            isis-flex-algo = isisFlexAlgoLab.check;
          };

        apps = lib.optionalAttrs (system == "x86_64-linux") (
          isisFlexAlgoLab.apps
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
