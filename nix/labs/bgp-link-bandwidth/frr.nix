{
  pkgs,
  lib,
  frr,
  topology,
}:
let
  zebraConfig = pkgs.writeText "zebra.conf" ''
    hostname frr
    log stdout
  '';
  bgpConfig = pkgs.writeText "bgpd.conf" ''
    hostname frr
    log stdout
    ${lib.concatMapStringsSep "\n" (
      route: "ip prefix-list FROM-GOBGP permit ${route.prefix}"
    ) topology.routes}
    route-map FROM-GOBGP permit 10
     match ip address prefix-list FROM-GOBGP
    route-map TO-GOBGP deny 10
    router bgp ${toString topology.frr.asn}
     bgp router-id ${topology.frr.address}
     no bgp default ipv4-unicast
     neighbor ${topology.gobgp.address} remote-as ${toString topology.gobgp.asn}
     neighbor ${topology.gobgp.address} update-source ${topology.frr.address}
     timers bgp 3 9
     address-family ipv4 unicast
      neighbor ${topology.gobgp.address} activate
      neighbor ${topology.gobgp.address} route-map FROM-GOBGP in
      neighbor ${topology.gobgp.address} route-map TO-GOBGP out
     exit-address-family
  '';
in
{
  environment = {
    systemPackages = [ frr ];
    etc = {
      "frr/zebra.conf".source = zebraConfig;
      "frr/bgpd.conf".source = bgpConfig;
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
    tmpfiles.rules = [ "d /run/frr 0775 frr frr -" ];
    services.zebra = {
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      serviceConfig = {
        ExecStart = "${frr}/sbin/zebra -f /etc/frr/zebra.conf -i /run/frr/zebra.pid -z /run/frr/zserv.api --vty_socket /run/frr -P 0 --log stdout";
        Restart = "on-failure";
      };
    };
    services.bgpd = {
      wantedBy = [ "multi-user.target" ];
      after = [ "zebra.service" ];
      requires = [ "zebra.service" ];
      serviceConfig = {
        ExecStart = "${frr}/sbin/bgpd -f /etc/frr/bgpd.conf -i /run/frr/bgpd.pid -z /run/frr/zserv.api --vty_socket /run/frr -l ${topology.frr.address} -P 0 --log stdout";
        Restart = "on-failure";
      };
    };
  };
}
