# nix/analysis/fuzz.nix
#
# libFuzzer harnesses for FRR's wire-format and string parsers. Targets:
#   fuzzers      one clang build of FRR (libFuzzer + ASan + UBSan
#                instrumentation), the fuzz_* binaries, plain-main replay_*
#                binaries, seed corpora and a run-fuzzers wrapper
#   fuzz-run     run every harness for runSeconds in the sandbox; saves
#                crash inputs and symbolized reproductions (always exits 0:
#                the crashes are the deliverable, not a build failure)
#   fuzz-replay  flake check: replay the seed corpora through replay_*, so
#                harnesses that stop building or crash on seeds fail CI
#
# Harness sources, the corpus generators and fuzz.mk live in ./fuzz; see
# ./fuzz/README.md for what each harness covers.

{ ctx, src }:

let
  inherit (ctx) pkgs lib version;

  stdenv = pkgs.clangStdenv;
  harnessSrc = ./fuzz;
  symbolizer = "${lib.getBin pkgs.llvm}/bin/llvm-symbolizer";

  harnesses = [
    "bgp_attr"
    "bgp_open"
    "bgp_packet"
    "isis_tlvs"
    "zapi"
    "prefix"
    "vrrp"
  ];

  # Largest useful input per harness (BGP extended messages go to 64k).
  maxLen = {
    bgp_packet = 65536;
    bgp_attr = 65536;
    bgp_open = 4096;
    isis_tlvs = 1500;
    zapi = 16384;
    prefix = 512;
    vrrp = 1500;
  };

  # -fno-sanitize=function: FRR passes callbacks through generic
  # void (*)(void *) pointers everywhere (list/hash/graph del hooks); the
  # check fires on every call and would drown real findings.
  # -fno-sanitize=null,object-size: the typesafe containers
  # (DECLARE_RBTREE/HASH/...) take member addresses through NULL item
  # pointers on empty heads (lib/xref.h, lib/event.c, lib/routemap.c at
  # init); clang reports that under both checks. A real NULL dereference
  # still faults (ASan SEGV) and ASan covers out-of-bounds access.
  sanCflags = "-fsanitize=fuzzer-no-link,address,undefined -fno-sanitize=function,null,object-size -fno-omit-frame-pointer -g -O1";

  # Only the libraries the harnesses link are needed; modules that need
  # --enable-shared-only features are turned off.
  fuzzConfigureFlags = [
    "--enable-shared"
    "--enable-static"
    "--enable-static-bin"
    "--disable-rpki"
    "--disable-snmp"
    "--disable-scripting"
    "--disable-fpm"
    "--disable-doc"
    "CFLAGS=${sanCflags}"
    "LDFLAGS=-fsanitize=address,undefined -fno-sanitize=function,null,object-size"
  ];

  runFuzzers = pkgs.writeShellApplication {
    name = "run-fuzzers";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.findutils
      pkgs.gnugrep
      pkgs.gnused
    ];
    # Keep going when a harness crashes; the caller reads the workdir.
    bashOptions = [ "nounset" ];
    text = ''
      # Env:
      #   FUZZ_TIME       seconds per harness (default 60)
      #   FUZZ_WORKDIR    output dir (default: mktemp -d)
      #   FUZZ_FORK       libFuzzer -fork jobs per harness (default 1); with
      #                   -fork, crashes are recorded and fuzzing continues
      #   FUZZ_HARNESSES  space-separated subset (default: all)
      #   FUZZ_PARALLEL   1 = run harnesses concurrently (default 1)
      root="$(cd "$(dirname "$0")/.." && pwd)"
      time="''${FUZZ_TIME:-60}"
      workdir="''${FUZZ_WORKDIR:-$(mktemp -d)}"
      fork="''${FUZZ_FORK:-1}"
      parallel="''${FUZZ_PARALLEL:-1}"
      harnesses="''${FUZZ_HARNESSES:-${lib.concatStringsSep " " harnesses}}"

      export ASAN_SYMBOLIZER_PATH="${symbolizer}"
      export UBSAN_SYMBOLIZER_PATH="${symbolizer}"
      export ASAN_OPTIONS="abort_on_error=1:detect_leaks=0:symbolize=1:allocator_may_return_null=1"
      export UBSAN_OPTIONS="halt_on_error=1:abort_on_error=1:print_stacktrace=1:symbolize=1"

      max_len() {
        case "$1" in
      ${
        lib.concatStrings (lib.mapAttrsToList (n: v: "    ${n}) echo ${toString v} ;;\n") maxLen)
      }    *) echo 4096 ;;
        esac
      }

      run_one() {
        local name="$1" dir="$workdir/$1"
        mkdir -p "$dir/corpus" "$dir/crashes"
        cp -n "$root/share/frr-fuzz/seeds/$name"/* "$dir/corpus/" 2>/dev/null || true
        (cd "$dir" && "$root/bin/fuzz_$name" \
          -max_total_time="$time" \
          -max_len="$(max_len "$name")" \
          -rss_limit_mb=0 \
          -timeout=25 \
          -fork="$fork" \
          -ignore_crashes=1 -ignore_timeouts=1 -ignore_ooms=1 \
          -artifact_prefix="$dir/crashes/" \
          -print_final_stats=1 \
          "$dir/corpus" > "$dir/fuzz.log" 2>&1) || true
      }

      echo "Fuzzing for ''${time}s each (fork=$fork); workdir=$workdir"
      for name in $harnesses; do
        if [ "$parallel" = 1 ]; then
          run_one "$name" &
        else
          run_one "$name"
        fi
      done
      wait

      # Symbolized reproduction of every saved input, then a summary.
      summary="$workdir/summary.txt"
      printf '%-12s %8s %8s %10s %s\n' harness corpus crashes execs cov > "$summary"
      for name in $harnesses; do
        dir="$workdir/$name"
        mkdir -p "$dir/repro"
        for c in "$dir"/crashes/*; do
          [ -f "$c" ] || continue
          "$root/bin/fuzz_$name" -runs=1 "$c" > "$dir/repro/$(basename "$c").txt" 2>&1 || true
        done
        crashes=$(find "$dir/crashes" -type f | wc -l)
        corpus=$(find "$dir/corpus" -type f | wc -l)
        # -fork mode: progress lines are "#<total execs>: cov: ..."; no stat:: lines.
        execs=$(grep -aoE '^#[0-9]+: cov:' "$dir/fuzz.log" | tail -1 | tr -dc '0-9' || true)
        cov=$(grep -aoE 'cov: [0-9]+' "$dir/fuzz.log" | tail -1 | sed 's/cov: //' || true)
        printf '%-12s %8s %8s %10s %s\n' "$name" "$corpus" "$crashes" "''${execs:-0}" "''${cov:-?}" >> "$summary"
      done
      cat "$summary"
      echo "$workdir"
    '';
  };

  # Stage 1: FRR built with fuzzer instrumentation. The output is the built
  # tree (archives, libtool files, generated headers, Makefile) minus object
  # files, so harness edits only re-run stage 2.
  frrFuzzBuild = stdenv.mkDerivation {
    pname = "frr-fuzz-build";
    inherit version src;

    nativeBuildInputs = ctx.packages.nativeBuildInputs;
    buildInputs = ctx.packages.buildInputs;

    # clippy (built with the same CFLAGS) runs during the build.
    env.ASAN_OPTIONS = "detect_leaks=0";
    env.UBSAN_OPTIONS = "halt_on_error=0";
    hardeningDisable = [
      "fortify"
      "fortify3"
    ];
    enableParallelBuilding = true;

    configurePhase = ''
      runHook preConfigure
      ${ctx.configureFrr fuzzConfigureFlags}
      runHook postConfigure
    '';

    buildPhase = ''
      runHook preBuild
      make -j"$NIX_BUILD_CORES" lib/libfrr.la bgpd/libbgp.a \
        bgpd/rfp-example/librfp/librfp.a isisd/libisis.a
      runHook postBuild
    '';

    installPhase = ''
      find . \( -name '*.o' -o -name '*.lo' \) -delete
      mkdir -p $out
      cp -a . $out/
    '';

    dontFixup = true;
    doCheck = false;
  };

  # Stage 2: compile + link the harnesses against the stage-1 tree.
  fuzzers = stdenv.mkDerivation {
    pname = "frr-fuzzers";
    inherit version;
    dontUnpack = true;
    dontConfigure = true;

    nativeBuildInputs = ctx.packages.nativeBuildInputs;
    buildInputs = ctx.packages.buildInputs;
    hardeningDisable = [
      "fortify"
      "fortify3"
    ];
    enableParallelBuilding = true;

    buildPhase = ''
      runHook preBuild
      # cp -a keeps the store's uniform mtimes, so make sees nothing stale
      # in the FRR tree and only builds the fuzz targets.
      cp -a ${frrFuzzBuild} tree
      chmod -R u+w tree
      cd tree
      make -j"$NIX_BUILD_CORES" -f Makefile -f ${harnessSrc}/fuzz.mk \
        FUZZ_SRC=${harnessSrc} FUZZ_OUT=fuzz-out fuzz-all
      mkdir -p fuzz-out/seeds
      python3 ${harnessSrc}/gen_seeds.py fuzz-out/seeds
      python3 ${harnessSrc}/isis_seeds.py \
        tests/isisd/test_fuzz_isis_tlv_tests.h.gz fuzz-out/seeds/fuzz_isis_tlvs
      runHook postBuild
    '';

    installPhase = ''
      runHook preInstall
      mkdir -p $out/bin $out/share/frr-fuzz/seeds
      for h in ${lib.concatStringsSep " " harnesses}; do
        install -m755 fuzz-out/bin/fuzz_$h $out/bin/
        install -m755 fuzz-out/bin/replay_$h $out/bin/
        cp -r fuzz-out/seeds/fuzz_$h $out/share/frr-fuzz/seeds/$h
      done
      install -m755 ${lib.getExe runFuzzers} $out/bin/run-fuzzers
      cp ${harnessSrc}/README.md $out/share/frr-fuzz/
      runHook postInstall
    '';

    dontFixup = true;
    doCheck = false;
  };

  runSeconds = 20;

  fuzz-run = pkgs.stdenv.mkDerivation {
    pname = "frr-fuzz-run";
    inherit version;
    dontUnpack = true;
    dontConfigure = true;

    buildPhase = ''
      runHook preBuild
      export FUZZ_TIME=${toString runSeconds} FUZZ_WORKDIR=$PWD/work FUZZ_PARALLEL=1
      ${fuzzers}/bin/run-fuzzers
      runHook postBuild
    '';

    installPhase = ''
      mkdir -p $out
      cp work/summary.txt $out/
      for d in work/*/; do
        name=$(basename "$d")
        mkdir -p $out/$name
        cp "$d"/fuzz.log $out/$name/
        cp -r "$d"/crashes "$d"/repro $out/$name/ 2>/dev/null || true
      done
      awk 'NR>1 {s+=$3} END {print s+0}' work/summary.txt > $out/count.txt
    '';
  };

  fuzz-replay = pkgs.runCommand "frr-fuzz-replay-${version}" { } ''
    export ASAN_OPTIONS="detect_leaks=0:symbolize=1"
    export ASAN_SYMBOLIZER_PATH="${symbolizer}"
    export UBSAN_OPTIONS="print_stacktrace=1"
    for h in ${lib.concatStringsSep " " harnesses}; do
      echo "=== replay_$h ==="
      ${fuzzers}/bin/replay_$h ${fuzzers}/share/frr-fuzz/seeds/$h
    done
    touch $out
  '';
in
{
  inherit
    frrFuzzBuild
    fuzzers
    fuzz-run
    fuzz-replay
    ;
}
