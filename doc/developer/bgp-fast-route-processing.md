# BGP Route Processing Performance: BIRD vs FRR, and a Design to Beat BIRD

*Status: high-level design. No detailed design, no code, no measurements yet.
All file and line references are against FRR `nix-flake` @ `094d9a680d` and the
BIRD checkout in `~/Downloads/bird` unless noted. Line numbers drift; the
anchor is the function or struct name.*

---

## 1. Why BIRD is fast

BIRD's speed is not one clever trick; it is the compounding of a dozen
deliberate design choices. The most important ones, in rough order of impact:

### 1.1 The master table is a hash, not a trie

BIRD stores all routing tables (the master table and every per-protocol
internal table) in a *hash table* keyed by the whole prefix, not a radix/patricia
trie:

* `struct fib` / `struct fib_node` — `nest/route.h:61` / `nest/route.h:42`
* `fib_find()` — `nest/rt-fib.c:266` — O(1) chained lookup, dispatch on net
  type, then an *inline, per-type* compare via the `FIB_FIND(f, a, ip4)` macro
  (`nest/rt-fib.c:216`). No comparison callbacks, no `memcmp` on a generic
  union, no function pointer per step.
* `fib_get()` — `nest/rt-fib.c:325` — find-or-create, allocates from a
  **slab** (`f->fib_slab`) for fixed-size node types.
* Rehashing is incremental and bounded: `fib_rehash()` — `nest/rt-fib.c:171`;
  load factor is kept between N/5 and 2N by construction.

A radix trie is only kept where it is *actually needed*: longest-prefix match
for things like the hostcache dependency index and flowspec checks
(`struct f_trie`, referenced from `struct rtable` — `nest/route.h:167`).
Exact-match insert/lookup — the operation that dominates UPDATE processing —
never touches the trie.

### 1.2 Flat, tiny per-prefix records with best-first ordering

* Each prefix owns one `struct network` (`nest/route.h:228`) that holds a
  singly-linked list of `struct rte` (`nest/route.h:261`) — 7 machine words,
  56 bytes: `next, net, src, sender, attrs, id+flags+pflags, lastmod`.
* The **best route is always at the head** of the list. Best-path maintenance
  is `rte_recalculate()` — `nest/rt-table.c:1306` — which implements four
  cheap cases instead of a full re-scan:
  1. new route better than head → link at head (O(1));
  2. old head removed → scan the (usually short) list, elect new best, relink
     at head;
  3. new non-best route → link at the last-touched position (O(1));
  4. non-best route removed → nothing to do.
  `rte_better()` (`nest/rt-table.c:709`) is a plain function pointer call
  into the protocol (BGP: `bgp_rte_better()` — `proto/bgp/attrs.c:2184`).

### 1.3 Attribute de-duplication with refcounts (one hash, flat)

* All route attributes are interned: `rta_lookup()` — `nest/rt-attr.c:1268`
  hashes the *normalized* attribute set (`ea_normalize`) and returns a shared,
  refcounted `struct rta` (`nest/route.h:455`). Identical UPDATE payloads from
  many prefixes collapse to a single allocation.
* Per UPDATE packet, the intern happens **once**: `bgp_rte_update()` —
  `proto/bgp/packets.c:1604` — caches `s->cached_rta` for the first prefix of
  the packet and each subsequent prefix only does `rta_clone()`
  (refcount++). One UPDATE carrying 100 prefixes costs exactly one
  `rta_lookup` and 100 integer increments.

### 1.4 Arena (linear pool) allocation on every hot path

* Packet parsing runs in `tmp_linpool`, reset by `tmp_flush()`
  (`lib/birdlib.h:93`) once per event-loop iteration.
* Table updates run in `rte_update_pool`, flushed when the (recursive)
  update nesting count hits zero — `nest/rt-table.c:1612`.
* `bgp_rx_update()` — `proto/bgp/packets.c:3302` — frames the parse arena with
  `lp_save()/lp_restore()` and uses `setjmp` for error handling. In steady
  state (attr-cache hit, prefix already present) the per-prefix happy path
  performs **no heap allocation at all** — slab/linpool bump allocation covers
  the miss cases.

### 1.5 Single-threaded core = no locks, no atomics

Route processing, filters, table updates, and announcements to all protocols
happen sequentially in one event loop. Refcounts are plain integers. There is
no locking anywhere in the table machinery — correctness comes from the
single-writer discipline, not mutexes. (The kernel sync protocol `krt` runs in
the same process too — see §1.8.)

### 1.6 The import path is one straight line

`bgp_rx_update()` → `bgp_decode_attrs()` (`proto/bgp/attrs.c:1475`) →
`bgp_decode_nlri_ip4()` (`proto/bgp/packets.c:1738`) → per-prefix
`bgp_rte_update()` → `rte_update3()` → `rte_update2()`
(`nest/rt-table.c:1657`) which synchronously:

1. runs the import filter (`f_run`),
2. interns the rta,
3. looks up/creates the `net` (`net_get()`),
4. `rte_recalculate()` — insert + best-path + announce.

No queues, no wake-ups, no deferred second pass (in the default
configuration — see the caveat below): the announcement to subscribed
channels happens inside the same call via `rte_announce()`
(`nest/rt-table.c:1143`), which notifies only channels whose best route
actually changed (`RA_OPTIMAL` mode — `nest/route.h:288`).

*Caveat:* BIRD can defer too. When a channel is configured with import
limits or BMP pre-policy capture, `rte_update3()` short-circuits into the
channel's internal `in_table` via `rte_update_in()` (`nest/rt-table.c:3189`)
and re-imports asynchronously; export limits similarly maintain a per-channel
`out_table` (an Adj-RIB-Out of un-serialized rtes). This costs BIRD its fast
path — and is the configuration most comparable to FRR's always-on model of
Adj-RIB-In bookkeeping in `bgp_update()`.

### 1.7 Export: attribute-keyed buckets + free packing

BGP export does not store a serialized Adj-RIB-Out. Instead:

* On a best-path change, `bgp_rt_notify()` — `proto/bgp/attrs.c:2104` —
  computes the final attribute set and appends the prefix to a **bucket**
  keyed by the `ea_hash` of the encoded attributes: `bgp_get_bucket()` —
  `proto/bgp/attrs.c:1669`, `struct bgp_bucket` — `proto/bgp/bgp.h:481`,
  per-channel bucket hash — `proto/bgp/bgp.h:446`.
* TX drains a bucket and packs as many prefixes as fit into one UPDATE, all
  sharing a single encoded attribute block (`bgp_create_update()` —
  `proto/bgp/packets.c:3111`, encoder `bgp_encode_nlri_ip6()` —
  `proto/bgp/packets.c:1786`). Attribute bytes are written once per *bucket*,
  not once per prefix.
* Initial sync (feeding) iterates the master table in place via
  `rt_feed_channel()` — `nest/rt-table.c:3109` — with a FIB iterator, no
  snapshot copies.

This is the dual of the receive fast path: many prefixes in = one attr parse;
many prefixes out = one attr encode.

### 1.8 Nexthop/recursive resolution stays in-process

The per-table `struct hostcache` (`nest/route.h:233`) keeps a hash of
hostentries for nexthops, plus a trie of prefixes that can possibly affect
them. When the table changes, `rt_next_hop_update()` (`nest/rt-table.c`)
walks only the affected hostentries. Kernel programming (krt) is another
protocol in the same process — no IPC per route.

---

## 2. How FRR does it today

FRR's bgpd is far more feature-rich (update groups, add-path, EVPN, VPN,
flowspec, BMP, damping, conditional advertisement, VRFs, ...), and the price is
a pipeline with more steps per prefix, generic (non-specialized) containers,
and heavier per-object bookkeeping.

### 2.1 Containers

* The RIB trie is a hybrid: a patricia trie for LPM plus a hash index for
  exact match — `route_node_get()` — `lib/table.c:302`, with
  `rn_hash_node_find()` — `lib/table.c:34` (the exact-match fast path was
  already added, mirroring BIRD's insight). But the hash uses generic key/cmp
  function pointers (`prefix_hash_key` — `lib/prefix.c:1397`,
  `prefix_cmp`) rather than per-AFI inline compare, and every node is
  (**refcounted** (`route_lock_node()`/`route_unlock_node()` — `lib/table.h:253`,
  a plain increment, since bgpd table mutation is single-threaded). The lock
  still costs a second cache-line touch and a lock/unlock pair per hop, and
  delays node destruction via `route_node_delete()`.
* Each trie node has a wrapped `struct bgp_dest` (`bgpd/bgp_table.h:75`) with
  flags, version, label, adjacency rb-tree root, etc. — ~120 bytes before the
  prefix even exists.
* Per prefix, the list of paths is `struct bgp_path_info`
  (`bgpd/bgp_route.h:325`) — roughly 30 words, doubly-linked, plus a hash
  linkage (`pi_hash_link`) into the table's `pi_hash` (`bgpd/bgp_route.h:849`)
  used by `bgp_update()` to find the previous path from the same peer
  (`bgp_pi_hash_find()` — `bgpd/bgp_route.c:6272`, cmp at
  `bgpd/bgp_route.c:194`).

### 2.2 The import pipeline

Packet path (multi-threaded, queue-hopping):

1. **I/O pthread** (`bgp_pth_io`, created in `bgpd/bgpd.c:9684`) reads
   sockets into a per-connection ring buffer, wraps complete messages as
   `stream` objects under `connection->io_mtx`, pushes the connection onto
   `bm->connection_fifo`, and schedules `bgp_process_packet` on the main
   loop (`bgp_process_reads()` — `bgpd/bgp_io.c`).
2. **Main thread** `bgp_process_packet()` (`bgpd/bgp_packet.c:4150`)
   processes at most `BGP_PACKET_PROCESS_LIMIT` (= 100, `bgpd/bgp_io.h:13`)
   packets per event in total — and per connection only `rpkt_quanta`
   packets (default `BGP_READ_PACKET_MAX` = 10, `bgpd/bgp_io.h:12`, set at
   `bgpd/bgpd.c:4190`) — then yields.
3. `bgp_update_receive()` (`bgpd/bgp_packet.c:2407`) parses attributes
   (`bgp_attr_parse`) and NLRI, then per prefix calls `bgp_nlri_parse_ip()`
   (`bgpd/bgp_route.c:8741`) → `bgp_update()` (`bgpd/bgp_route.c:6113`) —
   a ~1100-line function doing adj-rib-in bookkeeping, `pi_hash` lookup,
   AS-path/loop checks, route-map application, attr re-intern, path
   replacement, and finally `bgp_process()` — but *not* best-path selection.
4. `bgp_process()` / `bgp_process_internal()` (`bgpd/bgp_route.c:5490`)
   **defers**: it moves the path to the head of the dest's list, and queues
   the dest on a per-instance meta-queue (`struct meta_queue` —
   `bgpd/bgp_route.h:671`), serviced by a work queue
   (`bgp_process_queue_init()` — `bgpd/bgp_route.c:5472`, note the 50 ms hold
   and 50 ms yield) via `meta_queue_process()` (`bgpd/bgp_route.c:5254`).
5. `bgp_process_main_one()` (`bgpd/bgp_route.c:4409`) runs
   `bgp_best_selection()` (`bgpd/bgp_route.c:3584`) — a full scan of the
   per-prefix path list — then `subgroup_process_announce_selected()`
   (`bgpd/bgp_route.c:4055`), zebra advertisement via a third queue
   (`bgp_handle_route_announcements_to_zebra()` — `bgpd/bgp_zebra.c:1887`,
   1000 routes per batch), and update-group packet generation.

### 2.3 Attributes

`bgp_attr_intern()` (`bgpd/bgp_attr.c:1497`) interns the ~150+ line
`struct attr` into a single global `attrhash` (`bgpd/bgp_attr.c:1219`), but
first interns *each* sub-object separately (aspath, community, two ecommunity
flavors, lcommunity, cluster, transit, AIGP, encap, EVPN overlay, SRv6, NHC,
LS-attr...). A recent optimization — `attr_intern_reuse`
(`bgpd/bgp_route.c:8762` sets the anchor; the fast path in
`bgpd/bgp_attr.c:1663`) — memoizes intern results for repeated identical
attrs within one packet, which is the same trick as BIRD's `s->cached_rta`
(`proto/bgp/packets.c:1604`), and it shows FRR is already being pushed in
this direction.

### 2.4 Export

FRR's equivalent of BIRD's buckets is the update-group/subgroup machinery:
subgroups aggregate peers with identical outbound policy
(`struct update_subgroup` — `bgpd/bgp_updgrp.h:164`); per-subgroup
`bgp_advertise_attr` hashing (`bgp_advertise_attr_intern()` —
`bgpd/bgp_advertise.c:100`) groups prefixes by attribute so packet generation
(`bgpd/bgp_updgrp_packet.c`) can share attribute blocks. This is conceptually
equal to (or better than) BIRD's per-channel bucket queue — the design below
keeps it — but today each advertisement also maintains per-dest Adj-RIB-Out
rb-tree entries (`struct bgp_dest::adj_out` — `bgpd/bgp_table.h:75`),
per-packet streams are copied between subgroup work/scratch buffers, and
generate with per-peer attr vector fixups (`bpacket_attr_vec_arr` —
`bgpd/bgp_updgrp.h:84`).

### 2.5 Process split

bgpd ↔ zebra are separate processes: every FIB change is a serialized ZAPI
message (`zclient_route_send()` — `lib/zclient.c:974`), with per-route
allocation in the marshalling code, bounded by the 1000-route batch above.

### 2.6 Net assessment

Per received prefix, FRR does (compared to BIRD): two extra queue hops with
scheduling latency (per-dest, per-instance), a full best-path re-scan per
processed dest, refcounted trie nodes touched twice per hop, generic
hash/rbtree compares, 10+ sub-object intern calls, stream copies, and IPC
serialization. BIRD does: hash lookup, list splice, two refcount increments,
one announce to buckets. That is the gap — a constant factor per prefix,
amplified over millions of prefixes.

---

## 3. High-level design: an FRR data plane that beats BIRD

Goal: ingest/turn routes at ≥ 1M UPDATEs/sec and > 5M-route RIBs on commodity
server CPUs, converging Adj-RIB-In → Loc-RIB → Adj-RIB-Out → kernel faster
than BIRD, while preserving FRR feature semantics (route-maps, update groups,
add-path, damping, VRFs). Phases are independently landable.

### Phase 0 — Make the existing fast path measurable

* Benchmarks first (they will also validate later phases): adj-rib-in
  ingest rate, dests/sec through the process queue, end-to-end convergence
  time, peak RSS, cache-miss counters via `perf`. The existing
  `result-b*`/`result-borrir-*` runs and nix labs are the starting point.
* Rework the process queue timing (`bgpd/bgp_route.c:5483-5485`): the 50 ms
  *first-run* hold exists to keep CLI/timer fairness when the queue wakes;
  the 50 ms yield bounds the main-loop slice. Make both adaptive (yield only
  when the loop is starved, drop the initial hold under burst), gated on
  measurements, with the conservative defaults kept configurable.

### Phase 1 — Per-prefix hot-path specialization (no architecture change)

1. **Specialize the RIB hash per AFI** the way `FIB_FIND(f, a, ip4)` does
   (`nest/rt-fib.c:216`): per-family inline compare (compile-time selected
   via `switch` on `table->afi`), removing the generic key/cmp function
   pointers from `rn_hash_node`/`pi_hash` lookups — the `bgp_pi_hash_cmp()`
   prefix walk (`bgpd/bgp_route.c:194`) and `prefix_hash_key()` each
   re-derive the family from the key on every call.
2. **Arena-allocate the parse** per received UPDATE: route the temporary
   `struct attr`, `bgp_path_info_extra`, temporary lists in `bgp_update()`
   to a per-event-loop linpool flushed per packet batch (the
   `attr_intern_reuse` anchor already gives one home for such a pool).
3. **Intern once per packet**: extend `attr_intern_reuse` so that the
   common case (same attr, many prefixes in one UPDATE) does zero hash
   lookups and zero sub-object interning for every prefix after the first —
   pure pointer reuse with refcount bumps (mirror of BIRD's
   `s->cached_rta` / `rta_clone()` pair at `proto/bgp/packets.c:1621-1640`).

### Phase 2 — Synchronous best-path fast path (the big win)

Introduce an *inline* update path that runs, within the packet-processing
event, the full sequence: insert path → best-path → announce-queue, and only
falls back to the meta-queue/work-queue when:

* the event loop has exceeded its time slice (batch/coalescing mode), or
* policy features that need deferral are configured (damping, update-delay,
  SELECT_DEFER, EOIU semantics).

Key pieces:

1. **Incremental best-path selection** in `bgp_best_selection()`: implement
   BIRD's four cases (new-better-than-head → O(1) promote; old-head-removed
   → scan-and-elect; non-best insert; non-best delete → no-op) on the
   existing `struct bgp_path_info` list, using `bgp_path_info_cmp()` as the
   comparator. Full re-scan only when the incremental cases cannot decide
   (multipath changes, IGP metric changes, `bgp_bestpath_compare_two_...`
   requirements, e.g. deterministic MED ordering).
2. **In-place announce**: with the new best path already selected, call the
   subgroup announcement and zebra-queue steps directly (both are already
   queue-bounded downstream), instead of bouncing through the
   meta-queue → work-queue → re-lookup of the dest.
3. **Prefix aggregation during bursts**: keep the existing per-dest
   coalescing flags (`BGP_NODE_PROCESS_SCHEDULED`) as the *only* dedup
   mechanism, but coalesce at batch granularity (per event-loop slice) rather
   than per timer wake.

This removes the two scheduling hops (and their latency and memory traffic)
for the overwhelmingly common steady-state case, which is exactly the workload
where BIRD wins today. The work queue remains for backpressure — BIRD has
nothing comparable, and keeping it is a *feature* for overload conditions.

### Phase 3 — Export packing that goes beyond BIRD's buckets

1. **Encoded-attribute blob cache**: key an encoded attribute-block cache on
   the interned `struct attr *` (plus subgroup policy version). When
   generating packets, reuse the encoded blob bytes across prefixes in the
   same subgroup bucket (BIRD does this per bucket flush;
   we can do it across bucket flushes too, since attr objects are
   deduplicated process-wide). This amortizes encoding to *once per unique
   attribute set per policy version*, not once per packet.
2. **Attr-vector fixups stay, but in the cache**: the per-peer rewrite
   vectors (`bpacket_attr_vec_arr` — `bgpd/bgp_updgrp.h:84`) become overlays
   on the cached blob instead of regenerating streams.
3. **Bucket-first Adj-RIB-Out**: keep Adj-RIB-Out per subgroup as a
   (prefix → bucket) mapping (the current `adj_out` rb-tree becomes the
   per-subgroup bucket lists, closer to `bgp_get_bucket()` —
   `proto/bgp/attrs.c:1669`), so `clear soft out`/refeeds regenerate
   packets from buckets, not from per-dest tree walks.

### Phase 4 — Zero-copy I/O and a batched zebra path

1. **Single-buffer receive**: replace the ring-buffer → stream copy pipeline
   in `bgpd/bgp_io.c` with length-delimited scanning over one large receive
   buffer per connection (io_uring-friendly), parse UPDATE headers in place,
   and hand the main loop *offsets*, not copies.
2. **Batch ZAPI route messages**: add a route-delta batch message to
   `zclient` (N routes per message, similar in spirit to what
   `bgp_handle_route_announcements_to_zebra()` already bounds at 1000) and
   marshal it directly from a per-event-loop arena, so the common case of
   "10k prefixes changed, 3 distinct nexthops" is three labels of work in
   zebra, not 10k messages.
3. **Async (optional) zebra serialization**: overlap ZAPI marshalling with
   the next event-loop slice using the existing pthread infra — something
   BIRD's single thread fundamentally cannot do. This is where FRR can pass
   BIRD on convergence benchmarks rather than just match it.

### Phase 5 — Memory layout

* Slab-allocate `bgp_dest`, `bgp_path_info`, and `struct attr`
  (fixed-size classes per variant, à la `fib_slab` — `nest/rt-fib.c:325`)
  to kill malloc contention and improve locality; per-table slabs make
  RIB teardown O(table).
* Keep the attr refcount model; shrink `struct bgp_path_info` by moving
  rarely used state behind `->extra` (already the pattern) and audit hot
  fields' order so one cache line covers `next/prev/attr/peer/flags`.

### Guardrails / invariants

* RCU readers (e.g. zebra-facing snapshots, BMP, vtysh `show`) must keep
  working; the single-writer main thread remains the sole mutator, which the
  current code already assumes.
* All current policy features must have deterministic answers on whether they
  force the slow path (`bgp_damp_info`, update-delay, GR/LLGR deferral,
  SELECT_DEFER, EOIU markers) — the fast path must be *strictly* a
  replacement of scheduling, not of semantics.
* Telemetry: counters for fast-path vs deferred-path decisions, per-AFI
  ingest rates, bucket cache hit ratios — exported via the existing
  `bgp_process_*` counters and SNMP.

---

## 4. Why this should beat BIRD, not just match it

| Axis | BIRD | FRR (proposed) |
| --- | --- | --- |
| Exact-match lookup | per-type inline hash | per-AFI inline hash (same) |
| Best path | 4-case incremental (`bgp_rte_recalculate()` fallback for deterministic MED — `proto/bgp/attrs.c:2421`) | 4-case incremental (same) + ordered full-rescan fallback for multipath/deterministic-MED corner cases |
| Attr handling | one intern per packet | one intern per packet + process-wide encoded-blob cache (fewer encodes than BIRD per TX) |
| Export grouping | per-channel buckets | update groups: same attr packing, *across peers* — fewer encodes still |
| Overload behavior | none (single loop) | work-queue coalescing + batch mode (feature) |
| Kernel sync | in-process krt | batched ZAPI + overlapped serialization (parallelism BIRD cannot do) |
| Threading | 1 core | main + I/O + serialization pipelines |

The single-writer data plane gives the same cache and lock behavior as BIRD's
event loop; the multi-threaded I/O and serialization edges are where FRR's
architecture — today a tax — becomes a dividend.

---

## 5. Open questions for the detailed design

1. Interaction of the inline fast path with `bgp_process_early` / the
   early-queue NHT dependency processing (`bgpd/bgp_route.c:5285`).
2. Whether `struct bgp_path_info` can move to singly-linked best-first lists
   (BIRD-style) or whether the double-link + `pi_hash` must stay for
   add-path/BMP remove paths.
3. Encoded-blob cache invalidation policy for subgroup policy changes
   (join/leave events in `bgpd/bgp_updgrp.c:1920`).
4. ZAPI batch message design (schema versioning, zebra-side application
   rate, interaction with `zebra_announce_early_head` priority).
5. Migration/rollout: feature-flag (`bgp fast-path` knob) or unconditional
   after topotest coverage; which topotests encode the relevant burst
   behavior (`result-b*` runs suggest the lab already exists).
