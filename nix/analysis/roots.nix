# nix/analysis/roots.nix
#
# Which FRR directories the analysers look at. Daemons + lib + vtysh;
# tests/, tools/, docs and generated code are excluded. Shared by the
# runners (as find/flawfinder arguments) and triage (as path filters).
{
  dirs = [
    "lib"
    "bgpd"
    "zebra"
    "ospfd"
    "ospf6d"
    "isisd"
    "pimd"
    "ldpd"
    "ripd"
    "ripngd"
    "eigrpd"
    "babeld"
    "bfdd"
    "nhrpd"
    "pathd"
    "pbrd"
    "staticd"
    "vrrpd"
    "mgmtd"
    "sharpd"
    "vtysh"
    "watchfrr"
  ];

  # Generated sources (clippy, protobuf, bison/flex). Regex for grep -E -v.
  generatedRegex = "(_clippy\\.c|\\.pb-c\\.[ch]|_vty\\.c|command_lex\\.c|command_parse\\.c|\\.yang\\.c)$";
}
