# SPDX-License-Identifier: GPL-2.0-or-later
import frrtest


class TestBfddPtmRead(frrtest.TestMultiOut):
    program = "./test_bfdd_ptm_read"


TestBfddPtmRead.okfail("no profile")
TestBfddPtmRead.okfail("profile name of 1 byte")
TestBfddPtmRead.okfail("profile name of the buffer size - 1")
TestBfddPtmRead.okfail("profile name of the buffer size")
TestBfddPtmRead.okfail("profile name of 255 bytes")
