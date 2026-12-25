# FRR upstream PRs

Updated 2026-12-25. **Next up is [fork #30](https://github.com/randomizedcoder/frr/pull/30) after [upstream #25087](https://github.com/FRRouting/frr/pull/25087) merges.** Check reviews and CI on the open PRs first.

## Submitted on 2026-12-25

All three targeted [FRRouting/frr master at `3212d00214`](https://github.com/FRRouting/frr/commit/3212d00214f4fb2cf0ed53d9195cccb2e5caffd3). Push review fixes to the corresponding `ready/` branch on `randomizedcoder/frr`. The original fork drafts retain the broader test suites and commit history.

| Fork | Upstream | Change | Submitted branch and tip |
| --- | --- | --- | --- |
| [#25](https://github.com/randomizedcoder/frr/pull/25) | [#25085](https://github.com/FRRouting/frr/pull/25085) | Cache the hop count when parsing an AS path from text | `ready/bgp-aspath-count` · [`f67beede10`](https://github.com/randomizedcoder/frr/commit/f67beede10e25b1db800f8c99b3b0b67d249fa63) |
| [#31](https://github.com/randomizedcoder/frr/pull/31) | [#25086](https://github.com/FRRouting/frr/pull/25086) | Keep debug output from changing a FlowSpec filter | `ready/bgp-pbr-const-debug` · [`26a1619342`](https://github.com/randomizedcoder/frr/commit/26a161934234237bfb8544c4ab885909a1759b55) |
| [#29](https://github.com/randomizedcoder/frr/pull/29) | [#25087](https://github.com/FRRouting/frr/pull/25087) | Match the protocol on withdrawal and free the empty entry hash | `ready/bgp-pbr-remove-protocol` · [`4b722b9e92`](https://github.com/randomizedcoder/frr/commit/4b722b9e923849ae204eb94d1ff2d80a417d42fa) |

## Next review

1. Check [open upstream PRs](https://github.com/FRRouting/frr/pulls?q=is%3Apr+is%3Aopen+author%3Arandomizedcoder) for review comments, failed jobs and changes to master. Update this file with merge commits or outstanding requests.
2. Check the Ubuntu 24.04 LTTng builds for [#25085](https://github.com/FRRouting/frr/actions/runs/51818624034/job/160200487223) and [#25086](https://github.com/FRRouting/frr/actions/runs/51818630666/job/160200455236). Both stopped before compilation when GitHub returned HTTP 503 downloading `SNMPv2-PDU` from `FRRouting/frr-mibs`. If either job is still failing for that reason, ask a maintainer for a rerun.
3. Once #25087 lands, confirm withdrawal sets `MATCH_PROTOCOL_SET` on current master. Start a fresh branch there and apply [the port-range fix](https://github.com/randomizedcoder/frr/commit/a1f5f2e74507726bb8f5e3e4cd2feeb739d30d65) from fork #30. The original branch also contains earlier ICMP and protocol changes.
4. Add a focused regression for two TCP destination ranges in one ipset. Withdrawing `<= 443` must leave only `<= 80`. Run the port cases before and after, check the diff against master, then prepare #30 for upstream review.

## Local test evidence

Each submission was tested separately under ASan and UBSan. The FlowSpec cases stub Zebra sends and verify bgpd state. They do not establish forwarding behavior.

| Upstream | Regression | Passing tests in `tests/bgpd` |
| --- | --- | --- |
| #25085 | AS path round-trip hop count failures fell from 76 to zero. | 583 |
| #25086 | The formatter changed protocol 0 to 6. With the fix it leaves the input unchanged. All four debug on/off combinations passed separately. | 583 |
| #25087 | Withdrawing TCP then UDP left two ipsets after each step. The fix leaves only UDP, then none. Five additional cases checked protocol selection and hash allocations. | 584 |

With both FlowSpec submissions applied locally, all 19 PBR cases passed. Seven of 13 additional port cases failed before the #30 fix and all 13 passed afterward.

## Other open reviews and follow-ups

- [#24715](https://github.com/FRRouting/frr/pull/24715) shares its branch with [fork #23](https://github.com/randomizedcoder/frr/pull/23). Check the requested changes and CI before following up. Hold [fork #28](https://github.com/randomizedcoder/frr/pull/28) because both touch ICMP expansion.
- [#24533](https://github.com/FRRouting/frr/pull/24533) and [#24057](https://github.com/FRRouting/frr/pull/24057) are existing OSPF and IS-IS reviews. Check the failing jobs and the IS-IS configuration feedback.
- Keep [#26](https://github.com/randomizedcoder/frr/pull/26) on the fork. For [#27](https://github.com/randomizedcoder/frr/pull/27), isolate the deterministic MED fix and four-router regression. Revisit [#32](https://github.com/randomizedcoder/frr/pull/32) after protocol and port withdrawal are fixed upstream.
