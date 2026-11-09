{
  ctx,
  frr,
  microvm,
  nixpkgs,
}:
let
  inherit (ctx) pkgs lib;
  topology = import ./topology.nix;
  gobgp = pkgs.gobgp.overrideAttrs (previous: {
    patches = (previous.patches or [ ]) ++ [ ./gobgp-lb.patch ];
    postPatch = (previous.postPatch or "") + ''
      cp ${./gobgp_lb_test.go} cmd/gobgp/lab_link_bandwidth_test.go
    '';
    doCheck = true;
    checkFlags = [ "-run=TestLabLinkBandwidth" ];
  });
  inherit (pkgs) gobgpd;
  mkGuest =
    name: peer: nodeModule:
    import ./microvm.nix {
      inherit
        pkgs
        lib
        microvm
        nixpkgs
        name
        peer
        nodeModule
        ;
      node = topology.${name};
    };
  frrGuest = mkGuest "frr" "gobgp" (
    import ./frr.nix {
      inherit
        pkgs
        lib
        frr
        topology
        ;
    }
  );
  gobgpGuest = mkGuest "gobgp" "frr" (
    import ./gobgp.nix {
      inherit
        pkgs
        lib
        topology
        gobgp
        gobgpd
        ;
    }
  );
  manifest = pkgs.writeText "bgp-lab.json" (
    builtins.toJSON {
      inherit topology;
      guests = {
        frr = "${frrGuest}/bin/microvm-run";
        gobgp = "${gobgpGuest}/bin/microvm-run";
      };
      packages = {
        frr = toString frr;
        gobgp = toString gobgp;
        gobgpd = toString gobgpd;
      };
    }
  );
  runner =
    pkgs.runCommand "bgp-link-bandwidth"
      {
        nativeBuildInputs = [ pkgs.makeWrapper ];
      }
      ''
        mkdir -p $out/bin $out/lib
        cp ${./runner.py} $out/lib/runner.py
        cp ${./test.py} $out/lib/bgp_test.py
        makeWrapper ${pkgs.python3}/bin/python3 $out/bin/bgp-link-bandwidth \
          --add-flags "$out/lib/runner.py --manifest ${manifest} --interactive"
        makeWrapper ${pkgs.python3}/bin/python3 $out/bin/test-bgp-link-bandwidth \
          --add-flags "$out/lib/runner.py --manifest ${manifest}"
      '';
in
{
  inherit runner;
  check =
    pkgs.runCommand "bgp-link-bandwidth-check"
      {
        requiredSystemFeatures = [ "kvm" ];
      }
      ''
        ${runner}/bin/test-bgp-link-bandwidth --accel kvm --output "$out"
      '';
}
