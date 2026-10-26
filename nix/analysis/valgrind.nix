# nix/analysis/valgrind.nix
#
# Unit-test suite under valgrind memcheck. Build normally, then replace each
# tests/**/test_* program that has a pytest wrapper (test_*.py) with a shim
# that runs the original under `libtool --mode=execute valgrind`, and re-run
# tests/runtests.py. libtool execute mode resolves its wrapper scripts to
# the real ELF under .libs/. FRR's tools/valgrind.supp silences known noise.
{ ctx, src }:

let
  inherit (ctx)
    pkgs
    mkAnalysisDrv
    configureFrr
    scrubStore
    ;
in
mkAnalysisDrv {
  name = "valgrind";
  inherit src;
  extraNativeBuildInputs = ctx.packages.checkInputs ++ [ pkgs.valgrind ];

  buildPhase = ''
    runHook preBuild
    ${configureFrr [ ]}
    make -j"$NIX_BUILD_CORES"
    make -j"$NIX_BUILD_CORES" check || true
    runHook postBuild
  '';

  installPhase = ''
    mkdir -p $out "$TMPDIR/vg"
    for w in $(find tests -type f -name 'test_*' -perm -u+x ! -name '*.py' ! -name '*.o'); do
      [ -f "$w.py" ] || continue
      mv "$w" "$w.real"
      cat > "$w" <<SHIM
    #!${pkgs.runtimeShell}
    exec $PWD/libtool --mode=execute ${pkgs.valgrind}/bin/valgrind \
      --leak-check=full --errors-for-leak-kinds=definite \
      --suppressions=$PWD/tools/valgrind.supp \
      --log-file=$TMPDIR/vg/\$(basename \$0).%p.log \
      $PWD/$w.real "\$@"
    SHIM
      chmod +x "$w"
    done
    (cd tests && python3 "$PWD/runtests.py" -q . > "$TMPDIR/check.log" 2>&1) || true
    cp "$TMPDIR/check.log" $out/check.log

    cat "$TMPDIR"/vg/*.log 2>/dev/null | ${scrubStore} | sed "s|$PWD/||g" > $out/report.txt || true
    errors=$(grep -oP 'ERROR SUMMARY: \K[0-9]+' $out/report.txt | awk '{s+=$1} END {print s+0}')
    lost=$(grep -oP 'definitely lost: \K[0-9,]+(?= bytes)' $out/report.txt | tr -d , | awk '{s+=$1} END {print s+0}')
    echo "$errors" > $out/count.txt
    {
      echo "=== valgrind memcheck (unit tests) ==="
      echo "logs: $(ls "$TMPDIR"/vg | wc -l)"
      echo "errors (sum of ERROR SUMMARY): $errors"
      echo "definitely lost bytes: $lost"
    } > $out/summary.txt
    cat $out/summary.txt
  '';
}
