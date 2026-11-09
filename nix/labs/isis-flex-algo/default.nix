# nix/labs/isis-flex-algo/default.nix
#
# Three IS-IS routers in a triangle, all configured for Flex-Algo 128:
#
#   rt1  advertises a definition with priority 200 whose admin groups use
#        bit positions 1022 and 1023, so its FAD sub-TLV is 264 bytes and
#        cannot be encoded in a Router Capability TLV (8-bit length)
#   rt2  advertises a small definition with priority 100
#   rt3  takes part in Flex-Algo 128 without advertising a definition
#
# rt1's definition never reaches the wire, so every router must elect
# rt2's, and every router must still decode rt1's LSP and its Router
# Capability. FRR without the fix for FRRouting/frr#24057 lets rt1 elect
# its own unadvertised definition (and older code wraps the TLV length).
#
# FRR comes from the `frr-lab-src` flake input, so the same lab runs
# against any branch:
#
#   nix run .#test-isis-flex-algo                           # pinned input
#   nix run .#test-isis-flex-algo --override-input frr-lab-src \
#     'git+file:///path/to/frr?ref=pr/isis-router-cap-fad-too-large'

{
  microvmLib,
  frr,
}:

let
  # Node index -> priority and affinities of its Flex-Algo 128 definition.
  definitions = {
    rt1 = {
      priority = 200;
      affinities = [
        "exclude-any hi1023"
        "include-any hi1022"
      ];
    };
    rt2 = {
      priority = 100;
      affinities = [ "exclude-any red" ];
    };
  };

  node =
    name:
    { lab, lib, ... }:
    let
      definition = definitions.${name} or null;
      interfaces = lib.concatMapStrings (link: ''
        interface ${link.ifname}
         ip router isis 1
         isis network point-to-point
         isis hello-interval 1
         isis hello-multiplier 3
        !
      '') lab.links;
    in
    {
      frrLab = {
        package = frr;
        daemons.isisd = ''
          affinity-map red bit-position 0
          affinity-map hi1022 bit-position 1022
          affinity-map hi1023 bit-position 1023
          !
          interface lo
           ip router isis 1
           isis passive
          !
          ${interfaces}
          router isis 1
           net 49.0000.${lab.sysid}.00
           is-type level-1
           lsp-gen-interval 1
           segment-routing on
           segment-routing global-block 16000 23999
           segment-routing prefix ${lab.loopback}/32 index ${toString lab.index}
           flex-algo 128
            dataplane sr-mpls
          ${lib.optionalString (definition != null) (
            ''
              advertise-definition
              priority ${toString definition.priority}
            ''
            + lib.concatMapStrings (a: "  affinity ${a}\n") definition.affinities
          )}
        '';
      };
    };
in
microvmLib.mkLab {
  name = "isis-flex-algo";
  nodes = {
    rt1 = node "rt1";
    rt2 = node "rt2";
    rt3 = node "rt3";
  };
  links = [
    [
      "rt1"
      "rt2"
    ]
    [
      "rt2"
      "rt3"
    ]
    [
      "rt1"
      "rt3"
    ]
  ];
  test = ./test.py;
  extra = {
    algorithm = 128;
    oversized = "rt1";
    elected = "rt2";
  };
}
