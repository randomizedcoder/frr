# nix/microvm/frr.nix
#
# NixOS module running FRR daemons from an arbitrary FRR build (this
# checkout, a PR branch, a sanitizer build). Each daemon gets its own
# config file; mgmtd and zebra always run, and zebra takes its router-id
# and addresses from the kernel (configured by systemd-networkd), so lab
# configs only need the protocol daemons.
#
#   frrLab = {
#     package = frr;
#     daemons.isisd = ''
#       router isis 1
#        net 49.0000.0000.0000.0001.00
#     '';
#   };
#
# Sanitizer reports (ASan/UBSan builds) go to /var/lib/frr-san/<daemon>.*.

{
  config,
  lib,
  utils,
  ...
}:

let
  cfg = config.frrLab;
  sanDir = "/var/lib/frr-san";
  daemons = [
    "mgmtd"
    "zebra"
  ]
  ++ lib.attrNames cfg.daemons;
  configOf = d: cfg.daemons.${d} or "";
  mkService = d: {
    name = "frr-${d}";
    value = {
      wantedBy = [ "multi-user.target" ];
      after = [
        "network-online.target"
      ]
      ++ lib.optional (d != "mgmtd") "frr-mgmtd.service"
      ++ lib.optional (d != "mgmtd" && d != "zebra") "frr-zebra.service";
      wants = [ "network-online.target" ];
      requires = lib.optional (d != "mgmtd") "frr-mgmtd.service";
      environment = {
        ASAN_OPTIONS = "log_path=${sanDir}/${d}:detect_leaks=0";
        UBSAN_OPTIONS = "log_path=${sanDir}/${d}:print_stacktrace=1";
      };
      serviceConfig = {
        ExecStart = lib.concatStringsSep " " (
          [
            "${cfg.package}/sbin/${d}"
            "-f /etc/frr/${d}.conf"
            "-i /run/frr/${d}.pid"
            "-z /run/frr/zserv.api"
            "--vty_socket /run/frr"
            "-P 0"
            "--log stdout"
          ]
          ++ map utils.escapeSystemdExecArg (cfg.extraArgs.${d} or [ ])
        );
        Restart = "no";
      };
    };
  };
in
{
  options.frrLab = {
    package = lib.mkOption {
      type = lib.types.nullOr lib.types.package;
      default = null;
      description = "FRR build whose daemons run in this guest (null: no FRR).";
    };
    daemons = lib.mkOption {
      type = lib.types.attrsOf lib.types.lines;
      default = { };
      description = "Protocol daemons to run, each with its config file contents.";
    };
    extraArgs = lib.mkOption {
      type = lib.types.attrsOf (lib.types.listOf lib.types.str);
      default = { };
      description = "Additional command-line arguments for each FRR daemon.";
    };
  };

  config = lib.mkIf (cfg.package != null) {
    environment = {
      systemPackages = [ cfg.package ];
      etc =
        lib.listToAttrs (
          map (d: {
            name = "frr/${d}.conf";
            value.text = ''
              hostname ${config.networking.hostName}
              log stdout
              ${configOf d}
            '';
          }) daemons
        )
        // {
          "frr/vtysh.conf".text = "";
          "frr/frr.conf".text = "";
        };
    };
    users = {
      groups.frr = { };
      groups.frrvty = { };
      users.frr = {
        isSystemUser = true;
        group = "frr";
        extraGroups = [ "frrvty" ];
      };
    };
    systemd = {
      tmpfiles.rules = [
        "d /run/frr 0775 frr frr -"
        "d ${sanDir} 0777 root root -"
      ];
      services = lib.listToAttrs (map mkService daemons);
    };
  };
}
