# SPDX-License-Identifier: GPL-2.0-or-later
import frrtest


class TestBestpath(frrtest.TestMultiOut):
    program = "./test_bestpath"


TestBestpath.okfail("higher local-pref wins")
TestBestpath.okfail("shorter AS path wins")
TestBestpath.okfail("origin IGP beats incomplete")
TestBestpath.okfail("non-best path removed")
TestBestpath.okfail("best removed, 3 paths left")
TestBestpath.okfail("MED cycle, no deterministic-med")
TestBestpath.okfail("MED cycle, always-compare-med")
TestBestpath.okfail("path from a non-established peer")
TestBestpath.okfail("single path")
TestBestpath.okfail("two equal paths")
TestBestpath.okfail("255 paths")
TestBestpath.okfail("insertion comparison bound")
TestBestpath.okfail("MED extremes, same neighbour AS")
TestBestpath.okfail("missing MED, med missing-as-worst")
TestBestpath.okfail("maximum-paths 4, 4 equal paths")
TestBestpath.okfail("best removed, only GR-stale paths left")
TestBestpath.okfail("same interned attr from two peers")
TestBestpath.okfail("maximum-paths 4, 5 equal paths")
