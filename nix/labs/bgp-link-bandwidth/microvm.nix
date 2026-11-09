{
  pkgs,
  lib,
  microvm,
  nixpkgs,
  name,
  node,
  peer,
  nodeModule,
}:
(nixpkgs.lib.nixosSystem {
  inherit pkgs;
  modules = [
    microvm.nixosModules.microvm
    nodeModule
    {
      system.stateVersion = "26.05";
      networking = {
        hostName = name;
        useDHCP = false;
        firewall.allowedTCPPorts = [ 179 ];
      };
      documentation.enable = false;
      documentation.nixos.enable = false;
      programs.command-not-found.enable = false;
      services.getty.autologinUser = "root";
      environment.systemPackages = [ pkgs.python3 ];
      microvm = {
        hypervisor = "qemu";
        cpu = "max";
        vcpu = 2;
        mem = 768;
        socket = "${name}.qmp";
        interfaces = [ ];
        shares = [
          {
            source = "/nix/store";
            mountPoint = "/nix/store";
            tag = "nix-store";
            proto = "9p";
            readOnly = true;
          }
        ];
        qemu = {
          package = pkgs.qemu;
          machine = "q35";
          extraArgs = [
            "-netdev"
            "dgram,id=bgp,local.type=unix,local.path=${name}.net,remote.type=unix,remote.path=${peer}.net"
            "-device"
            "virtio-net-pci,netdev=bgp,mac=${node.mac},romfile="
            "-device"
            "virtio-serial-pci"
            "-chardev"
            "socket,id=agent,path=${name}.agent,server=on,wait=off"
            "-device"
            "virtserialport,chardev=agent,name=bgp-agent"
          ];
        };
      };
      systemd = {
        network = {
          enable = true;
          wait-online.enable = lib.mkForce true;
          networks."10-bgp" = {
            matchConfig.MACAddress = node.mac;
            address = [ "${node.address}/30" ];
            linkConfig.RequiredForOnline = "routable";
          };
        };
        services.bgp-lab-agent = {
          wantedBy = [ "multi-user.target" ];
          after = [ "systemd-udev-settle.service" ];
          serviceConfig = {
            ExecStart = "${pkgs.python3}/bin/python3 ${./agent.py}";
            Restart = "always";
            RestartSec = 1;
          };
        };
        services."serial-getty@ttyS0".enable = lib.mkForce false;
      };
      boot.kernelModules = [ "virtio_console" ];
      boot.kernelParams = [ "console=ttyS0,115200" ];
    }
  ];
}).config.microvm.declaredRunner
