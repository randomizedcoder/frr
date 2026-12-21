# nix/microvm/guest.nix
#
# Base NixOS configuration of one lab node: a slim QEMU microVM with the
# host /nix/store over 9p, one virtio-net NIC per link end (QEMU dgram
# over Unix sockets, relative to the runner's working directory), the
# loopback address, and the virtio-serial command agent.

{
  lib,
  pkgs,
  node,
  index,
  ends,
  mem,
  vcpu,
}:

{
  system.stateVersion = "26.05";
  networking = {
    hostName = node;
    useDHCP = false;
    firewall.enable = false;
  };
  documentation.enable = false;
  documentation.nixos.enable = false;
  programs.command-not-found.enable = false;
  nix.enable = false;
  services.getty.autologinUser = "root";
  environment.systemPackages = [
    pkgs.python3
    pkgs.tcpdump
    pkgs.iproute2
  ];

  microvm = {
    hypervisor = "qemu";
    cpu = "max";
    inherit vcpu mem;
    socket = "${node}.qmp";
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
      extraArgs =
        lib.concatMap (e: [
          "-netdev"
          "dgram,id=${e.netdev},local.type=unix,local.path=${e.local},remote.type=unix,remote.path=${e.remote}"
          "-device"
          "virtio-net-pci,netdev=${e.netdev},mac=${e.mac},romfile="
        ]) ends
        ++ [
          "-device"
          "virtio-serial-pci"
          "-chardev"
          "socket,id=agent,path=${node}.agent,server=on,wait=off"
          "-device"
          "virtserialport,chardev=agent,name=lab-agent"
        ];
    };
  };

  systemd = {
    network = {
      enable = true;
      wait-online.enable = lib.mkForce true;
      # Name each NIC after the node at the other end of its link.
      links = lib.listToAttrs (
        map (e: {
          name = "10-${e.ifname}";
          value = {
            matchConfig.MACAddress = e.mac;
            linkConfig.Name = e.ifname;
          };
        }) ends
      );
      networks = {
        "05-lo" = {
          matchConfig.Name = "lo";
          address = [ "10.0.0.${toString index}/32" ];
          linkConfig.RequiredForOnline = "no";
        };
      }
      // lib.listToAttrs (
        map (e: {
          name = "10-${e.ifname}";
          value = {
            matchConfig.MACAddress = e.mac;
            address = [ e.address ];
            networkConfig.LinkLocalAddressing = "ipv6";
            linkConfig.RequiredForOnline = "routable";
          };
        }) ends
      );
    };
    services.lab-agent = {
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
  boot = {
    kernelModules = [
      "virtio_console"
      "mpls_router"
      "mpls_iptunnel"
    ];
    kernel.sysctl = {
      "net.ipv4.ip_forward" = 1;
      "net.ipv6.conf.all.forwarding" = 1;
      "net.mpls.platform_labels" = 1048575;
    };
    kernelParams = [ "console=ttyS0,115200" ];
  };
}
