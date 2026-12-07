# SPDX-License-Identifier: GPL-2.0-or-later
import frrtest


class TestBgpPbrIcmpAction(frrtest.TestMultiOut):
    program = "./test_bgp_pbr_icmp_action"


TestBgpPbrIcmpAction.okfail("ICMP type without code clears the port pointers")
TestBgpPbrIcmpAction.okfail("ICMP type and code both clear the port pointers")
TestBgpPbrIcmpAction.okfail("ICMP code without type clears the port pointers")
TestBgpPbrIcmpAction.okfail("no ICMP type and no code clears the port pointers")
TestBgpPbrIcmpAction.okfail("two ICMP types without code clear the port pointers")
TestBgpPbrIcmpAction.okfail("two ICMP codes without type clear the port pointers")
TestBgpPbrIcmpAction.okfail("empty ICMP type list clears the port pointers")
TestBgpPbrIcmpAction.okfail("adding without any ICMP component clears the port pointers")
TestBgpPbrIcmpAction.okfail("a non-ICMP protocol leaves the port pointers set")
