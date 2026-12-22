# nix/packages.nix
#
# Dependency and tool sets for the FRR flake. The build/runtime lists mirror
# nixpkgs' own frr derivation (pkgs/by-name/fr/frr/package.nix), which tracks
# the same libyang (3.x) that FRR's CI builds against
# (docker/ubuntu-ci/Dockerfile).
#
# Fields:
#   nativeBuildInputs   tools needed to bootstrap + build (autotools, clippy's python)
#   buildInputs         libraries FRR links against
#   checkInputs         extra tools for `make check` (pytest)
#   analysisTools       static/dynamic analysers used by nix/analysis
#   devTools            interactive extras for the dev shell
#   allPackages         everything, for the dev shell

{ pkgs }:

let
  # semgrep is a Python application: listing it directly would propagate
  # its interpreter's headers into the shell's cflags next to python3's,
  # and configure's Python dev check fails on the mix. Expose its bins only.
  semgrepBin = pkgs.runCommand "semgrep-bin" { } ''
    mkdir -p $out/bin
    ln -s ${pkgs.semgrep}/bin/* $out/bin/
  '';
in
rec {
  nativeBuildInputs = with pkgs; [
    autoconf
    automake
    libtool
    bison
    flex
    perl
    pkg-config
    protobufc
    texinfo
    python3
  ];

  buildInputs = with pkgs; [
    c-ares
    json_c
    libunwind
    libyang
    openssl
    pam
    pcre2
    protobufc
    python3
    readline
    rtrlib
    sqlite
    libcap
    net-snmp
    elfutils
    lua5_3
  ];

  checkInputs = with pkgs; [
    python3.pkgs.pytest
    net-tools
  ];

  analysisTools = with pkgs; [
    clang
    clang-tools
    clang-analyzer
    cppcheck
    flawfinder
    semgrepBin
    coccinelle
    bear
    valgrind
  ];

  devTools = with pkgs; [
    gdb
    strace
    ltrace
    include-what-you-use
    shellcheck
    jq
    git
    nixfmt
    deadnix
    statix
  ];

  allPackages = nativeBuildInputs ++ buildInputs ++ checkInputs ++ analysisTools ++ devTools;
}
