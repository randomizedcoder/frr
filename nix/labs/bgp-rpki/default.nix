# nix/labs/bgp-rpki/default.nix
#
# One BGP router and one RPKI cache on a point-to-point link:
#
#   rt1    runs bgpd with the rpki module and one "rpki cache tcp" entry
#          pointing at the cache's link address
#   cache  runs stayrtr, an RTR server, over a static set of VRPs
#
# bgpd opens the RTR session through rpki_create_socket(), the rtrlib
# socket callback: VRF lookup, resolver, socket, connect. The test checks
# the session comes up, every VRP reaches bgpd's prefix table and bgpd
# logged no socket error: the TCP path of rpki_create_socket() end to end,
# as a regression check for changes to that function.
#
#   nix run .#test-bgp-rpki                           # pinned input
#   nix run .#test-bgp-rpki --override-input frr-lab-src \
#     'git+file:///path/to/frr?ref=pr/bgp-rpki-host-port'

{
  microvmLib,
  frr,
}:

let
  rtrPort = 8282;

  # Validated ROA payloads the cache serves (stayrtr JSON format).
  vrps = [
    {
      prefix = "192.0.2.0/24";
      maxLength = 24;
      asn = 65001;
    }
    {
      prefix = "198.51.100.0/24";
      maxLength = 26;
      asn = 65002;
    }
    {
      prefix = "2001:db8::/32";
      maxLength = 48;
      asn = 65001;
    }
  ];

  router =
    { lab, lib, ... }:
    let
      cacheAddress = (lib.head lab.links).peerAddress;
    in
    {
      frrLab = {
        package = frr;
        extraArgs.bgpd = [
          "-M"
          "rpki"
        ];
        daemons.bgpd = ''
          debug rpki
          !
          rpki
           rpki cache tcp ${cacheAddress} ${toString rtrPort} preference 1
          exit
          !
          router bgp 65000
           bgp router-id ${lab.loopback}
           no bgp ebgp-requires-policy
          exit
        '';
      };
    };

  cache =
    { pkgs, lib, ... }:
    {
      environment = {
        systemPackages = [ pkgs.stayrtr ];
        etc."stayrtr/vrps.json".text = builtins.toJSON {
          metadata = {
            counts = builtins.length vrps;
          };
          roas = map (v: v // { ta = "lab"; }) vrps;
        };
      };
      systemd.services.stayrtr = {
        wantedBy = [ "multi-user.target" ];
        after = [ "network-online.target" ];
        wants = [ "network-online.target" ];
        serviceConfig = {
          ExecStart = lib.concatStringsSep " " [
            "${pkgs.stayrtr}/bin/stayrtr"
            "-cache /etc/stayrtr/vrps.json"
            "-checktime=false"
            "-bind :${toString rtrPort}"
            "-metrics.addr 127.0.0.1:9847"
          ];
          Restart = "on-failure";
        };
      };
    };
in
microvmLib.mkLab {
  name = "bgp-rpki";
  nodes = {
    rt1 = router;
    inherit cache;
  };
  links = [
    [
      "rt1"
      "cache"
    ]
  ];
  test = ./test.py;
  extra = {
    router = "rt1";
    cache = "cache";
    inherit vrps rtrPort;
  };
}
