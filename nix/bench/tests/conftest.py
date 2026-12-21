"""Make nix/bench, nix/bench/bgp and nix/microvm (hostguard, agent) importable from the tests."""

import os
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(BENCH / "bgp"))
sys.path.insert(0, os.environ.get("MICROVM_DIR", str(BENCH.parent / "microvm")))
