"""Host checks for benchmark runs: CPU pinning lists and the load guard."""

import os


class GuardError(ValueError):
    pass


def parse_cpus(spec, nproc):
    """'0-3,8' -> [0, 1, 2, 3, 8]; every CPU must exist on this host."""
    cpus = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise GuardError(f"--cpus {spec!r}: empty element")
        first, _, last = part.partition("-")
        try:
            lo, hi = int(first), int(last or first)
        except ValueError:
            raise GuardError(f"--cpus {spec!r}: {part!r} is not a CPU or range") from None
        if lo < 0 or hi < lo:
            raise GuardError(f"--cpus {spec!r}: bad range {part!r}")
        if hi >= nproc:
            raise GuardError(f"--cpus {spec!r}: CPU {hi} does not exist (nproc {nproc})")
        cpus.update(range(lo, hi + 1))
    return sorted(cpus)


def check_load(load1, nproc, force=False):
    """(ok, reason): refuse when the 1-minute load is above nproc / 2."""
    limit = nproc / 2
    if load1 <= limit:
        return True, f"load {load1:.2f} <= {limit:g}"
    if force:
        return True, f"load {load1:.2f} > {limit:g}, forced"
    return False, f"host load {load1:.2f} is above nproc/2 = {limit:g}; use --force to run anyway"


def host_state():
    return os.getloadavg()[0], os.cpu_count()
