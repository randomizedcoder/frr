# nix/labs/ospf-te-as-ri/default.nix
#
# Two OSPF routers on one point-to-point link:
#
#   rt1  originates an ordinary AS-scope (type 11) Router Information LSA
#        ("router-info as", RFC 7770) and does not run MPLS-TE
#   rt2  runs "mpls-te on", so every LSA it installs reaches the TED code
#
# FRR without the TED NULL-vertex fix crashes rt2's ospfd as soon as it
# installs rt1's RI LSA. With the fix, rt2 must stay up (same PID, no
# restart), put rt1 in its TED, and keep processing rt1's LSAs while rt1
# flushes and re-originates the RI LSA.
#
#   nix run .#test-ospf-te-as-ri                           # pinned input
#   nix run .#test-ospf-te-as-ri --override-input frr-lab-src \
#     'git+file:///path/to/frr?ref=rebased/ospf-te-null-vertex-v2'

{
  microvmLib,
  frr,
}:

let
  # Per-router "router ospf" lines
  roles = {
    rt1 = " router-info as\n";
    rt2 = " mpls-te on\n mpls-te router-address 10.0.0.2\n";
  };

  node =
    name:
    { lab, lib, ... }:
    let
      interfaces = lib.concatMapStrings (link: ''
        interface ${link.ifname}
         ip ospf area 0
         ip ospf network point-to-point
         ip ospf hello-interval 1
         ip ospf dead-interval 3
        !
      '') lab.links;
    in
    {
      frrLab = {
        package = frr;
        daemons.ospfd = ''
          interface lo
           ip ospf area 0
           ip ospf passive
          !
          ${interfaces}
          router ospf
           ospf router-id ${lab.loopback}
           capability opaque
          ${roles.${name}}
        '';
      };
    };
in
microvmLib.mkLab {
  name = "ospf-te-as-ri";
  nodes = {
    rt1 = node "rt1";
    rt2 = node "rt2";
  };
  links = [
    [
      "rt1"
      "rt2"
    ]
  ];
  test = ./test.py;
  extra = {
    sender = "rt1";
    receiver = "rt2";
  };
}
