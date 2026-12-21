# nix/bench/scenarios.nix
#
# Layer C scenarios (plan doc §5.3) as plain data. Per scenario:
#
#   set      gen.py arguments of each feeder's stream; asn and nexthop are
#            added per feeder (./bgp/default.nix)
#   feeders  feeder count; every feeder announces the same set
#   churn    prefixes feeder1 withdraws and then re-announces (0: none);
#            a subset of the set only for a single prefix length
#   timeout  seconds each phase may take
#   dutMem / sinkMem   guest memory in MiB
#   rows     compare.py rows: metric, kind (gain | noregress), bound
#            (inclusive ratio cand/base), reps, description
#
# Only smoke-10k and the v4-1m rows exist so far; the rest of §5.3 follows
# when a step needs it.

let
  cpu = kind: bound: description: {
    metric = "cpu_s";
    inherit kind bound description;
    reps = 5;
  };
in
{
  smoke-10k = {
    set.count = 10000;
    feeders = 1;
    churn = 1000;
    timeout = 180;
    dutMem = 1536;
    sinkMem = 1024;
    rows = [ ];
  };

  v4-1m-packed-1attr = {
    set.count = 1000000;
    feeders = 1;
    churn = 100000;
    timeout = 900;
    dutMem = 6144;
    sinkMem = 3072;
    rows = [
      (cpu "gain" 0.8 "1 feeder, initial load, after the intern-reuse work")
    ];
  };

  v4-1m-single = {
    set = {
      count = 1000000;
      per-update = 1;
    };
    feeders = 1;
    churn = 100000;
    timeout = 1200;
    dutMem = 6144;
    sinkMem = 3072;
    rows = [
      (cpu "noregress" 1.05 "one prefix per UPDATE: per-UPDATE overhead")
    ];
  };

  v4-1m-uniqattr = {
    set = {
      count = 1000000;
      attr-sets = 1000000;
    };
    feeders = 1;
    churn = 100000;
    timeout = 1200;
    dutMem = 6144;
    sinkMem = 3072;
    rows = [
      {
        metric = "updates_out";
        kind = "noregress";
        bound = 1.0;
        reps = 5;
        description = "unique attrs: no more UPDATEs to the sink";
      }
      (cpu "noregress" 1.0 "unique attrs: worst case for interning")
    ];
  };
}
