# nix/bench/bgp/default.nix
#
# BGP benchmark labs: feeder1..N -> dut -> sink (plan doc §4.4), one lab per
# scenario (../scenarios.nix) and DUT:
#
#   frr-base   frr-bench-base (release-style build of the base revision)
#   frr-cand   frr-bench-cand (the candidate, via --override-input)
#   bird2      pkgs.bird2, reference only
#   bird3      pkgs.bird3, reference only
#
# Feeders run nlri/replay.py with streams from nlri/gen.py (store paths, so
# the same parameters always give the same bytes). The sink is frr-base
# with `bgp no-rib`, so it only counts. The DUT is AS 65000, the sink AS
# 65001 and feeder k AS 65100+k, all eBGP. Link k joins feederk (.1) and
# the DUT (.2); link N+1 joins the DUT (.1) and the sink (.2), following
# the numbering of nix/microvm/default.nix.
#
#   labs.<scenario>.<dut>   mkLab result (runner, manifest, check)
#   packages / apps         bench-bgp-<scenario>-<dut>
#   driver                  the bench-bgp app (../driver.py)
#   smoke                   checks.bench-smoke

{
  pkgs,
  lib,
  microvmLib,
  bench,
  scenarios,
  frrBase,
  frrCand,
  revs,
}:

let
  duts = {
    frr-base = {
      daemon = "frr";
      package = frrBase;
    };
    frr-cand = {
      daemon = "frr";
      package = frrCand;
    };
    bird2 = {
      daemon = "bird";
      package = pkgs.bird2;
    };
    bird3 = {
      daemon = "bird";
      package = pkgs.bird3;
    };
  };

  # What the guests run: the replay speaker and the probe.
  tools = pkgs.runCommand "frr-bench-tools" { } ''
    mkdir -p $out
    cp -r ${../nlri} $out/nlri
    cp ${../probe.py} $out/probe.py
  '';

  dutAsn = 65000;
  sinkAsn = 65001;
  feederAsn = k: 65100 + k;
  linkAddress = link: host: "10.255.${toString link}.${toString host}";

  mkBenchLab =
    scenarioName: dutName:
    let
      sc = scenarios.${scenarioName};
      dut = duts.${dutName};
      feeders = lib.range 1 sc.feeders;
      sinkLink = sc.feeders + 1;
      dutSinkAddress = linkAddress sinkLink 1;
      sinkAddress = linkAddress sinkLink 2;
      name = "bench-bgp-${scenarioName}-${dutName}";

      # Initial set, then (with churn) a withdrawal and a re-announcement.
      streams =
        k:
        let
          set = sc.set // {
            asn = feederAsn k;
            nexthop = linkAddress k 1;
          };
          churn = set // {
            count = sc.churn;
            seed = 2;
          };
          id = "${scenarioName}-f${toString k}";
        in
        [ (bench.nlriSet id set) ]
        ++ lib.optionals (sc.churn > 0) [
          (bench.nlriSet "${id}-churn-withdraw" (churn // { withdraw = true; }))
          (bench.nlriSet "${id}-churn-announce" churn)
        ];

      frrDut = ''
        router bgp ${toString dutAsn}
         bgp router-id 10.0.0.1
         no bgp ebgp-requires-policy
        ${lib.concatMapStrings (k: ''
          neighbor ${linkAddress k 1} remote-as ${toString (feederAsn k)}
          neighbor ${linkAddress k 1} passive
        '') feeders}
         neighbor ${sinkAddress} remote-as ${toString sinkAsn}
      '';

      birdDut = ''
        router id 10.0.0.1;
        protocol device { }
        protocol kernel kernel4 {
          ipv4 { export all; };
        }
        ${lib.concatMapStrings (k: ''
          protocol bgp feeder${toString k} {
            local ${linkAddress k 2} as ${toString dutAsn};
            neighbor ${linkAddress k 1} as ${toString (feederAsn k)};
            passive on;
            ipv4 { import all; export none; };
          }
        '') feeders}
        protocol bgp sink {
          local ${dutSinkAddress} as ${toString dutAsn};
          neighbor ${sinkAddress} as ${toString sinkAsn};
          ipv4 { import none; export all; };
        }
      '';

      dutNode =
        if dut.daemon == "frr" then
          {
            frrLab = {
              inherit (dut) package;
              daemons.bgpd = frrDut;
            };
            environment.systemPackages = [ pkgs.perf ];
          }
        else
          {
            environment = {
              systemPackages = [
                dut.package
                pkgs.perf
              ];
              etc."bird.conf".text = birdDut;
            };
            systemd.services.bird-dut = {
              wantedBy = [ "multi-user.target" ];
              after = [ "network-online.target" ];
              wants = [ "network-online.target" ];
              serviceConfig.ExecStart = "${dut.package}/bin/bird -f -c /etc/bird.conf -s /run/bird.ctl";
            };
          };

      sinkNode = {
        frrLab = {
          package = frrBase;
          daemons.bgpd = ''
            bgp no-rib
            router bgp ${toString sinkAsn}
             bgp router-id 10.0.0.254
             no bgp ebgp-requires-policy
             neighbor ${dutSinkAddress} remote-as ${toString dutAsn}
          '';
        };
      };
    in
    microvmLib.mkLab {
      inherit name;
      nodes = {
        dut = dutNode;
        sink = sinkNode;
      }
      // lib.listToAttrs (
        map (k: {
          name = "feeder${toString k}";
          value = { };
        }) feeders
      );
      links =
        map (k: [
          "feeder${toString k}"
          "dut"
        ]) feeders
        ++ [
          [
            "dut"
            "sink"
          ]
        ];
      test = ./bench.py;
      nodeSizes = {
        dut = {
          mem = sc.dutMem;
          vcpu = 4;
        };
        sink.mem = sc.sinkMem;
      };
      extra = {
        scenario = scenarioName;
        dut = dutName;
        inherit (dut) daemon;
        rev = revs.${dutName};
        inherit (sc.set) count;
        inherit (sc) churn timeout;
        interval = 0.5;
        stable = 2;
        tools = "${tools}";
        feeders = map (k: {
          node = "feeder${toString k}";
          peer = linkAddress k 2;
          asn = feederAsn k;
          routerId = "10.0.1.${toString k}";
          streams = map toString (streams k);
        }) feeders;
        sink = {
          node = "sink";
          dutAddress = dutSinkAddress;
        };
      };
    };

  labs = lib.mapAttrs (s: _: lib.mapAttrs (d: _: mkBenchLab s d) duts) scenarios;

  flat = lib.concatMapAttrs (
    s: byDut: lib.mapAttrs' (d: lab: lib.nameValuePair "bench-bgp-${s}-${d}" lab) byDut
  ) labs;

  rowsJson = pkgs.writeText "bench-scenarios.json" (
    builtins.toJSON (lib.mapAttrs (_: sc: { inherit (sc) rows; }) scenarios)
  );

  driver =
    pkgs.runCommand "bench-bgp"
      {
        nativeBuildInputs = [ pkgs.makeWrapper ];
        meta.mainProgram = "bench-bgp";
      }
      ''
        mkdir -p $out/bin $out/lib
        cp ${../driver.py} $out/lib/driver.py
        cp ${../compare.py} $out/lib/compare.py
        makeWrapper ${pkgs.python3}/bin/python3 $out/bin/bench-bgp \
          --add-flags "$out/lib/driver.py --scenarios ${rowsJson}"
        makeWrapper $out/bin/bench-bgp $out/bin/bench-noise --add-flags "--noise 0.05"
      '';

  smokeLab = labs.smoke-10k.frr-base;
in
{
  inherit labs driver tools;

  packages = lib.mapAttrs (_: lab: lab.runner) flat // {
    bench-bgp = driver;
  };

  apps =
    lib.mapAttrs (n: lab: {
      type = "app";
      program = "${lab.runner}/bin/test-${n}";
    }) flat
    // {
      bench-bgp = {
        type = "app";
        program = "${driver}/bin/bench-bgp";
      };
      # A/A run of frr-base with the 5% noise gate of the plan doc (§4.4).
      bench-noise = {
        type = "app";
        program = "${driver}/bin/bench-noise";
      };
    };

  # smoke-10k on frr-base (sink count, churn and withdraw-all) and table 1.6
  # row "built bgpd": its DWARF producer has -O2 and frame pointers.
  smoke =
    pkgs.runCommand "bench-smoke"
      {
        requiredSystemFeatures = [ "kvm" ];
        nativeBuildInputs = [ pkgs.binutils ];
      }
      ''
        producer=$( (readelf --debug-dump=info ${frrBase}/sbin/bgpd || true) | grep -m1 DW_AT_producer)
        echo "bgpd $producer"
        case "$producer" in *-O2*) ;; *) echo "FAIL: bgpd not built with -O2"; exit 1;; esac
        case "$producer" in
          *-fno-omit-frame-pointer*) ;;
          *) echo "FAIL: bgpd built without frame pointers"; exit 1;;
        esac
        ${smokeLab.runner}/bin/test-bench-bgp-smoke-10k-frr-base --accel kvm --output $out
        echo "$producer" > $out/bgpd-producer.txt
      '';
}
