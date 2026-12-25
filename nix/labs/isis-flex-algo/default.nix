# nix/labs/isis-flex-algo/default.nix
#
# Three IS-IS routers in a triangle, all configured for Flex-Algo 128:
#
#   rt1  advertises a definition with priority 200 and two affinities on
#        low bit positions, which fits; the test then renumbers both
#        affinity-maps to 1023 and 1022, so the FAD sub-TLV would be 264
#        bytes and cannot be encoded in a Router Capability TLV (8-bit
#        length)
#   rt2  advertises a small definition with priority 100
#   rt3  takes part in Flex-Algo 128 without advertising a definition
#
# Before the renumber every router elects rt1's definition. Afterwards rt1
# must leave its definition out of the advertisement, so every router elects
# rt2's and still decodes rt1's LSP and its Router Capability.
#
# Then forwarding: with rt1's maps restored and rt2's definition removed,
# rt1 is the only source. Renumbering again leaves no definition, so every
# router must stop taking part and withdraw its Flex-Algo 128 labels; they
# return once the maps are restored (RFC 9350 section 5.3). isisd refuses
# such a definition when it is configured directly (FRRouting/frr#24057);
# the renumber reaches isisd without that check, so this exercises the
# encoder. FRR without the fix wraps the sub-TLV and TLV lengths.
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
        "exclude-any a"
        "include-any b"
      ];
    };
    rt2 = {
      priority = 100;
      affinities = [ "exclude-any red" ];
    };
  };

  affinityMaps = ''
    affinity-map red bit-position 0
    affinity-map a bit-position 1
    affinity-map b bit-position 2
  '';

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
        # Every link carries affinity b, so rt1's include-any b has paths.
        # zebra interface and affinity-map config is read by mgmtd.
        daemons.mgmtd =
          affinityMaps
          + lib.concatMapStrings (link: ''
            interface ${link.ifname}
             link-params
              enable
              affinity b
             exit-link-params
            !
          '') lab.links;
        daemons.isisd = affinityMaps + ''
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
           mpls-te on
           segment-routing on
           segment-routing global-block 16000 23999
           segment-routing prefix ${lab.loopback}/32 index ${toString lab.index}
           segment-routing prefix ${lab.loopback}/32 algorithm 128 index ${toString (100 + lab.index)}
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
    renumbered = "rt1";
    renumber = {
      a = 1023;
      b = 1022;
    };
    elected = "rt2";
    # Global block 16000 + algorithm 128 index 100 + node index.
    algorithmLabelBase = 16100;
    restore = {
      a = 1;
      b = 2;
    };
  };
}
