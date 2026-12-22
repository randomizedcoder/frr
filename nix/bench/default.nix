# nix/bench/default.nix
#
# BGP benchmark harness (doc/developer/bgp-fast-route-processing-plan.md
# §4 on the perf/doc branch). This file holds the parts that need no VM:
#
#   unit       checks.bench-unit: pytest over nix/bench/tests (tables
#              1.1-1.6 of the plan), seconds, no kvm
#   nlriSet    params -> store path of a generated UPDATE stream
#
# The labs, driver and apps are added by ./bgp (see there).

{
  pkgs,
  lib,
  ctx,
}:

let
  python = pkgs.python3.withPackages (ps: [ ps.pytest ]);

  # Facts the build-profile tests (table 1.6) check, from evaluation.
  profileFacts = pkgs.writeText "profile-facts.json" (
    builtins.toJSON {
      dev = ctx.configureFlagsFor "dev";
      bench = ctx.configureFlagsFor "bench";
      default = ctx.configureFlags;
      unknownEvaluates = (builtins.tryEval (builtins.deepSeq (ctx.configureFlagsFor "x") true)).success;
      unknownMessage = ctx.unknownProfileMessage "x";
    }
  );

  tree = pkgs.runCommand "frr-bench-tree" { } ''
    mkdir -p $out
    cp -r ${./nlri} $out/nlri
    cp -r ${./tests} $out/tests
    cp ${./probe.py} $out/probe.py
    cp ${./compare.py} $out/compare.py
    cp ${./driver.py} $out/driver.py
    mkdir $out/bgp
    cp ${./bgp/bench.py} $out/bgp/bench.py
    mkdir $out/equiv
    cp ${./equiv/test.py} $out/equiv/test.py
    cp ${./equiv/compare.py} $out/equiv/compare.py
    cp ${./snapshot.py} $out/snapshot.py
    cp ${../microvm/hostguard.py} $out/hostguard.py
    cp ${../microvm/agent.py} $out/agent.py
  '';
in
{
  inherit python tree;

  unit =
    pkgs.runCommand "bench-unit"
      {
        nativeBuildInputs = [ python ];
        PROFILE_FACTS = profileFacts;
      }
      ''
        cp -r ${tree} bench
        chmod -R u+w bench
        cd bench
        MICROVM_DIR=$PWD python -m pytest -v -p no:cacheprovider tests | tee $out
      '';

  # One generated UPDATE stream as a store path (§5.0 NLRI sets).
  nlriSet =
    name: args:
    pkgs.runCommand "nlri-${name}" { nativeBuildInputs = [ python ]; } ''
      python ${./nlri}/gen.py ${lib.cli.toCommandLineShellGNU { } args} --out $out
    '';
}
