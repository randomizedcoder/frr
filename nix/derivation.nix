# nix/derivation.nix
#
# Hermetic FRR build from the working tree.
#
# Arguments:
#   ctx                  shared context (nix/lib.nix)
#   src                  source tree (the flake root)
#   sanitizers           subset of [ "address" "undefined" "thread" "memory" ];
#                        each maps to FRR's own --enable-<x>-sanitizer switch
#                        (configure.ac SAN_FLAGS)
#   stdenv               override to build with clang (pkgs.clangStdenv)
#   doCheck              run `make check` (unit tests via tests/runtests.py)
#   extraConfigureFlags  appended to the shared flag list
#
# Usage:
#   nix build .#frr && ./result/sbin/bgpd --version

{
  ctx,
  src,
  sanitizers ? [ ],
  stdenv ? ctx.pkgs.stdenv,
  doCheck ? true,
  extraConfigureFlags ? [ ],
  pnameSuffix ? "",
}:

let
  inherit (ctx) lib packages;
in
stdenv.mkDerivation {
  pname = "frr${pnameSuffix}";
  inherit (ctx) version;
  inherit src doCheck;

  inherit (packages) nativeBuildInputs buildInputs;
  nativeCheckInputs = packages.checkInputs;

  configureFlags =
    ctx.configureFlags ++ map (s: "--enable-${s}-sanitizer") sanitizers ++ extraConfigureFlags;

  preConfigure = ''
    patchShebangs .
    ./bootstrap.sh
  '';

  # clippy (FRR's build-time code generator) is built with the same CFLAGS,
  # so under ASan its exit-time leak report would fail the build.
  env = lib.optionalAttrs (sanitizers != [ ]) {
    ASAN_OPTIONS = "detect_leaks=0";
  };

  # Install under $out instead of the /etc and /var compiled-in paths.
  installFlags = [
    "sysconfdir=${placeholder "out"}/etc/frr"
    "localstatedir=${placeholder "out"}/var"
  ];

  enableParallelBuilding = true;
  # ASan/TSan builds are -fPIE -pie; keep hardening from fighting them.
  hardeningDisable = lib.optionals (sanitizers != [ ]) [ "fortify" ];

  meta = {
    description = "FRRouting routing protocol suite (built from this tree)";
    homepage = "https://frrouting.org/";
    license = with lib.licenses; [
      gpl2Plus
      lgpl21Plus
    ];
    platforms = lib.platforms.linux;
  };
}
