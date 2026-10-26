# nix/analysis/compile-db.nix
#
# Self-contained compilation database for the static analysers.
#
# FRR is autotools, so there is no CMake export: we configure and run a full
# `bear -- make` (the build also produces the clippy-generated *_clippy.c
# and yang headers the sources #include). The output is the configured,
# built source tree minus object files, with compile_commands.json rewritten
# from the sandbox path to $out so every 'file'/'directory'/-I resolves.
#
# The tree sits at $out root so triage's /nix/store/<hash>-<name>/ stripping
# yields repo-relative paths (bgpd/bgp_attr.c).

{ ctx, src }:

let
  inherit (ctx) pkgs mkAnalysisDrv configureFrr;
in
mkAnalysisDrv {
  name = "compile-db";
  inherit src;
  extraNativeBuildInputs = [
    pkgs.bear
    pkgs.jq
  ];

  buildPhase = ''
    runHook preBuild
    srcTop="$PWD"
    ${configureFrr [ ]}
    bear --output "$srcTop/compile_commands.json" -- make -j"$NIX_BUILD_CORES"
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    find . \( -name '*.o' -o -name '*.lo' -o -name '*.a' -o -name '*.la' \
      -o -name '*.so*' \) -delete
    find . -name .libs -type d -prune -exec rm -rf {} +
    mkdir -p "$out"
    cp -r . "$out/"
    # bear records the nix cc-wrapper; analysers want the real paths only.
    # Relocate to $out and make every "file" absolute (bear records them
    # relative to "directory"), so runners can filter on path prefixes.
    sed "s|$srcTop|$out|g" compile_commands.json \
      | jq 'map(.file = (if (.file | startswith("/")) then .file else .directory + "/" + .file end))' \
      > "$out/compile_commands.json"
    echo "compile_commands.json entries: $(jq length "$out/compile_commands.json")"
    runHook postInstall
  '';
}
