# BGP Fast Route Processing: Review and Implementation Plan

*Internal working document, 2026-12-20. It reviews
`bgp-fast-route-processing.md` (the design doc) and lays out how to build,
test and benchmark it. File and line references are against `094d9a680d`.*

**Scope: fork only.** All of this work is committed to branches of the
`randomizedcoder/frr` fork (`perf/doc`, `perf/test-bestpath`,
`perf/table-hash`, `perf/attr-reuse`, `perf/mempool`, `perf/fast-path`; the
harness lives on `nix-flake`). Nothing is sent upstream: no PRs, issues,
discussions or comments. Commits are local, and each push to the fork
needs an explicit OK.

*Update: `6a5e582fa2` fixed review items 1 and 2 plus three more errors;
`cf530f66cd` (Step 0) fixed items 3-10. §2.1 tracks the status.*

---

## 1. Summary

* The design doc's comparison with BIRD is sound, and most of its code
  references check out. Ten points need correcting (§2). Four of them
  change the design:
  * FRR already does incremental best-path. Since `f3575f61c7` (2024) each
    dest keeps its paths sorted and only the changed paths are
    insertion-sorted. Phase 2.1 is therefore mostly done; what is left is
    the queue hop and a few O(paths) passes.
  * BIRD-style incremental selection is unsafe in general, because MED
    comparison is not transitive.
  * Inline best-path selection can increase outbound churn during an
    initial table load.
  * Intern-once-per-packet is already partly implemented.
* No numbers exist yet. The first deliverable is therefore a repeatable
  benchmark harness and a test suite, not bgpd changes.
* Opt-in policy:
  * Pure speed-ups with identical output are unconditional.
  * Anything that changes timing or ordering sits behind one knob, off by
    default.
* Order of work:
  1. Fix the doc.
  2. Build the harness and tests.
  3. Profile.
  4. Land the unconditional micro-wins.
  5. Add the opt-in fast path.
  6. Do the larger phases only once the data justifies them.

---

## 2. Review of the design doc

| # | Doc section | Finding | Evidence | Action |
|---|---|---|---|---|
| 1 | §2.1 | Claims an "atomic RMW per touch" for route-node locks. Wrong: the lock is a plain increment. | `lib/table.h:253` `(*(unsigned *)&node->lock)++` | Drop this cost from the analysis |
| 2 | §2.2, Phase 0 | Misreads the work-queue timers. `hold = 50` is a 50 ms delay before the first run (a coalescing window). `yield = 50*1000` is a 50 ms *run slice*, not a pause. Removing the yield would starve I/O; only the hold adds latency. | `bgpd/bgp_route.c:5482-5485`, `lib/workqueue.h:75-78` | Rewrite Phase 0 to target the hold, and only behind measurements |
| 3 | §2.3, Phase 1.3 | Intern-once is partly done. On a reuse hit, `bgp_attr_intern()` already skips the `attrhash` lookup. Still paid per prefix: the sub-object `refcnt++` chain, one full `attrhash_cmp`, and the inbound route-map in `bgp_update()`. | `bgpd/bgp_attr.c:1505-1670`, `bgpd/bgp_route.c:6560` | Re-scope Phase 1.3 to the remaining per-prefix costs |
| 4 | §1.5, §4 | The BIRD checkout is 2.20 (`v2.20.0-48`). BIRD 3 is multi-threaded, so "single-threaded core" and "1 core" hold only for v2. | `git describe` in `~/Downloads/bird` | State the version; benchmark both if it is cheap |
| 5 | Phase 0, §5 | `result-b*` are fuzzer and borrIR analysis builds, not benchmark runs. Neither FRR nor BIRD has BGP scale numbers, so the §4 table is unproven. | `readlink result-b*` | Remove the claim; the harness in §4 of this plan provides the numbers |
| 6 | Phase 2.1 | BIRD's four-case incremental best-path is unsafe in general. MED comparison is not transitive, so the winner depends on arrival order; FRR's full scan and `deterministic-med` exist for this reason. BIRD itself falls back to `bgp_rte_recalculate()` for deterministic MED. It is safe only with `always-compare-med` (or a single neighbour AS) and without multipath. | `bgp_best_selection()` `bgpd/bgp_route.c:3584`; BIRD `proto/bgp/attrs.c:2421` | Restrict it to the safe conditions; fall back to the full scan otherwise |
| 7 | Phase 2.2 | Inline best-path changes behaviour. Today's deferral coalesces N peers' paths for one dest into one selection and one outbound UPDATE. Inline processing during an initial load runs selection N times and can flap outbound best paths, sending *more* UPDATEs. | `bgp_process_internal()` `:5490`, `meta_queue_process()` `:5254` | Run inline only in steady state (queue empty, single change) |
| 8 | Phase 4.2 | Overlooks existing work. zebra already batches into the dplane, and bgpd has L3 NHG code (`bgpd/bgp_nhg.c`, EVPN only). "N routes, 3 nexthops" is mostly a BGP nexthop-group problem, not a ZAPI framing one. | `bgpd/bgp_zebra.c:1860-1887`, `bgpd/bgp_nhg.c` | Treat ZAPI batching as measure-first; consider BGP NHGs instead |
| 9 | Phases 3-5 | Scope: multi-year changes to update-groups and ZAPI, with no numbers behind them yet. | — | Mark Phases 3-5 "after data"; each needs a design note here first |
| 10 | Phase 2.1, §2.2 | Misses that FRR already selects incrementally. `f3575f61c7` (2024-03) keeps each dest's path list sorted. `bgp_process_internal()` moves the changed path to the head and flags it `BGP_PATH_UNSORTED`, and `bgp_best_selection()` insertion-sorts only those paths, so the head is the best path. What remains O(paths) per dest: the deterministic-MED pre-pass (on by default in the datacenter profile, `bgpd/bgp_vty.c:100`), the multipath pass, and the holddown tail walk. | `bgpd/bgp_route.c:5504`, `:3699-3940`, `:3618`, `:3999`, `:3962` | Rewrite Phase 2.1; target the remaining passes and the queue hop instead |

### 2.1 Status after `6a5e582fa2`

| Item | Status |
|---|---|
| 1 (route-node lock is not atomic) | **Fixed** in the design doc |
| 2 (hold vs yield) | **Fixed**. The hold is first-run only; both become adaptive targets, with defaults kept configurable |
| 3-10 | **Fixed** in `cf530f66cd` (Step 0) |
| Extra: `struct rte` is 7 words / 56 B, not 9 / 72 | **Fixed** |
| Extra: per-connection `rpkt_quanta` = 10 (`bgpd/bgp_io.h:12`, `bgpd/bgpd.c:4190`) bounds packets per connection in addition to the 100-packet event limit | **Fixed** |
| Extra: BIRD also defers, through channel `in_table`/`out_table`, when import or export limits or BMP are set (`nest/rt-table.c:3189`) | **Fixed**. This is the fairest like-for-like BIRD configuration, so §5.3 adds a reference row for it |
| Extra: BIRD has deterministic MED, so the §4 "BIRD lacks" claim is gone | **Fixed** |

**What holds:** the exact-match hash on the RIB (`rn_hash_node`, `lib/table.c:33`),
`pi_hash` (`bgpd/bgp_table.h:32`), the meta-queue and work-queue pipeline,
`BGP_PACKET_PROCESS_LIMIT` = 100 (`bgpd/bgp_io.h:13`),
`ZEBRA_ANNOUNCEMENTS_LIMIT` = 1000 (`bgpd/bgp_zebra.c:1860`), and
update-groups as FRR's answer to BIRD's export buckets.

---

## 3. Opt-in policy

| Change class | Examples | Policy | Why |
|---|---|---|---|
| Pure speed-up, identical output | per-AFI inline hash compare, slab/mempool, tighter intern reuse | **Unconditional** | A knob would only add test surface; equivalence tests (§5, layers A/B) prove nothing changed |
| Changes timing or ordering | inline best-path, incremental selection, hold-time change | **Opt-in**, one per-instance knob, default off | Changes when and how often UPDATEs go out; must be proven before it becomes the default |
| Protocol between daemons | ZAPI route batching | **Negotiated** bgpd↔zebra capability, no user knob | Mixed versions must keep working |

Knob sketch:

* `router bgp` → `bgp bestpath fast-path`, plus a YANG leaf.
* Counters for fast and deferred decisions in `show bgp ... statistics`.

The fast path falls back to the meta-queue automatically when any of these
is set:

* `deterministic-med` without `always-compare-med`
* multipath
* damping
* update-delay
* GR select-defer
* EVPN/VPN early-queue

Target: default-on after one release cycle with no regressions in §5
layer C.

---

## 4. Benchmark harness (Nix)

Goal: one command re-runs any scenario against **base**, **candidate** and
**BIRD**, repeated and interleaved, and prints a comparison table with a
PASS or FAIL per row. It builds on the existing `nix/microvm` `mkLab`.

### 4.1 Release builds — `nix/derivation.nix`, `nix/lib.nix`

* Every current lab inherits `--enable-dev-build` from `ctx.configureFlags`,
  which means **`-O0 -g3`** (`configure.ac:429-435`). Timings from those
  builds are meaningless.
* Add a `profile ? "dev"` argument. The `"bench"` profile:
  * drops `--enable-dev-build`, giving `-O2 -g`;
  * keeps FRR's default `-fno-omit-frame-pointer` (`configure.ac:463`) for
    `perf`;
  * adds `--enable-usdt`, so bpftrace can timestamp bgpd trace points;
  * sets `doCheck = false`.

### 4.2 Flake — `flake.nix`

| Item | Kind | Purpose |
|---|---|---|
| `frr-bench-base` | input, `flake = false` | A side; pinned upstream master |
| `frr-bench-cand` | input, `flake = false` | B side; override with `git+file://…?ref=<branch>` |
| `mrt-rib` | `fetchurl`, pinned hash | RouteViews RIB for the real-world row |
| `pkgs.bird2` (+ `pkgs.bird3`) | package | BIRD baselines |
| `apps.bench-bgp` | app | driver (§4.4) |
| `apps.bench-bgp-<scenario>-<dut>` | app | one run of one scenario on one DUT |
| `apps.bench-equiv` | app | layer B equivalence suite |
| `checks.bench-smoke` | check (kvm) | 10k routes, one repetition, so the harness doesn't rot |

The real benchmarks are apps, not checks, because their results are not
deterministic.

### 4.3 Library tweaks — `nix/microvm/`

* `default.nix` `mkLab`: allow per-node `mem` and `vcpu` overrides. The DUT
  needs about 4-8 GB and 4 vCPUs.
* `runner.py`:
  * `--cpus`: pin each QEMU to fixed host CPUs with `taskset`.
  * Record host `loadavg` and `nproc` in `summary.txt`.
  * Refuse to run when load is above `nproc/2`, unless `--force` is given.

### 4.4 `nix/bench/` (new)

| File | Role |
|---|---|
| `default.nix` | Turns `scenarios.nix` × DUTs into labs and apps |
| `scenarios.nix` | Layer C table (§5.3) as plain Nix data |
| `equiv.nix` | Layer B table (§5.2) |
| `nlri/gen.py` | Deterministic UPDATE-stream generator (§5.0); output cached as store paths |
| `nlri/replay.py` | Minimal BGP speaker: OPEN, capabilities and KEEPALIVE, then `sendall` of the stream at line rate |
| `bgp/topology.nix` | `feeder1..N — dut — sink`. Feeders and the sink always run frr-base; the DUT is frr-base, frr-cand or BIRD |
| `bgp/bench.py` | Phases: preload → start sessions (T0 on the DUT) → converge → churn → withdraw-all |
| `probe.py` | In-guest 200 ms sampler writing JSONL: Loc-RIB, FIB and sink counts; bgpd/zebra RSS and CPU time |
| `driver.py` | Runs `--dut a,b,c --repeat N` **interleaved** (A B C A B C), one fresh boot per repetition, `--perf` optional |
| `compare.py` | Medians, min/max and Δ% vs base; checks each row's `expected` against the A/A noise floor |

`--perf` runs `perf record -g` on bgpd during convergence, then writes
`perf report --stdio` and a flamegraph SVG into the evidence directory.

Results go to `~/.cache/frr-bench/<ts>/`, one `result.json` per run:

```
{scenario, dut, rev, cpu_s, t_locrib, t_fib, t_sink, updates_out,
 peak_rss_bgpd, peak_rss_zebra, churn_t, withdraw_t, host_load}
```

Usage:

```
nix run path:.#bench-bgp \
  --override-input frr-bench-cand 'git+file:///home/das/Downloads/frr?ref=perf/xyz' \
  -- --scenario v4-1m-packed-1attr --dut frr-base,frr-cand,bird --repeat 5 --perf
```

---

## 5. Test design

Every row has a **description** and an **expected** outcome. Every runner
prints PASS or FAIL per row. Rows are tagged **pos**, **neg**, **bound** or
**corner**.

A speed-up only counts once layers A and B show the output is unchanged.

### 5.0 NLRI sets

Each set is generated deterministically from a seed by `gen.py`, so the same
parameters always give the same store hash. Parameters:
`{ afi; count; plenDist; perUpdate; attrSets; asPathLen; communities; order; seed; }`.

| Set | Description | Why it matters |
|---|---|---|
| `v4-1k`, `v4-10k`, `v4-100k` | Packed IPv4 /24, one attr set | Scaling curve: fixed vs per-prefix cost |
| `v4-1m-packed-1attr` | 1M /24, ~1000 per UPDATE, one attr set | Best case for intern reuse and packing |
| `v4-1m-single` | 1M /24, 1 prefix per UPDATE | Worst-case packing: per-UPDATE overhead dominates |
| `v4-1m-uniqattr` | 1M, packed, unique attrs (MED = index) | Worst case for interning and export grouping |
| `v4-1m-realdist` | 1M, real prefix-length mix, AS-path 1-12, 100k attr sets, shuffled | Closest to the internet without MRT |
| `v4-2m-packed` | 2M /24 packed | Memory headroom |
| `v6-250k-packed` | 250k /48 via MP_REACH | IPv6 path |
| `v4-mrt-full` | RouteViews RIB, loaded via gobgp `mrt inject` | Real-world validation |
| `v4-flap-1k` | 1k prefixes, each announced and withdrawn 100× in one burst | Coalescing behaviour |

### 5.1 Layer A — C unit tests (`tests/bgpd/test_bestpath.c` and `.py`)

These tests characterise the **existing** `bgp_best_selection()`, which
already sorts incrementally (§2 item 10). They check it against a
brute-force reference. They need no bgpd change, so they land first
(branch `perf/test-bestpath`), and every later step has to keep them
passing.

**Setup:** as in `tests/bgpd/test_peer_attr.c:1374` and
`tests/bgpd/test_unencodable_withdraw.c:153`:
* `bgp_master_init`, `bgp_init`, then `bgp_get_default`;
* the peers are marked established;
* the attrs are interned with `bgp_attr_intern`;
* each path is built with `info_make` and added with `bgp_path_info_add`.

**Method:** for each row and each insertion order (every permutation up to
6 paths, otherwise 1000 seeded orders):
1. Mark the new path `BGP_PATH_UNSORTED`, as `bgp_process_internal()` does.
2. Call `bgp_best_selection()`.
3. Check the result against the reference: the path that
   `bgp_path_info_cmp()` prefers over every other path.

The test also asserts that the list stays sorted: no path is worse than the
one after it.

Each row is one entry in a static table:

```c
struct bestpath_case {
	const char *description;
	struct path_spec paths[MAX_PATHS]; /* peer, asn, lpref, aspath, med, origin, rid */
	unsigned int npaths;
	uint32_t flags;			   /* DETERMINISTIC_MED, ALWAYS_COMPARE_MED, ... */
	struct bgp_maxpaths_cfg mpath;
	int expected_best;		   /* index into paths, -1 = none */
	uint32_t expected_mpath_mask;
	bool expected_order_independent;
};
```

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Higher local-pref wins | lp 100, 200 | 200 is best, in every order |
| pos | Shorter AS path wins | length 3 vs 2 | Length 2 is best |
| pos | Origin IGP beats incomplete | | IGP is best |
| pos | Non-best path added | 3 paths, then a worse one | Best unchanged; list still sorted |
| pos | Non-best path removed | | Best unchanged |
| pos | Best removed, 3 paths left | | Next sorted path is best, matching the reference |
| neg | MED cycle: 3 paths from 2 ASes, no dmed | A(as1, med 10), B(as2), C(as1, med 5) | Winner depends on order: more than one distinct winner across orders. This records existing behaviour |
| neg | Same MED cycle, deterministic-med | | One winner in every order |
| neg | Same MED cycle, always-compare-med | | One winner in every order (lowest MED) |
| neg | Path from a non-established peer | | Skipped; never best |
| bound | Single path | | It is best |
| bound | Two equal paths | rid 1.1.1.1 vs 2.2.2.2 | Lower router-id, in every order |
| bound | 255 paths | seeded attrs | Matches the reference; at most 255 comparisons per insert |
| bound | MED extremes, same neighbour AS | MED 0 vs 4294967295 | MED 0 |
| bound | Missing MED, `bestpath med missing-as-worst` | | Missing MED loses |
| bound | maximum-paths 4, 4 equal paths | | All 4 in the multipath set |
| corner | Best removed; only GR-stale paths left | `NSF_WAIT` | Stale path is best, matching the reference |
| corner | Same interned attr from two peers | | Tie broken by peer address |
| corner | Holddown path (REMOVED, was best) | | Not re-selected; reaped after selection |
| corner | maximum-paths 4, 5 equal paths | | Exactly 4 multipaths, the same 4 in every order |

Step 5b adds the fast-path eligibility rows to this file (§6, Step 5b).

### 5.2 Layer B — equivalence in the lab (`equiv.nix`, 10k-100k sets)

**Method:** each row runs base and cand (or cand with the knob on and off).
Unless the row says otherwise, **expected** always includes all of:

* byte-identical `show bgp ipv4 unicast json` on the DUT;
* identical sink Adj-RIB-In;
* identical kernel FIB;
* fast and deferred counters as stated in the row.

| Tag | Description | Expected (in addition to the default) |
|---|---|---|
| pos | `v4-100k` packed, one attr set, 1 feeder | Fast-path counter > 0 when the knob is on |
| pos | `v4-100k` unique attrs | Same sink UPDATE count as base |
| pos | IPv6 `v6-250k` sized down to 50k | Identical IPv6 RIB and FIB |
| pos | 2 feeders, same prefixes, different local-pref | Higher local-pref is best for every prefix |
| neg | Malformed optional-transitive attribute mid-stream | Treat-as-withdraw for that UPDATE; all other routes present |
| neg | `maximum-prefix 50000` with 100k sent | NOTIFICATION Cease/1; session down; RIB cleaned |
| neg | `deterministic-med` configured | Fast-path counter = 0 |
| neg | Multipath, damping, or GR restart in progress | Fast-path counter = 0 |
| bound | EoR only (0 NLRI) | No RIB change; EoR handled |
| bound | UPDATE exactly 4096 bytes, and 65535 with extended message | All prefixes accepted |
| bound | Single prefix | Present on DUT, sink and FIB |
| bound | /0, /32 and /128 prefixes | Present and correct |
| corner | `v4-flap-1k`: each prefix flapped 100× in one burst | Final state matches base; sink receives ≤ 2 UPDATEs per prefix |
| corner | Duplicate announcement (same attrs) | No outbound UPDATE |
| corner | Implicit withdraw (same prefix, new attrs) | New attrs on DUT and sink |
| corner | Withdraw of an unknown prefix | No change; no error |
| corner | Feeder reset at 50% of load | Final state matches base after reconnect |
| corner | Inbound route-map denies 50% | Exactly the permitted half is present |

### 5.3 Layer C — performance (`scenarios.nix`, large sets)

**Primary metric: bgpd CPU seconds** (`utime + stime` from
`/proc/<pid>/stat`). It is far less sensitive to host load than wall time.

**Also recorded:**
* wall time to Loc-RIB, FIB and sink;
* prefixes per second;
* UPDATEs sent to the sink;
* peak RSS of bgpd and zebra.

**Pass rule:** a row passes when the median of N runs meets its
**expected** bound. The comparison only counts once the delta exceeds the
A/A noise floor.

| Tag | Description | Expected |
|---|---|---|
| pos | `v4-1m-packed-1attr`, 1 feeder, initial load, after intern-reuse work | CPU ≤ 0.8× base |
| pos | 10% churn of `v4-1m-realdist`, steady state, fast path on | Wall time to sink ≤ 0.7× base |
| pos | `v4-1m-uniqattr`, initial load | UPDATEs out ≤ base; CPU ≤ 1.0× base |
| neg | 4 feeders × `v4-1m-realdist`, initial load (the coalescing case) | CPU and UPDATEs out ≤ 1.05× base |
| neg | `deterministic-med` config, `v4-1m-realdist` | CPU ≤ 1.05× base |
| neg | `v4-1m-single` | CPU ≤ 1.05× base |
| bound | Same shape at 1k, 10k, 100k, 1M and 2M | Scaling exponent ≈ 1.0 (no super-linear growth); ratio vs base stable across sizes |
| bound | `v6-250k-packed` | CPU ≤ 1.0× base |
| corner | Withdraw-all after a 1M load | Withdraw time ≤ base; RSS after ≤ 1.1× pre-load RSS (no leak) |
| corner | `v4-flap-1k` storm | CPU ≤ base; UPDATEs out ≤ base |
| corner | Inbound route-map with a 10k-entry prefix-list | CPU ≤ 1.05× base |
| ref | Every row with DUT = BIRD 2 (and BIRD 3) | Recorded only, no pass/fail: the gap we are closing |
| ref | BIRD 2 with an import limit set, so channel `in_table` deferral is active | Recorded only: the like-for-like comparison with FRR's always-on Adj-RIB-In |
| ref | `v4-mrt-full` | Recorded only: real-world sanity check |

---

## 6. Implementation steps

Every step lands on its own branch of the fork and is committed locally.
Pushing to the fork needs an explicit OK each time. Nothing goes upstream.

| Step | Branch | Done when |
|---|---|---|
| 0 Design doc fixes | `perf/doc` | §2 items 3-10 resolved |
| 1 Harness | `nix-flake` | `bench-unit` and `bench-smoke` pass; A/A noise < 5% |
| 2 Layers A and B | `perf/test-bestpath`, `nix-flake` | Both pass on master |
| 3 Profile | frr-report `doc/bgp-perf.md` | Ranked hot-spot list |
| 4a Hash compare | `perf/table-hash` | Gate in 4a |
| 4b Intern reuse | `perf/attr-reuse` | Gate in 4b |
| 4c Mempool | `perf/mempool` | Gate in 4c |
| 5a-5d Fast path | `perf/fast-path` | Gate in 5b and 5d |
| 6 Later phases | — | Design note first |

Each test table below uses the same columns: **Tag**, **Description**,
**Input** and **Expected**. Tags are pos, neg, bound and corner.
* **C tables** are static struct arrays. The test prints `PASS` or
  `FAIL <description>` for each row and exits non-zero if any row fails. A
  `.py` wrapper runs it, as `tests/bgpd/test_bgp_table.{c,py}` do.
* **Python tables** use `pytest.mark.parametrize` with `ids=description`.

### Step 0 — finish the design doc (`perf/doc`) — done in `cf530f66cd`

* Fix §2 items 3-10.
* Add an opt-in section and mark Phases 3-5 "after data".
* Rewrite Phase 2.1 around the existing sorted insertion (item 10).
* Add a BIRD↔FRR terminology table:

  | BIRD | FRR |
  |---|---|
  | `net` | `bgp_dest` |
  | `rte` | `bgp_path_info` |
  | `rta` | `struct attr` |
  | channel | subgroup |
  | `bgp_bucket` | `bgp_advertise_attr` |
  | hostentry | `bnc` |

* In Phase 4.1, name the handoff locks it removes:
  `bm->peer_connection_mtx` (`bgpd/bgp_io.c:111`) and `connection->io_mtx`.
* Cross-link `doc/developer/bgpd.rst` and `rcu.rst`.
* The per-phase numeric gates come from §5.3.

### Step 1 — Nix bench harness (`nix-flake`)

**Files:** §4. Plain logic is kept apart from the VM plumbing. These are
pure functions:
* `gen.py`;
* `replay.py`;
* `compare.py`;
* the convergence detector in `probe.py`;
* the load guard in `runner.py`.

The pure functions are covered by **`checks.bench-unit`** (pytest under
`nix/bench/tests/`, no VM, runs in seconds). Only `bench-smoke` needs kvm.

**1.1 `gen.py` — NLRI generator**

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Packed IPv4, one attr set | `v4-1k`, seed 1 | Exactly 1000 unique /24s; every UPDATE ≤ 4096 B; one attr set |
| pos | Deterministic | the same parameters twice | Identical sha256 |
| pos | IPv6 via MP_REACH | `v6`, count 100 | 100 /48s in MP_REACH_NLRI; next hop 16 or 32 B |
| pos | Unique attrs | `attrSets = count = 1000` | 1000 distinct MEDs; one prefix per attr group |
| neg | Unknown AFI | `afi = "x"` | Exit 2; message names the field |
| neg | `perUpdate` overflows 4096 without extended message | 2000 per UPDATE | Split so every UPDATE fits; total unchanged |
| neg | Count exceeds the address space for the length mix | 2^25 /24s | Exit 2, "address space exhausted" |
| bound | Empty set | `count = 0` | Stream holds only End-of-RIB |
| bound | UPDATE filled exactly to 4096 B | `perUpdate` chosen to fill it | Length field = 4096 |
| bound | Extended message | `extMsg = true` | Largest UPDATE = 65535 B |
| bound | Extreme lengths | /0, /32, /128 | Encode and decode correctly |
| corner | Different seed | seed 1 vs 2 | Same prefix set, different order |
| corner | More attr sets than prefixes | `attrSets = 10 × count` | Clamped to `count`, with a warning |

**1.2 `replay.py` — line-rate speaker** (tested against an in-process fake peer)

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Handshake, then stream | Fake peer accepts the OPEN | OPEN and KEEPALIVE exchanged; bytes sent = stream size |
| neg | Peer sends NOTIFICATION | Cease/2 after the OPEN | Exit 1; code and subcode printed |
| neg | Peer lacks 4-byte AS | OPEN without capability 65 | Aborts before streaming; names the capability |
| neg | Connection refused | No listener | Exit 1 after the retry budget |
| bound | Hold time shorter than the stream | Hold 3 s, throttled peer | KEEPALIVEs only between messages; session stays up |
| corner | Short writes | `SO_SNDBUF` 4 KiB | Peer reassembles an identical stream |
| corner | Peer closes mid-stream | Close at 50% | Exit 1; bytes sent reported |

**1.3 `probe.py` — convergence detector** (a pure function over samples)

| Tag | Description | Input samples | Expected |
|---|---|---|---|
| pos | Rises to the target, then stable | 0 → 1M, stable 2 s | t = first sample at the target |
| neg | Never reaches the target | Stuck at 999,990 | Timeout; last count recorded |
| bound | Reaches the target on the last sample before the timeout | | Converged, not a timeout |
| corner | Reaches the target, drops (reset), rises again | | t = start of the final stable period |
| corner | Overshoots | 1.2M, then settles at 1M | t = start of the stable period at 1M |
| corner | Sample gap (probe stalled) | Δt = 5 s | Gap flagged; not counted as stable |

**1.4 `compare.py` — verdicts**

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Gain row met | CPU 0.75× base, noise 3%, bound ≤ 0.8 | PASS |
| pos | No-regression row met | 1.02×, bound ≤ 1.05 | PASS |
| neg | Regression | 1.12×, bound ≤ 1.05 | FAIL, with the ratio and the noise |
| neg | Claimed gain inside the noise | 0.97×, noise 5%, bound ≤ 0.8 | FAIL, flagged "within noise" |
| bound | Exactly at the bound | 0.800× | PASS (bounds are inclusive) |
| corner | Missing repetitions | 3 of 5 base runs | INCOMPLETE, never PASS |
| corner | Even number of runs | 4 reps | Median = mean of the middle two |
| corner | `ref` row (BIRD) | any | RECORDED, no verdict |

**1.5 `runner.py` — load guard and pinning**

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Quiet host | Load 2, nproc 24 | Runs; load and nproc in `summary.txt` |
| neg | Busy host | Load 100, nproc 24 | Refuses, exit 3 |
| bound | Load exactly nproc/2 | 12.0 / 24 | Runs (refuses only above) |
| corner | `--force` on a busy host | Load 100 | Runs; `forced=true` recorded |
| corner | `--cpus` list beyond nproc | `0-63` on 24 | Exit 2 before boot |

**1.6 Build profile** (eval checks in `bench-unit`)

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Bench flags | `profile = "bench"` | No `--enable-dev-build`; has `--enable-usdt` |
| pos | Built bgpd | bench build | `DW_AT_producer` has `-O2` and `-fno-omit-frame-pointer` |
| neg | Unknown profile | `profile = "x"` | Eval error listing the allowed values |
| corner | Default profile untouched | existing labs | Lab drv hashes unchanged |

**Done when:**
* `bench-unit` and `bench-smoke` pass;
* the base-vs-base noise is under 5%;
* the BIRD DUT reaches the same sink count as FRR.

**As built** (branch `perf/harness`, merged into `nix-flake`). Where it
differs from the above:

| Area | Plan | As built, and why |
|---|---|---|
| Bench profile | `--enable-usdt` | No USDT. Upstream `bgp_fsm.c:3672` passes 5 arguments to `frrtrace(2, …)`, so a USDT build fails. The profile is `-O2 -g`, frame pointers, unstripped. `perf/fix-usdt` (`8a529ae8c9`) fixes the two mismatched calls; the bench profile has not been switched back yet. |
| Load guard | Always on | Opt-in with `--load-guard`, so existing labs behave as before. |
| 1.3 bound row | "Target on the last sample before the timeout" | Two rows: held exactly `stable_s` at the timeout converges; one sample short times out. A single sample can never be stable. |
| Sampler | vtysh every 200 ms | The daemons' vty sockets every 500 ms. Starting vtysh per sample gave one sample per 3 s on a loaded host. |
| Clocks | — | Guests set their clock to the second at boot, so each guest's offset to the host is measured over the agent and every time is on the host clock. |
| Churn | "10% churn" | Feeder 1 withdraws a tenth of the set, then re-announces it (`gen.py --withdraw`). Each half is timed by the sink count. |
| Sink | frr-base | frr-base with `bgp no-rib`: it only counts. |
| Driver | `--dut a,b,c` | Arguments after `--` go to `nix build` (for example `--override-input frr-bench-cand …`). A repeated DUT is labelled `<dut>#2`, which makes an A/A run. |
| Extra tests | — | Withdraw-mode rows (1.1), BIRD CLI and vty-socket rows (1.3), plus tables for `driver.py` and the `bench.py` metrics. |
| Converged | Sink count | Sink count, then the DUT's FIB count; withdraw-all waits for the FIB to empty. zebra trails bgpd by tens of seconds at 1M routes, so without this `t_fib` was never seen. |
| Guest agent | — | Replies are written in a loop: a virtio console write takes at most 32 KiB, and longer replies were cut off on a loaded host. |

**First runs** (2026-12-20, `v4-1m-packed-1attr`, 1 feeder, kvm). The host
was carrying load 45-65 from other VMs, so these numbers are not
benchmarks yet:

* **A/A, frr-base twice, 3 reps:** all runs pass, but the spread is 24% on
  `cpu_s` and up to 88% on the time metrics. The 5% gate is not met, so
  `compare.py` reports INCOMPLETE. Redo it on a quiet host with `--cpus`.
* **BIRD parity:** bird2, bird3 and frr-base each reach 1M on the sink and
  0 after withdraw-all. In one round: FIB installed in 50 s for FRR (zebra), 20 s for
  bird2 and 12 s for bird3. RSS is 0.97 GB for bgpd plus 0.85 GB for zebra, against
  0.11 GB for bird2 and 0.22 GB for bird3. FRR sends ~140 UPDATEs to the sink and BIRD
  ~1900: about 7,000 prefixes per UPDATE against about 500.

### Step 2 — Layers A and B on master

* **Layer A:** §5.1, branch `perf/test-bestpath`. It is test-only, so every
  later branch rebases on it.
* **Layer B:** §5.2, `nix/bench/equiv.nix`. It must pass base vs base
  before any bgpd change; that run is what makes the harness trusted.

**As built (2026-12-22):**

* **Layer A:** `perf/test-bestpath` @ `795f9f7a56`, the rows of §5.1.
  It found two bgpd bugs, both now fixed on fork branches:
  * `bgp deterministic-med` no longer changed the winner. `83ad94694b`
    removed the `BGP_PATH_DMED_SELECTED` filter from the sorted insertion,
    so the MED-cycle winner depended on order with or without dmed.
    Fixed on `perf/fix-dmed` (`dd71ebcfdd`), which also adds the dmed
    rows. Step 5b's dmed rows need that branch.
  * `aspath_str2aspath()` left the cached hop count at 0, so the test
    builds paths with `aspath_add_seq()`. Fixed on `perf/fix-aspath-count`
    (`08a449b560`).
* **Layer B:** `nix/bench/equiv/` on `nix-flake` @ `b5d52a3807`; run with
  `nix run .#bench-equiv`. All 19 rows pass base vs base, and every RIB
  and FIB table hashes the same.
  * The "same sink UPDATE count" check in the unique-attrs row became a
    recorded value: base vs base gave 22 vs 18, because packing depends
    on timing.
  * Not covered yet: GR restart in progress, and the fast-path counters
    (they need Step 5).

Fork branches and draft PRs (2026-12-24):

| Branch | Head | Fork PR |
|---|---|---|
| `perf/fix-aspath-count` | `08a449b560` | #25 |
| `perf/test-bestpath` | `795f9f7a56` | #26 |
| `perf/fix-dmed` | `41794cbca6` | #27 |
| `perf/fix-usdt` | `8a529ae8c9` | none |
| `perf/harness` | `5d70d0f33f` | none |
| `perf/doc` | this branch | none |

### Step 3 — Profile and rank (no code, no tests)

* Run master on the §5.3 rows with `--perf`, and store the flamegraphs
  and a ranked table in frr-report `doc/bgp-perf.md`.
* Re-order Step 4 by measured share. Drop any item under 3% of bgpd CPU.

### Step 4a — per-AFI inline compare (`perf/table-hash`)

**Code:**
* `route_table_hash_cmp` and `prefix_hash_key` (`lib/table.c:33`,
  `lib/prefix.c`), and `bgp_pi_hash_cmp` (`bgpd/bgp_route.c:194`).
* Switch on `family` with an inline IPv4/IPv6 compare; every other family
  falls through to the generic code.

**Tests:** a table added to `tests/lib/test_table.c`, reusing its
`add_node` and `verify_*` helpers.

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | IPv4 /24 exact lookup | Add, then `route_node_lookup` | Same node |
| pos | IPv6 /48 exact lookup | | Same node |
| neg | Same address, different length | 10.0.0.0/8 vs /16 | Distinct nodes |
| neg | Default routes in v4 and v6 | 0.0.0.0/0 vs ::/0 | No cross-hit |
| neg | Absent prefix | | NULL |
| bound | /0, /32, /128 | | Found; distinct from their neighbours |
| bound | 1M random IPv4 prefixes | seeded | Every lookup hits; count = 1M |
| corner | Host bits beyond the length | 10.1.2.3/8 | Equals 10.0.0.0/8 after `apply_mask` |
| corner | EVPN and flowspec | | Same result as before (generic path) |
| corner | `bgp_pi_hash`: same peer, different add-path ID | | Distinct entries |

**Gate:**
* Layer A passes and Layer B is identical.
* Layer C shows a gain above the noise floor.
* No row regresses beyond 1.05×.

### Step 4b — intern reuse without an inbound route-map (`perf/attr-reuse`)

**Code:** `bgp_update()` (`bgpd/bgp_route.c:6113`, anchor `:6560`) and
`bgp_attr_intern()` (`bgpd/bgp_attr.c:1497-1670`).
* With no inbound route-map and no per-prefix modification, reuse the
  interned attr for every NLRI in the UPDATE. That skips the per-prefix
  `attrhash_cmp` and the sub-object refcount chain.
* Add an `attr_reuse_hit` debug counter.

**Tests:** new `tests/bgpd/test_attr_reuse.{c,py}`. It feeds UPDATE
buffers through `bgp_update()` with a stub peer, as
`test_unencodable_withdraw.c` does.

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | One UPDATE, no route-map | 1000 NLRI | `attrhash` count +1; refcnt = 1000; reuse hits = 999 |
| pos | Two UPDATEs, identical attrs | 2 × 1000 NLRI | One interned attr; refcnt = 2000 |
| neg | Route-map sets MED from a prefix match | | Reuse hits = 0; distinct attrs, as before |
| neg | Route-map that sets nothing | | Reuse hits = 0 (conservative) |
| neg | Malformed attr (treat-as-withdraw) | | No interned attr leaked; prefixes withdrawn |
| bound | Single NLRI | 1 NLRI | Reuse hits = 0; same result |
| bound | UPDATE at the 4096-byte limit | | All prefixes share one attr |
| corner | Announce and withdraw in one UPDATE | | Withdrawals unaffected |
| corner | Peer reset mid-UPDATE | | `attrhash` count back to its pre-test value |
| corner | `soft-reconfiguration inbound` | | Adj-RIB-In attr correct; refcnts balance after clear |

**Gate:** `v4-1m-packed-1attr` CPU ≤ 0.8× base, and `v4-1m-uniqattr` CPU
≤ 1.05× base.

### Step 4c — mempool for `bgp_path_info` and `bgp_dest` (`perf/mempool`)

Only if malloc is at least 5% of bgpd CPU in Step 3.

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Alloc and free 1M | | MTYPE counts back to 0 |
| neg | Double free | ASan build | Detected |
| bound | Pool grows past its first slab | | No failure; counts correct |
| corner | Free in reverse or random order | | RSS after ≤ 1.1× pre-alloc |

### Step 5 — opt-in fast path (`perf/fast-path`)

**5a. Knob and counters**

**Code:**
* The CLI `bgp bestpath fast-path` in `bgpd/bgp_vty.c`, next to
  `bgp deterministic-med`, plus the flag `BGP_FLAG_FAST_PATH` and its line
  in the config writer. bgpd's core config is still CLI-only (only the
  route-maps use northbound), so no callbacks are needed.
* For model parity, a `fast-path` leaf in `route-selection-options` in
  `yang/frr-bgp-common.yang:201`, alongside `deterministic-med`.
* Counters `fast_path_hit` and `fast_path_fallback[reason]` in
  `show bgp [vrf X] statistics json`.

**Tests:** a new topotest `tests/topotests/bgp_fast_path/`, with a
parametrized table and run in the topotest lab.

| Tag | Description | Input | Expected |
|---|---|---|---|
| pos | Enable | `bgp bestpath fast-path` | In running-config; JSON `fastPath: true` |
| neg | Default | — | Absent from config; counters 0 |
| neg | Disable after enable | `no bgp bestpath fast-path` | Removed; hit counter frozen |
| bound | Toggle with 10k routes loaded | | No route change; no session reset |
| corner | Enabled in one VRF only | | Default instance counters stay 0 |

**5b. Eligibility predicate and dispatch**

**Code:**
* `bgp_fast_path_eligible(bgp, dest, afi, safi, &why)` is a pure
  predicate, called from `bgp_process_internal()` (`:5490`) and exported
  for the unit test.
* **Stage 1:** eligible dests go through `bgp_process_early()` (`:5571`)
  with a shorter hold.
* **Stage 2,** only if stage 1 misses the churn target: run selection
  inline when the queue is empty.

**Tests:** rows added to `tests/bgpd/test_bestpath.c`.

| Tag | Description | State | Expected |
|---|---|---|---|
| pos | Plain unicast, knob on | No dmed, maxpaths 1, established | true |
| neg | Knob off | | false, `FP_OFF` |
| neg | deterministic-med without always-compare-med | | false, `FP_DMED` |
| neg | maximum-paths > 1 | | false, `FP_MPATH` |
| neg | Damping configured | | false, `FP_DAMP` |
| neg | `BGP_NODE_SELECT_DEFER` (GR or update-delay) | | false, `FP_DEFER` |
| neg | MPLS-VPN or EVPN SAFI | | false, `FP_SAFI` |
| neg | Dest already `PROCESS_SCHEDULED` | | false, `FP_QUEUED` |
| bound | deterministic-med **with** always-compare-med | | true |
| bound | maximum-paths exactly 1 | | true |
| bound | Meta-queue length 1 (stage 2 only) | | false |
| corner | Knob turned off while the dest is queued | | Stays queued; processed once |
| corner | `NHT_RESOLVED_NODE` set | | Early path as today; no double enqueue |

**Gate:**
* Layer B is identical with the knob on and off, and the counters match
  each row.
* Layer C: the churn row is ≤ 0.7× base, and the 4-feeder initial load is
  ≤ 1.05× base.

**5c. Remaining O(paths) passes.** Only if Step 3 shows them. The
candidates are the dmed pre-pass (`:3618`), the multipath pass (`:3999`),
and the holddown tail walk (`:3962`), which a tail pointer would remove.
* **Gate:** Layer A is unchanged in every order.
* **Extra row:** 255 paths with dmed, with a bound on the comparisons per
  insert.

**5d. Topotests**
* Run the BGP topotest subset with the knob forced on, through a conftest
  fixture.
* In `bgp_fast_path`, check that `show bgp ipv4 json` is identical with the
  knob on and off after the same feed.

### Step 6 — later

Encoded-attr cache, ZAPI batching or BGP NHGs, and I/O copy removal. Each
gets a short design note in this doc first, justified by the Step 3 data.

---

## 7. Critical files

| Area | Files |
|---|---|
| Import / best-path | `bgpd/bgp_route.c`: `bgp_update` 6113, `bgp_process_internal` 5490, `bgp_best_selection` 3584, `meta_queue_process` 5254, `bgp_process_queue_init` 5471 |
| Attributes | `bgpd/bgp_attr.c` 1497-1670, `bgpd/bgp_attr.h` 255-267 |
| Tables | `lib/table.c`, `lib/table.h`, `lib/prefix.c`, `bgpd/bgp_table.h` |
| Knob | `bgpd/bgp_vty.c`, `yang/frr-bgp-common.yang` (parity leaf only), `bgpd/bgpd.h` |
| Unit tests | `tests/bgpd/test_bestpath.{c,py}` and `test_attr_reuse.{c,py}` (new), `tests/bgpd/subdir.am`, `tests/lib/test_table.c`, `tests/topotests/bgp_fast_path/` (new), `nix/bench/tests/` (new) |
| Harness | `flake.nix`, `nix/derivation.nix`, `nix/lib.nix`, `nix/microvm/{default.nix,runner.py}`, `nix/bench/*` (new), `nix/README.md` |
| Reused | `microvmLib.mkLab`, the runner evidence/agent, the `frrLab.package` per-node option, `nix/labs/bgp-link-bandwidth/gobgp.nix` |

---

## 8. Verification

* **Harness:**
  * `nix flake check` passes, including `bench-smoke`.
  * `gen.py` is deterministic: same seed, same store hash.
  * A replayed set yields the expected prefix count on base.
  * An A/A run (base vs base, `--repeat 3`) is within ~5%. Otherwise fix
    pinning or host load first.
  * The BIRD DUT converges to the same sink count.
  * `nix fmt` is clean.
* **Layer A:** passes under `make check`.
* **Layer B:** passes for base vs base before any bgpd change, then for
  every candidate.
* **Layer C:** each row reports PASS or FAIL with medians and the noise
  floor. Results are copied to frr-report `doc/bgp-perf.md`.
* **Every `perf/*` branch:**
  * bgpd builds with `-Werror`;
  * checkpatch and clang-format are clean;
  * the relevant `bgp_*` topotests pass;
  * the branch's commit message quotes before and after numbers from layer C.

How each test table runs:

| Tests | Runner | Branch |
|---|---|---|
| 1.1-1.6 | `nix build .#checks.x86_64-linux.bench-unit` (pytest, no VM) | `nix-flake` |
| Smoke | `nix build .#checks.x86_64-linux.bench-smoke` (kvm) | `nix-flake` |
| 5.1, 5b | `make check` → `tests/bgpd/test_bestpath.py` | `perf/test-bestpath`, `perf/fast-path` |
| 4a | `make check` → `tests/lib/test_table.py` | `perf/table-hash` |
| 4b | `make check` → `tests/bgpd/test_attr_reuse.py` | `perf/attr-reuse` |
| 4c | `make check`, plus the ASan build | `perf/mempool` |
| 5a, 5d | topotest lab, `bgp_fast_path` | `perf/fast-path` |
| Layer B | `nix run .#bench-equiv` | `nix-flake` |
| Layer C | `nix run .#bench-bgp -- --scenario S --dut frr-base,frr-cand -- --override-input frr-bench-cand <ref>` | `nix-flake` |

---

## 9. Decisions (2026-12-20)

Defaults taken when Step 0 closed; any can be revisited.

| # | Question | Decision |
|---|---|---|
| 1 | Feeder for layer C | `replay.py` only; a sharpd feeder is deferred |
| 2 | Host noise | `--cpus` pinning plus the load guard; A/A noise must be < 5% before any layer C verdict counts |
| 3 | BIRD 3 | Both BIRD 2 (2.20.0) and BIRD 3 (3.4.0) from nixpkgs as reference DUTs |
| 4 | Doc format | Repo-only `.md` |
| 5 | Knob scope | Per instance (`bgp bestpath fast-path`) |
