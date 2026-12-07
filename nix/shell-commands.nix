# nix/shell-commands.nix
#
# Dev-shell helper commands, written as writeShellApplication packages
# (shellcheck'd at build time) rather than shellHook functions. They are put
# on PATH by nix/devshell.nix and also exposed as flake packages.
#
#   frr-configure   ./bootstrap.sh + ./configure with the flake's flag set
#   frr-build       make -j$(nproc) (configures first if needed)
#   frr-check       make check (unit tests)
#   frr-compdb      bear -- make, for clangd / clang-tidy
#   frr-format      clang-format the lines changed since a base (default master)
#   frr-help        list commands and flake targets

{ ctx }:

let
  inherit (ctx) pkgs lib;

  configureLine = lib.escapeShellArgs ctx.configureFlags;

  frr-configure = pkgs.writeShellApplication {
    name = "frr-configure";
    text = ''
      top=$(git rev-parse --show-toplevel)
      cd "$top"
      ./bootstrap.sh
      ./configure --prefix=/usr ${configureLine} "$@"
    '';
  };

  frr-build = pkgs.writeShellApplication {
    name = "frr-build";
    runtimeInputs = [ frr-configure ];
    text = ''
      top=$(git rev-parse --show-toplevel)
      cd "$top"
      [ -f Makefile ] || frr-configure
      make -j"$(nproc)" "$@"
    '';
  };

  frr-check = pkgs.writeShellApplication {
    name = "frr-check";
    runtimeInputs = [ frr-build ];
    text = ''
      top=$(git rev-parse --show-toplevel)
      cd "$top"
      frr-build
      make -j"$(nproc)" check "$@"
    '';
  };

  frr-compdb = pkgs.writeShellApplication {
    name = "frr-compdb";
    runtimeInputs = [
      frr-configure
      pkgs.bear
    ];
    text = ''
      top=$(git rev-parse --show-toplevel)
      cd "$top"
      [ -f Makefile ] || frr-configure
      bear -- make -j"$(nproc)" "$@"
    '';
  };

  # clang-format only the lines changed since <base> (default master) -- the
  # same scope frrbot reviews -- using the tree's .clang-format. Mirrors FRR's
  # tools/git-reindent-branch.py. `frr-format --check` prints the diff without
  # touching files (nonzero exit if anything is unformatted). clang-format is
  # unpinned in FRR (tools/indent.py uses PATH); this ships the clang-tools
  # from the flake's nixpkgs, which can differ from frrbot's -- treat its
  # output as advisory, not authoritative.
  frr-format = pkgs.writeShellApplication {
    name = "frr-format";
    runtimeInputs = [
      pkgs.clang-tools
      pkgs.git
    ];
    text = ''
      top=$(git rev-parse --show-toplevel)
      cd "$top"
      check=0
      if [ "''${1:-}" = "--check" ] || [ "''${1:-}" = "--diff" ]; then
        check=1
        shift
      fi
      base=''${1:-master}
      if [ "$check" = 1 ]; then
        git clang-format --style=file --diff --extensions c,h,cpp,cc "$base"
      else
        git clang-format --style=file --extensions c,h,cpp,cc "$base"
      fi
    '';
  };

  frr-help = pkgs.writeShellApplication {
    name = "frr-help";
    text = ''
      cat <<'HELP'
      FRR dev shell (flake version ${ctx.version})

      Shell commands:
        frr-configure [args]   bootstrap + configure (flake flag set, extra args appended)
        frr-build [targets]    make -j$(nproc)
        frr-check              make check (unit tests)
        frr-compdb             bear -- make  -> compile_commands.json
        frr-format [--check] [base]  clang-format changed lines (vs master)

      Flake targets:
        nix build .#frr                       daemons + vtysh (runs make check)
        nix build .#analysis-quick            clang-tidy + cppcheck
        nix build .#analysis-standard         + flawfinder, scan-build, gcc warnings, coccinelle
        nix build .#analysis-deep             + gcc -fanalyzer, semgrep
        nix build .#analysis-<tool>           one tool (see nix/README.md)
        nix build .#analysis-sanitizers       ASan+UBSan make check
        nix build .#analysis-tsan             TSan make check
        nix build .#analysis-valgrind         make check under valgrind
        nix build .#fuzz                      libFuzzer harnesses; ./result/bin/run-fuzzers
        nix build .#fuzz-run                  bounded fuzz run in the sandbox
        nix flake check                       nix lint + build + fuzz replay
      HELP
    '';
  };
in
{
  packages = {
    inherit
      frr-configure
      frr-build
      frr-check
      frr-compdb
      frr-format
      frr-help
      ;
  };
  all = [
    frr-configure
    frr-build
    frr-check
    frr-compdb
    frr-format
    frr-help
  ];
}
