# nix/devshell.nix
#
# `nix develop`: every build dependency, the analysis tools, and the
# frr-* helper commands (nix/shell-commands.nix) on PATH.

{ ctx, shellCommands }:

ctx.pkgs.mkShell {
  packages = ctx.packages.allPackages ++ shellCommands.all;

  # pkgs.clang's setup hook would otherwise make clang the default CC;
  # FRR's primary toolchain is gcc. Use CC=clang frr-configure to switch.
  shellHook = ''
    export CC=gcc CXX=g++
    export PS1="\[\e[1;32m\][frr-nix]\[\e[0m\] \w \$ "
    frr-help
  '';
}
