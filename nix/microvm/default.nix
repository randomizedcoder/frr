# nix/microvm/default.nix
#
# Small library for multi-router FRR labs in microVMs (astro/microvm.nix).
#
# A lab is a set of nodes joined by point-to-point links. Every link is a
# pair of QEMU `dgram` netdevs over Unix sockets, so a lab needs /dev/kvm
# (or TCG) but no root, taps or bridges, and link-local multicast (IS-IS,
# OSPF, LACP) passes untouched. The host drives each guest through a
# virtio-serial command agent; see runner.py.
#
# Usage (see nix/labs/isis-flex-algo):
#
#   microvmLib = import ./nix/microvm { inherit pkgs lib microvm nixpkgs; };
#   lab = microvmLib.mkLab {
#     name = "isis-flex-algo";
#     nodes.rt1 = { config, ... }: { frrLab.daemons.isisd = "..."; };
#     nodes.rt2 = ...;
#     links = [ [ "rt1" "rt2" ] [ "rt2" "rt3" ] ];
#     test = ./test.py;          # defines run(lab) and optional CAPTURE
#     extra = { ... };           # passed to the test as lab.extra
#   };
#   lab.runner  # bin/<name> (interactive) and bin/test-<name>
#   lab.check   # sandboxed run, requiredSystemFeatures = [ "kvm" ]
#
# mem and vcpu size every guest; nodeSizes.<node> = { mem; vcpu; }
# overrides either for one node.
#
# Node i (1-based, nodes sorted by name) gets loopback 10.0.0.i/32. Link j
# (1-based, in list order) is 10.255.j.0/30, .1 on its first node and .2 on
# the second; inside the guest the interface is named eth-<peer>.

{
  pkgs,
  lib,
  microvm,
  nixpkgs,
}:

let
  mkLab =
    {
      name,
      nodes,
      links,
      test,
      extra ? { },
      mem ? 768,
      vcpu ? 2,
      # Per-node overrides, e.g. nodeSizes.dut = { mem = 6144; vcpu = 4; }.
      nodeSizes ? { },
    }:
    let
      names = lib.sort lib.lessThan (lib.attrNames nodes);
      indexOf = node: 1 + lib.lists.findFirstIndex (n: n == node) (throw "unknown node ${node}") names;
      hex2 = n: lib.fixedWidthString 2 "0" (lib.toLower (lib.toHexString n));

      # One entry per link end, grouped by node.
      ends = lib.concatLists (
        lib.imap1 (
          j: link:
          let
            a = lib.elemAt link 0;
            b = lib.elemAt link 1;
            end = self: peer: side: other: {
              node = self;
              inherit peer;
              link = j;
              ifname = "eth-${peer}";
              netdev = "link${toString j}";
              mac = "02:00:00:00:${hex2 (indexOf self)}:${hex2 j}";
              address = "10.255.${toString j}.${if side == "a" then "1" else "2"}/30";
              peerAddress = "10.255.${toString j}.${if side == "a" then "2" else "1"}";
              local = "link${toString j}-${side}.sock";
              remote = "link${toString j}-${other}.sock";
            };
          in
          assert lib.assertMsg (lib.elem a names && lib.elem b names) "link ${a}-${b}: unknown node";
          [
            (end a b "a" "b")
            (end b a "b" "a")
          ]
        ) links
      );
      endsOf = node: lib.filter (e: e.node == node) ends;

      topology = lib.genAttrs names (node: {
        index = indexOf node;
        loopback = "10.0.0.${toString (indexOf node)}";
        sysid = "0000.0000.00${hex2 (indexOf node)}";
        links = map (e: {
          inherit (e)
            peer
            ifname
            mac
            address
            peerAddress
            ;
        }) (endsOf node);
      });

      mkGuest =
        node:
        (nixpkgs.lib.nixosSystem {
          inherit pkgs;
          specialArgs = {
            inherit topology;
            lab = topology.${node};
          };
          modules = [
            microvm.nixosModules.microvm
            ./frr.nix
            (import ./guest.nix {
              inherit
                lib
                pkgs
                node
                ;
              mem = nodeSizes.${node}.mem or mem;
              vcpu = nodeSizes.${node}.vcpu or vcpu;
              index = indexOf node;
              ends = endsOf node;
            })
            nodes.${node}
          ];
        }).config.microvm.declaredRunner;

      manifest = pkgs.writeText "${name}.json" (
        builtins.toJSON {
          inherit name topology extra;
          guests = lib.genAttrs names (node: "${mkGuest node}/bin/microvm-run");
        }
      );

      runner =
        pkgs.runCommand name
          {
            nativeBuildInputs = [ pkgs.makeWrapper ];
          }
          ''
            mkdir -p $out/bin $out/lib
            cp ${./runner.py} $out/lib/runner.py
            cp ${./hostguard.py} $out/lib/hostguard.py
            cp ${test} $out/lib/lab_test.py
            makeWrapper ${pkgs.python3}/bin/python3 $out/bin/${name} \
              --prefix PATH : ${pkgs.util-linux}/bin \
              --add-flags "$out/lib/runner.py --manifest ${manifest} --interactive"
            makeWrapper ${pkgs.python3}/bin/python3 $out/bin/test-${name} \
              --prefix PATH : ${pkgs.util-linux}/bin \
              --add-flags "$out/lib/runner.py --manifest ${manifest}"
          '';
    in
    {
      inherit runner manifest topology;
      check =
        pkgs.runCommand "${name}-check"
          {
            requiredSystemFeatures = [ "kvm" ];
          }
          ''
            ${runner}/bin/test-${name} --accel kvm --output "$out"
          '';
      apps = {
        ${name} = {
          type = "app";
          program = "${runner}/bin/${name}";
        };
        "test-${name}" = {
          type = "app";
          program = "${runner}/bin/test-${name}";
        };
      };
    };
in
{
  inherit mkLab;
}
