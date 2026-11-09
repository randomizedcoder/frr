{
  pkgs,
  lib,
  topology,
  gobgp,
  gobgpd,
}:
let
  configuration = (pkgs.formats.toml { }).generate "gobgpd.toml" {
    global.config = {
      as = topology.gobgp.asn;
      router-id = topology.gobgp.address;
      port = 179;
      local-address-list = [ topology.gobgp.address ];
    };
    neighbors = [
      {
        config = {
          neighbor-address = topology.frr.address;
          peer-as = topology.frr.asn;
        };
        transport.config.local-address = topology.gobgp.address;
        timers.config = {
          connect-retry = 1;
          hold-time = 9;
          keepalive-interval = 3;
        };
        afi-safis = [ { config.afi-safi-name = "ipv4-unicast"; } ];
      }
    ];
  };
  inject = pkgs.writeShellApplication {
    name = "bgp-inject";
    runtimeInputs = [
      gobgp
      pkgs.coreutils
    ];
    text = ''
      ready=0
      for ((attempt=0; attempt<60; attempt++)); do
        if gobgp global >/dev/null 2>&1; then
          ready=1
          break
        fi
        sleep 1
      done
      if [ "$ready" -ne 1 ]; then
        echo 'GoBGP API did not become ready' >&2
        exit 1
      fi
      ${lib.concatMapStringsSep "\n" (route: ''
        gobgp global rib add ${route.prefix} nexthop ${topology.gobgp.address} lb ${toString topology.gobgp.asn} ${toString route.bytesPerSecond}
      '') topology.routes}
    '';
  };
in
{
  environment.systemPackages = [
    gobgp
    gobgpd
  ];
  environment.etc."gobgpd.toml".source = configuration;
  systemd.services.gobgpd = {
    wantedBy = [ "multi-user.target" ];
    wants = [
      "network-online.target"
      "bgp-inject.service"
    ];
    after = [ "network-online.target" ];
    serviceConfig = {
      ExecStart = "${gobgpd}/bin/gobgpd -f ${configuration} --api-hosts=127.0.0.1:50051 --pprof-disable";
      DynamicUser = true;
      AmbientCapabilities = [ "CAP_NET_BIND_SERVICE" ];
      Restart = "on-failure";
    };
  };
  systemd.services.bgp-inject = {
    after = [ "gobgpd.service" ];
    partOf = [ "gobgpd.service" ];
    bindsTo = [ "gobgpd.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${inject}/bin/bgp-inject";
    };
  };
}
