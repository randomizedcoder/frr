"""Table 1.6: the build profile, from facts evaluated by nix/bench/default.nix.

The built-bgpd row (DW_AT_producer) runs in checks.bench-smoke, and the
"existing labs unchanged" row is a drvPath comparison done once per change.
"""

import json
import os

import pytest

FACTS_FILE = os.environ.get("PROFILE_FACTS")
pytestmark = pytest.mark.skipif(not FACTS_FILE, reason="PROFILE_FACTS not set (run under Nix)")


@pytest.fixture(scope="module")
def facts():
    with open(FACTS_FILE, encoding="utf-8") as f:
        return json.load(f)


def test_pos_bench_flags(facts):
    """pos: bench drops --enable-dev-build and keeps the shared feature set."""
    assert "--enable-dev-build" not in facts["bench"]
    assert "--enable-bgp-bmp" in facts["bench"] and "--enable-sharpd" in facts["bench"]


def test_neg_unknown_profile(facts):
    """neg: an unknown profile is an evaluation error naming the allowed values."""
    assert facts["unknownEvaluates"] is False
    assert facts["unknownMessage"] == "unknown FRR build profile 'x'; allowed: bench, dev"


def test_corner_default_is_dev(facts):
    """corner: the default flag list is the dev profile, unchanged and in order."""
    assert facts["default"] == facts["dev"]
    assert facts["dev"][0] == "--enable-dev-build"
    assert facts["dev"][1:] == facts["bench"]
