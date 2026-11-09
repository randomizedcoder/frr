let
  # Advertised link bandwidth for 6.6.6.0/24 in decimal Gbit/s.
  # GoBGP's lb attribute takes bytes/s; the injector passes the converted value.
  bandwidth6Gbps = 200;
in
{
  gobgp = {
    address = "192.0.2.1";
    asn = 65001;
    mac = "02:00:00:00:00:01";
  };
  frr = {
    address = "192.0.2.2";
    asn = 65002;
    mac = "02:00:00:00:00:02";
  };
  routes = [
    {
      prefix = "5.5.5.0/24";
      bytesPerSecond = 750000000;
    }
    {
      prefix = "6.6.6.0/24";
      bytesPerSecond = bandwidth6Gbps * 1000000000 / 8;
    }
  ];
}
