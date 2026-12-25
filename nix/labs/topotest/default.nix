# nix/labs/topotest/default.nix
#
# Runs one FRR topotest as root inside a single microVM, for hosts where
# the topotests cannot run directly (they need root and network
# namespaces). FRR and the test both come from the `frr-lab-src` flake
# input, so the same lab gives a red/green pair:
#
#   nix run .#test-topotest-isis-flex-algo-fad-size --override-input \
#     frr-lab-src 'git+file:///path/to/frr?ref=my-branch'

{
  pkgs,
  microvmLib,
  frr,
  src,
  topotest,
}:

let
  # Only what one test needs, with the daemon path pointing at this build.
  tree = pkgs.runCommand "topotest-${topotest}" { } ''
    mkdir -p $out
    cd ${src}/tests/topotests
    cp -r lib munet conftest.py pytest.ini ${topotest} $out/
    chmod -R u+w $out
    sed -i 's|^#frrdir = .*|frrdir = ${frr}/sbin|' $out/pytest.ini
  '';

  python = pkgs.python3.withPackages (ps: [
    ps.pytest
    ps.pytest-asyncio
    ps.psutil
    ps.scapy
  ]);
in
microvmLib.mkLab {
  name = "topotest-${builtins.replaceStrings [ "_" ] [ "-" ] topotest}";
  mem = 2048;
  nodes.host = { config, ... }: {
    environment.systemPackages = [
      frr
      python
      pkgs.util-linux
      pkgs.procps
      pkgs.gnugrep
      pkgs.gnused
      pkgs.coreutils
      pkgs.which
      pkgs.gdb
    ];
    users = {
      groups.frr = { };
      groups.frrvty = { };
      users.frr = {
        isSystemUser = true;
        group = "frr";
        extraGroups = [ "frrvty" ];
      };
    };
    # The topotest framework runs tools by absolute path (/bin/bash,
    # /usr/bin/nsenter, ...), so link the system profile into those places.
    system.activationScripts.fhsBin = ''
      mkdir -p /bin /sbin /usr/bin /usr/sbin
      for dir in /bin /sbin /usr/bin /usr/sbin; do
        ln -s -t "$dir" ${config.system.path}/bin/* 2>/dev/null || true
      done
    '';
    # munet bind-mounts over /etc/hosts, so it must be a regular file.
    environment.etc.hosts.mode = "0644";
    systemd.tmpfiles.rules = [
      "d /etc/frr 0775 frr frr -"
      "d /run/frr 0775 frr frr -"
      "d /var/log/frr 0775 frr frr -"
    ];
  };
  links = [ ];
  test = ./test.py;
  extra = {
    inherit topotest;
    tree = "${tree}";
  };
}
