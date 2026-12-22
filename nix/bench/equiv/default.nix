# nix/bench/equiv/default.nix
#
# Layer B equivalence lab (plan doc §5.2): feeder1, feeder2 -> dut -> sink,
# every row of ../nlri/equiv.py in one boot (./test.py). One lab per DUT:
#
#   frr-base   frr-bench-base
#   frr-cand   frr-bench-cand (via --override-input)
#
# The DUT is AS 65000, the sink AS 65001 (`bgp no-rib`), feeder k AS
# 65100+k. Link k joins feederk (.1) and the DUT (.2); link 3 joins the DUT
# (.1) and the sink (.2). The test adds fd00:<link>::<host>/64 next to each
# IPv4 address for the IPv6 rows.
#
#   packages / apps   bench-equiv-<dut> (one lab), bench-equiv (the driver)

{
  pkgs,
  lib,
  microvmLib,
  python,
  frrBase,
  frrCand,
  revs,
}:

let
  duts = {
    frr-base = frrBase;
    frr-cand = frrCand;
  };

  dutAsn = 65000;
  sinkAsn = 65001;
  feederAsn = k: 65100 + k;
  linkAddress = link: host: "10.255.${toString link}.${toString host}";
  feeders = [
    1
    2
  ];
  sinkLink = 3;

  tools = pkgs.runCommand "frr-equiv-tools" { } ''
    mkdir -p $out
    cp -r ${../nlri} $out/nlri
    cp ${../snapshot.py} $out/snapshot.py
  '';

  # Every row's streams and rows.json, as one store path.
  streams = pkgs.runCommand "frr-equiv-streams" { nativeBuildInputs = [ python ]; } ''
    python ${../nlri}/equiv.py --out $out
  '';

  neighbors = lib.concatMapStrings (k: ''
    neighbor ${linkAddress k 1} remote-as ${toString (feederAsn k)}
    neighbor ${linkAddress k 1} passive
  '') feeders;

  activate = lib.concatMapStrings (k: ''
    neighbor ${linkAddress k 1} activate
  '') feeders;

  dutConfig = ''
    router bgp ${toString dutAsn}
     bgp router-id 10.0.0.1
     no bgp ebgp-requires-policy
    ${neighbors}
     neighbor ${linkAddress sinkLink 2} remote-as ${toString sinkAsn}
     address-family ipv6 unicast
    ${activate}
      neighbor ${linkAddress sinkLink 2} activate
     exit-address-family
  '';

  sinkConfig = ''
    bgp no-rib
    router bgp ${toString sinkAsn}
     bgp router-id 10.0.0.254
     no bgp ebgp-requires-policy
     neighbor ${linkAddress sinkLink 1} remote-as ${toString dutAsn}
     address-family ipv6 unicast
      neighbor ${linkAddress sinkLink 1} activate
     exit-address-family
  '';

  mkEquivLab =
    dutName:
    microvmLib.mkLab {
      name = "bench-equiv-${dutName}";
      nodes = {
        dut.frrLab = {
          package = duts.${dutName};
          daemons.bgpd = dutConfig;
        };
        sink.frrLab = {
          package = frrBase;
          daemons.bgpd = sinkConfig;
        };
        feeder1 = { };
        feeder2 = { };
      };
      links = [
        [
          "feeder1"
          "dut"
        ]
        [
          "feeder2"
          "dut"
        ]
        [
          "dut"
          "sink"
        ]
      ];
      test = ./test.py;
      nodeSizes = {
        dut = {
          mem = 3072;
          vcpu = 4;
        };
        sink.mem = 2048;
      };
      extra = {
        dut = dutName;
        rev = revs.${dutName};
        tools = "${tools}";
        streams = "${streams}";
        timeout = 600;
        feeders = lib.listToAttrs (
          map (k: {
            name = "feeder${toString k}";
            value = {
              peer = linkAddress k 2;
              address = linkAddress k 1;
              asn = feederAsn k;
              routerId = "10.0.1.${toString k}";
            };
          }) feeders
        );
        sinkAddress = linkAddress sinkLink 2;
        sinkDutAddress = linkAddress sinkLink 1;
        links = [
          [
            "feeder1"
            1
            1
          ]
          [
            "dut"
            1
            2
          ]
          [
            "feeder2"
            2
            1
          ]
          [
            "dut"
            2
            2
          ]
          [
            "dut"
            3
            1
          ]
          [
            "sink"
            3
            2
          ]
        ];
      };
    };

  labs = lib.mapAttrs (d: _: mkEquivLab d) duts;

  driver =
    pkgs.runCommand "bench-equiv"
      {
        nativeBuildInputs = [ pkgs.makeWrapper ];
        meta.mainProgram = "bench-equiv";
      }
      ''
        mkdir -p $out/bin $out/lib
        cp ${./compare.py} $out/lib/compare.py
        makeWrapper ${pkgs.python3}/bin/python3 $out/bin/bench-equiv \
          --add-flags "$out/lib/compare.py"
      '';
in
{
  inherit labs streams tools;

  packages = lib.mapAttrs' (d: lab: lib.nameValuePair "bench-equiv-${d}" lab.runner) labs // {
    bench-equiv = driver;
  };

  apps =
    lib.mapAttrs' (
      d: lab:
      lib.nameValuePair "bench-equiv-${d}" {
        type = "app";
        program = "${lab.runner}/bin/test-bench-equiv-${d}";
      }
    ) labs
    // {
      bench-equiv = {
        type = "app";
        program = "${driver}/bin/bench-equiv";
      };
    };
}
