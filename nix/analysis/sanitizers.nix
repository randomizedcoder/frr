# nix/analysis/sanitizers.nix
#
# Dynamic analysis: build FRR with its own sanitizer switches
# (configure.ac --enable-*-sanitizer -> SAN_FLAGS) and run the unit-test
# suite (`make check`, tests/runtests.py) as the exercise.
#
#   sanitizers         ASan + LSan + UBSan
#   thread-sanitizer   TSan (clang)
#
# Every sanitizer report goes to a per-process log (log_path), so reports
# from test children aren't lost in pytest's captured output. Findings
# never fail the build; only a check run that didn't happen at all does.
{ ctx, src }:

let
  inherit (ctx)
    pkgs
    mkAnalysisDrv
    configureFrr
    scrubStore
    ;

  mkSanBuild =
    {
      name,
      configureArgs,
      runtimeEnv,
      markerGrep,
      description,
      useClang ? false,
    }:
    mkAnalysisDrv {
      inherit name src;
      extraNativeBuildInputs = ctx.packages.checkInputs ++ [ pkgs.llvm ];
      stdenv = if useClang then pkgs.clangStdenv else pkgs.stdenv;
      hardeningDisable = [ "fortify" ];

      buildPhase = ''
        runHook preBuild
        # clippy runs during the build; don't let its exit-time leak
        # report fail compilation.
        export ASAN_OPTIONS=detect_leaks=0
        ${configureFrr configureArgs}
        make -j"$NIX_BUILD_CORES"
        runHook postBuild
      '';

      installPhase = ''
        runHook preInstall
        mkdir -p $out "$TMPDIR/san"
        export ASAN_SYMBOLIZER_PATH=${pkgs.llvm}/bin/llvm-symbolizer
        ${runtimeEnv}

        make -k -j"$NIX_BUILD_CORES" check > "$TMPDIR/check.log" 2>&1 \
          && echo "check: passed" > $out/check.txt \
          || echo "check: failed (exit $?)" > $out/check.txt
        cp "$TMPDIR/check.log" $out/check.log
        cp tests/tests.xml $out/tests.xml 2>/dev/null || true

        # Sanitizer logs: one file per process.
        cat "$TMPDIR"/san/* 2>/dev/null | ${scrubStore} | sed "s|$PWD/||g" > $out/report.txt || true
        # Also catch anything printed to stderr instead of the log path.
        grep -E "${markerGrep}" $out/check.log >> $out/report.txt || true
        violations=$(grep -cE "${markerGrep}" $out/report.txt || true)
        echo "''${violations:-0}" > $out/count.txt

        # Unique first-frame summary lines, for the report.
        grep -E '^SUMMARY: ' $out/report.txt | sort | uniq -c | sort -rn > $out/unique.txt || true

        tests_line=$(grep -E '^=+ .*(passed|failed).* in ' $out/check.log | tail -1 || true)
        {
          echo "=== ${description} (make check) ==="
          cat $out/check.txt
          echo "pytest: ''${tests_line:-no summary line}"
          echo "sanitizer report lines: $(cat $out/count.txt)"
          echo ""
          cat $out/unique.txt
        } > $out/summary.txt
        cat $out/summary.txt

        if [ ! -s "$TMPDIR/check.log" ]; then
          echo "${name}: make check produced no output" >&2
          exit 1
        fi
        runHook postInstall
      '';
    };
in
{
  sanitizers = mkSanBuild {
    name = "sanitizers";
    description = "ASan + LSan + UBSan";
    configureArgs = [
      "--enable-address-sanitizer"
      "--enable-undefined-sanitizer"
    ];
    runtimeEnv = ''
      export ASAN_OPTIONS="detect_leaks=1:halt_on_error=0:abort_on_error=0:log_path=$TMPDIR/san/asan:symbolize=1"
      export UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=0:log_path=$TMPDIR/san/ubsan"
      export LSAN_OPTIONS="log_path=$TMPDIR/san/lsan"
    '';
    markerGrep = "ERROR: (Address|Leak)Sanitizer|runtime error:|SUMMARY: (Address|Undefined|Leak)Sanitizer";
  };

  thread-sanitizer = mkSanBuild {
    name = "thread-sanitizer";
    description = "ThreadSanitizer";
    useClang = true;
    configureArgs = [ "--enable-thread-sanitizer" ];
    runtimeEnv = ''
      export TSAN_OPTIONS="halt_on_error=0:exitcode=0:log_path=$TMPDIR/san/tsan:second_deadlock_stack=1"
    '';
    markerGrep = "WARNING: ThreadSanitizer|SUMMARY: ThreadSanitizer";
  };
}
