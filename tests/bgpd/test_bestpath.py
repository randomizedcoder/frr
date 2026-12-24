# SPDX-License-Identifier: GPL-2.0-or-later
import frrtest


class TestBestpath(frrtest.TestMultiOut):
    program = "./test_bestpath"


TestBestpath.okfail("deterministic-med, MED cycle")
TestBestpath.okfail("deterministic-med, two of three ASes tie on local-pref")
TestBestpath.okfail("deterministic-med, only one AS left after withdrawal")
TestBestpath.okfail("higher local-pref wins")
TestBestpath.okfail("shorter AS path wins")
TestBestpath.okfail("origin IGP beats incomplete")
TestBestpath.okfail("non-best path removed")
TestBestpath.okfail("best removed, 3 paths left")
TestBestpath.okfail("MED cycle, no deterministic-med")
TestBestpath.okfail("deterministic-med, two paths in each of two ASes")
TestBestpath.okfail("deterministic-med, MED not compared across neighbour ASes")
TestBestpath.okfail("deterministic-med, lowest MED from a non-established peer")
TestBestpath.okfail("MED cycle, always-compare-med")
TestBestpath.okfail("path from a non-established peer")
TestBestpath.okfail("single path")
TestBestpath.okfail("two equal paths")
TestBestpath.okfail("255 paths")
TestBestpath.okfail("insertion comparison bound")
TestBestpath.okfail("deterministic-med, single path")
TestBestpath.okfail("deterministic-med, one neighbour AS")
TestBestpath.okfail("deterministic-med, 64 paths in 8 ASes")
TestBestpath.okfail("MED extremes, same neighbour AS")
TestBestpath.okfail("missing MED, med missing-as-worst")
TestBestpath.okfail("maximum-paths 4, 4 equal paths")
TestBestpath.okfail("best removed, only GR-stale paths left")
TestBestpath.okfail("same interned attr from two peers")
TestBestpath.okfail("maximum-paths 4, 5 equal paths")
TestBestpath.okfail("deterministic-med, AS winner removed")
TestBestpath.okfail("deterministic-med, maximum-paths 4, multipath-relax")
TestBestpath.okfail("deterministic-med, local path and iBGP paths")
TestBestpath.okfail("deterministic-med, local path and eBGP paths")
