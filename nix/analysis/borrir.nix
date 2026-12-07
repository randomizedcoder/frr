# nix/analysis/borrir.nix
#
# borrIR (github:fzakaria/borrir), a borrow checker for LLVM IR: use after
# free, double free, leaks, dangling stack pointers and aliasing, one function
# at a time.
#
#   report    every .c in the compilation database under the analysis roots
#   selftest  borrir/fixtures: each function's codes must match expected.json
#
# borrIR knows malloc/free; borrir/ownership.json teaches it FRR's own pairs
# (XMALLOC/XFREE, streams, JSON objects). borrir/postfilter.py then classifies
# the finding shapes the 2026-12-07 full-tree adjudication proved false
# positives (see its docstring): report.txt keeps everything, review.txt is
# the unclassified queue, fp.txt lists the classified with reasons.
# Not in the quick/standard/deep aggregates: E0003/E0004/E0006 are mostly noise
# on C.
{
  ctx,
  compileDb,
  roots,
  borrir,
}:

let
  inherit (ctx) pkgs lib packages;
  llvm = pkgs.llvmPackages_22;
  driver = ./borrir;

  # The stdenv of this clang, so that its wrapper sees FRR's buildInputs.
  mkRun =
    name: script:
    pkgs.runCommandWith
      {
        inherit (llvm) stdenv;
        name = "frr-analysis-${name}";
        derivationArgs = {
          nativeBuildInputs = [
            llvm.llvm
            borrir
            pkgs.pkg-config
            pkgs.python3
          ];
          inherit (packages) buildInputs;
          hardeningDisable = [ "all" ];
          env.PYTHONDONTWRITEBYTECODE = "1";
        };
      }
      ''
        mkdir -p $out
        ${script}
      '';
in
{
  report = mkRun "borrir" ''
    python3 ${driver}/check.py ${compileDb} $out \
      ${lib.escapeShellArg (lib.concatStringsSep "|" roots.dirs)} \
      ${lib.escapeShellArg roots.generatedRegex}
  '';

  selftest = mkRun "borrir-selftest" ''
    cp ${driver}/fixtures/ownership_cases.c .
    cp ${driver}/fixtures/fp_cases.c .
    mkdir -p $out/fp
    python3 ${driver}/check.py --files $out ownership_cases.c
    python3 ${driver}/selftest.py ${driver}/fixtures/expected.json $out/report.txt | tee $out/result.txt
    r1=''${PIPESTATUS[0]}
    python3 ${driver}/check.py --files $out/fp fp_cases.c
    python3 ${driver}/selftest_fp.py ${driver}/fixtures/fp_expected.json $out/fp | tee -a $out/result.txt
    r2=''${PIPESTATUS[0]}
    [ "$r1" -eq 0 ] && [ "$r2" -eq 0 ]
  '';
}
