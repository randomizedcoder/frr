# nix/lib.nix
#
# Shared build context for the FRR flake. Built once in flake.nix and
# threaded (as `ctx`) into the build, dev shell, and analysis modules.
#
# Fields:
#   pkgs, lib          the flake's per-system inputs, passed through
#   packages           dependency / tool sets (nix/packages.nix)
#   version            parsed from AC_INIT in configure.ac
#   configureFlags     the shared ./configure flag list (mirrors FRR CI)
#   configureFrr       shell snippet: bootstrap + configure with extra flags
#   scrubStore         sed program stripping /nix/store/<hash>-<name>/
#   mkAnalysisDrv      base derivation for the autotools analysis builds
#
# Usage:
#   ctx = import ./nix/lib.nix { inherit pkgs lib; src = ./.; };

{
  pkgs,
  lib,
  src,
}:

let
  packages = import ./packages.nix { inherit pkgs; };

  # AC_INIT([frr], [10.9.0-dev], [...]) -> "10.9.0-dev"
  version =
    let
      lines = lib.splitString "\n" (builtins.readFile (src + "/configure.ac"));
      acInit = lib.findFirst (l: lib.hasPrefix "AC_INIT(" l) "" lines;
      m = builtins.match "AC_INIT[(][[]frr[]], [[]([^]]+)[]].*" acInit;
    in
    if m == null then "0.0.0" else builtins.head m;

  # Feature set used by every build. Mirrors the configure line FRR's CI
  # uses (docker/ubuntu-ci/Dockerfile) minus grpc/gcov, plus the nixpkgs
  # frr path/ownership flags. Daemons are all on by default.
  configureFlags = [
    "--enable-dev-build"
    "--enable-sharpd"
    "--enable-rpki"
    "--enable-snmp"
    "--enable-scripting"
    "--enable-multipath=256"
    "--enable-config-rollbacks"
    "--enable-bgp-bmp"
    "--disable-zeromq"
    "--disable-grpc"
    "--disable-doc"
    "--disable-silent-rules"
    "--enable-user=frr"
    "--enable-group=frr"
    "--enable-vty-group=frrvty"
    "--localstatedir=/var"
    "--sysconfdir=/etc/frr"
    "NETSNMP_CONFIG=${lib.getDev pkgs.net-snmp}/bin/net-snmp-config"
  ];

  # Bootstrap + configure in the current directory. `extra` is a list of
  # additional configure arguments (e.g. sanitizer switches, CC=clang).
  configureFrr = extra: ''
    patchShebangs .
    ./bootstrap.sh
    ./configure --prefix=/usr ${lib.escapeShellArgs (configureFlags ++ extra)}
  '';

  scrubStore = ''sed 's|/nix/store/[a-z0-9]\{32\}-[^/]*/||g' '';

  # Base derivation for the analysis builds: shared inputs, no install,
  # no fixup. Callers supply buildPhase / installPhase.
  mkAnalysisDrv =
    {
      name,
      extraNativeBuildInputs ? [ ],
      ...
    }@args:
    pkgs.stdenv.mkDerivation (
      {
        pname = "frr-analysis-${name}";
        inherit version src;
        nativeBuildInputs = packages.nativeBuildInputs ++ extraNativeBuildInputs;
        inherit (packages) buildInputs;
        dontConfigure = true;
        dontFixup = true;
        doCheck = false;
        enableParallelBuilding = true;
      }
      // (removeAttrs args [
        "name"
        "extraNativeBuildInputs"
      ])
    );
in
{
  inherit
    pkgs
    lib
    packages
    version
    configureFlags
    configureFrr
    scrubStore
    mkAnalysisDrv
    ;
}
