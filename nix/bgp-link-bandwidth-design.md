# FRR and GoBGP link bandwidth lab

Status: implemented for x86_64 Linux in `labs/bgp-link-bandwidth/`.

Build a reproducible two-node BGP lab using the repository's `flake.nix`
and small modules under `nix/`. Use `microvm.nix` with the paired QEMU
guest pattern already used in `~/Downloads/xtcp2`. GoBGP originates two
routes in AS 65001; FRR in AS 65002 receives them and exposes their link
bandwidth extended communities through `vtysh`.

| Prefix | Requested bandwidth | GoBGP input in bytes/s |
| --- | --- | --- |
| `5.5.5.0/24` | Original 6 Gbit/s, `LB:65001:750000000` | `750000000` |
| `6.6.6.0/24` | 200 Gbit/s | `25000000000` |

The same microVM topology supports interactive inspection and an automated
check. These are advertised bandwidth attributes, not VM throughput targets.

The initial acceptance criterion is BGP interoperability: an established
session, two accepted prefixes, the expected next hop and AS path, and the
expected bandwidth community on each route. One path per prefix does not
demonstrate weighted ECMP or bandwidth enforcement. Forwarding to either prefix
is outside the initial scope.

## Topology

```text
GoBGP microVM                             FRR microVM
AS 65001                                  AS 65002
192.0.2.1/30 ------ QEMU dgram link ------ 192.0.2.2/30
router ID 192.0.2.1                        router ID 192.0.2.2
gobgpd, gobgp                             zebra, bgpd, vtysh
       -- 5.5.5.0/24, 6 Gbit/s ----------->
       -- 6.6.6.0/24, 200 Gbit/s --------->
```

Use TCP port 179 inside the guests. Connect their virtio-net devices with
one QEMU `-netdev dgram` pair using Unix sockets in a short per-run directory,
following xtcp2's LACP pair example. This requires no host TAP device,
bridge, root privileges, or external BGP peer. Control each guest through
its own virtio command channel and QMP socket, retaining serial boot logs.
Bind BGP to the addresses above, allow TCP 179
on the lab interface, and bind GoBGP's gRPC management endpoint to guest
loopback only. Execute `gobgp` inside its guest.

Two microVMs provide ordinary interfaces, service users, capabilities, and
writable `/run` directories. FRR runs with zebra so next-hop reachability
uses its normal connected-route machinery. The test needs no host routing
changes or manual daemon startup. Use a small paired launcher for both
modes, following xtcp2's `mkVm.nix`, `mkVmCheck.nix`, and paired runner in
`nix/microvms/lib.nix`. Adapt those patterns into this repository rather
than importing xtcp2 by an absolute path. Use QEMU with KVM initially on
`x86_64-linux`, with software emulation available through `--accel tcg`.
Add an aarch64 runtime target after validating its device and
console configuration; retain the flake's existing aarch64 build outputs.

Share `/nix/store` read-only through 9p as in xtcp2. Give each guest its own
writable runtime state, socket paths, and console log. The launcher must
start both guests, wait for their consoles and network, and shut down both
on exit or timeout. Allocate no fixed host TCP console ports. The
[microvm.nix interface documentation](https://microvm-nix.github.io/microvm.nix/interfaces.html)
describes managed interfaces; the paired dgram link is supplied through
QEMU extra arguments, as in xtcp2, rather than assuming a dgram interface type.

## Bandwidth representation

`LB` identifies the BGP link bandwidth extended community. It is distinct
from a large community even though both can be displayed with three
colon-separated components. Its ASN field is 16 bits; 65001 fits.
The bandwidth is an IEEE 754 binary32 value in **bytes per second**:

```text
750000000 bytes/s * 8 = 6000000000 bits/s = 6 Gbit/s
25000000000 bytes/s * 8 = 200000000000 bits/s = 200 Gbit/s
```

For `5.5.5.0/24`, the expected FRR display is
`LB:65001:750000000 (6.000 Gbps)`, as defined
by [`ecommunity_lb_str`](../bgpd/bgp_ecommunity.c) and the existing
[link bandwidth fixtures](../tests/topotests/bgp_link_bw_ip/r1/bgp-route-1.json).
The original 750000000 is exactly representable as binary32. The 200 Gbit/s
input rounds to **24999999488 bytes/s**, so the expected FRR display for
`6.6.6.0/24` is `LB:65001:24999999488 (200.000 Gbps)`. This is
199999995904 bits/s, just 4096 bits/s below the requested value. Generate
test expectations by binary32 conversion, retaining the requested value
separately; do not require the unrepresentable integer in the received RIB.
Leave `disable-link-bw-encoding-ieee` and `extended-link-bandwidth` disabled;
ordinary IEEE encoding can represent this magnitude. The local decoder
returns `uint64_t` after conversion from float, so it does not impose a
32-bit integer byte-rate limit. The local manual's stated 25 Gbps limit
does not describe this decoder; exercise the 200 Gbit/s receive path in
the test rather than changing encoding based on that text. See the local
[FRR BGP documentation](../doc/user/bgp.rst).

GoBGP serializes the ASN and binary32 bandwidth into an eight-byte link
bandwidth extended community. Its CLI uses an `lb` attribute parser.
See the upstream [packet implementation](https://github.com/osrg/gobgp/blob/master/pkg/packet/bgp/bgp.go)
and [CLI implementation](https://github.com/osrg/gobgp/blob/master/cmd/gobgp/global.go).
GoBGP 4.10.0 has an inconsistent argument-count check in that parser.
The lab applies `gobgp-lb.patch` to the CLI package and adds a regression
test for both bandwidths, their serialized encoding, and invalid argument
counts. The daemon package is unchanged.

## Nix module structure

Keep `flake.nix` as wiring, following the existing `ctx` pattern:

```text
flake.nix
nix/
  bgp-link-bandwidth-design.md   this design
  labs/
    bgp-link-bandwidth/
      default.nix               assemble microVMs, runner, app and check
      topology.nix              addresses, ASNs and two route records
      microvm.nix               shared guest constructor and QEMU devices
      frr.nix                   FRR guest services and configuration
      gobgp.nix                 GoBGP guest services and route injection
      runner.py                 paired launch, command channels and cleanup
      agent.py                  guest command execution over virtio serial
      gobgp-lb.patch            pinned CLI argument-count correction
      gobgp_lb_test.go          CLI parser and serialization regression test
      test.py                   convergence, attributes and withdrawal
```

`default.nix` accepts `{ ctx, frr, microvm, nixpkgs }`. Construct each guest
with `nixpkgs.lib.nixosSystem`, importing `microvm.nixosModules.microvm`
and the appropriate node module. Select `microvm.hypervisor = "qemu"` and
obtain each guest's `config.microvm.declaredRunner`. Node modules receive
the shared topology and explicit package arguments. Use the FRR derivation already constructed
by `nix/derivation.nix`; do not build a second FRR source tree or use the
distribution FRR binary by accident.

The current lock pins Nixpkgs revision
`3ec636362e1816bc2f0888fa0fa2c69f1bc9e504`. It provides GoBGP 4.10.0 as
two packages: `pkgs.gobgpd` for the daemon and `pkgs.gobgp` for the CLI.
Pass both from the existing pinned package set. Add the `microvm` input
with `url = "github:astro/microvm.nix"` and
`inputs.nixpkgs.follows = "nixpkgs"`, as in xtcp2. Lock that input, preferably
starting from xtcp2's known revision, while preserving existing FRR inputs.
The implemented input pins revision
`4876e2ae2de6ce225f4ccf664ae441128aa3f03a`: xtcp2's earlier revision
references an initrd option removed by FRR's Nixpkgs pin. No dependency
on the sibling checkout remains in the lab.

The pinned NixOS FRR service expects `libexec/frr/frrinit.sh`, while this
repository installs `bin/frrinit.sh`. The lab therefore supplies explicit
systemd units for zebra and bgpd, referencing the existing repository
derivation directly, and provides the FRR users and runtime directory.
Shared FRR build flags remain unchanged. The source filter also removes
Git metadata so `path:.` builds include new lab files without triggering
development checks that require Git inside the hermetic FRR build.

Expose these proposed outputs:

| Output | Purpose |
| --- | --- |
| `packages.bgp-link-bandwidth` | Paired microVM launcher and guest closures; building does not boot guests |
| `apps.bgp-link-bandwidth` | Interactive paired lab with a guest command prompt |
| `apps.test-bgp-link-bandwidth` | Fresh bounded run with assertions and evidence directory |
| `checks.bgp-link-bandwidth` | Automated run inside a KVM-enabled build sandbox |

The check declares `requiredSystemFeatures = [ "kvm" ]`, following xtcp2's
cached guest-check pattern. A successful package build is not a runtime
test pass. Keep the Python assertions independent of a NixOS test-driver
API: invoke guest commands through the runner's virtio command protocol.

Import the lab once in the flake's per-system `let` and reference its
attributes in the outputs. Keep configs and orchestration in the lab
directory. The existing source filter excludes `nix/`, so editing the lab
does not invalidate the FRR source build. Add a target and module-map
entry to `nix/README.md` when these outputs are implemented.

## FRR configuration

Enable bgpd through the guest service and retain zebra. Use an explicit
inbound prefix filter and outbound deny policy, so eBGP policy behavior
is deterministic without disabling `bgp ebgp-requires-policy` globally.
Generate this configuration from `topology.nix`:

```text
hostname frr
log stdout
ip prefix-list FROM-GOBGP seq 10 permit 6.6.6.0/24
ip prefix-list FROM-GOBGP seq 20 permit 5.5.5.0/24
route-map FROM-GOBGP permit 10
 match ip address prefix-list FROM-GOBGP
route-map TO-GOBGP deny 10
router bgp 65002
 bgp router-id 192.0.2.2
 no bgp default ipv4-unicast
 neighbor 192.0.2.1 remote-as 65001
 neighbor 192.0.2.1 update-source 192.0.2.2
 address-family ipv4 unicast
  neighbor 192.0.2.1 activate
  neighbor 192.0.2.1 route-map FROM-GOBGP in
  neighbor 192.0.2.1 route-map TO-GOBGP out
 exit-address-family
```

Do not set or replace link bandwidth in an FRR route map: the assertion
must establish that FRR received the attribute originated by GoBGP.

## GoBGP configuration and route injection

Generate a TOML configuration using the shared topology. The upstream
[configuration example](https://github.com/osrg/gobgp/blob/master/docs/sources/configuration.md)
documents these global, neighbor, transport, and address-family settings.

```toml
[global.config]
  as = 65001
  router-id = "192.0.2.1"
  port = 179
  local-address-list = ["192.0.2.1"]

[[neighbors]]
  [neighbors.config]
    neighbor-address = "192.0.2.2"
    peer-as = 65002
  [neighbors.transport.config]
    local-address = "192.0.2.1"
  [[neighbors.afi-safis]]
    [neighbors.afi-safis.config]
      afi-safi-name = "ipv4-unicast"
```

Run gobgpd as a foreground systemd service with its configuration in the
Nix store, a dedicated service user, and the capability to bind TCP 179.
Order it after interface configuration and set its gRPC listener explicitly
to `127.0.0.1:50051` using the pinned version's supported flag.

A separate oneshot service waits for a successful local GoBGP API query,
then injects both route records. The intended CLI forms to verify are:

```sh
gobgp global rib add 5.5.5.0/24 nexthop 192.0.2.1 lb 65001 750000000
gobgp global rib add 6.6.6.0/24 nexthop 192.0.2.1 lb 65001 25000000000
```

These commands use the patched GoBGP 4.10.0 CLI. Keep the same ASN and
IEEE bandwidth representation; do not replace the attribute with a large
community or a FlowSpec action.

Use bounded readiness polling, not a fixed sleep. Configure the injector
to run again after gobgpd restarts because locally injected routes live in
daemon memory. It must leave one local path per prefix and fail clearly on API or
attribute errors. The automated test may stop the injector before exercising
withdrawal; it must not re-advertise the route during that assertion.

## Verification and interactive use

The Python test starts both guests and applies a deadline to each stage:

1. Wait for interface addresses, zebra, bgpd, gobgpd, and route injection.
2. Poll JSON neighbor state on both guests until the IPv4 session is
   Established. Verify the configured local and remote ASNs.
3. Inspect GoBGP's local RIB and confirm exactly the two configured prefixes,
   each with community ASN 65001 and its expected binary32 bandwidth value.
4. Parse `vtysh -c 'show bgp ipv4 unicast PREFIX json'` for each prefix and
   require one valid best path, AS path `65001`, next hop `192.0.2.1`, and
   its expected link bandwidth community. Require 750000000 bytes/s for
   `5.5.5.0/24` and 24999999488 bytes/s for `6.6.6.0/24`; the high-bandwidth
   value must survive reception without 32-bit truncation or clamping.
   Inspect the actual JSON schema before
   fixing field paths. Match community identity and value independently
   of human-readable unit formatting.
5. Check FRR's IPv4 BGP table has exactly two accepted prefixes.
6. Withdraw `6.6.6.0/24` with the pinned CLI's verified deletion syntax.
   Poll until it disappears while `5.5.5.0/24` retains its original
   community and the session stays Established. Re-add it and repeat both
   attribute checks. Repeat for `5.5.5.0/24`, preserving the 200 Gbit/s route.
7. Restart gobgpd and verify that injection restores both routes and their
   communities after the session re-establishes.

Capture daemon versions, both configurations, service journals, neighbor
JSON, and RIB JSON in the test output, including on assertion failure.
Preserve the initial route dump before withdrawal. Optional packet capture
can diagnose encoding problems, but is not required for the normal pass.

Once the proposed outputs exist, the user workflow is:

```sh
nix build .#bgp-link-bandwidth
nix run .#bgp-link-bandwidth
nix run .#test-bgp-link-bandwidth
nix build .#checks.x86_64-linux.bgp-link-bandwidth -L
```

The interactive launcher prints the evidence directory and accepts a guest
name followed by a command. Inspect both routes:

```sh
frr vtysh -c 'show bgp ipv4 unicast 5.5.5.0/24'
frr vtysh -c 'show bgp ipv4 unicast 6.6.6.0/24'
gobgp gobgp global rib
quit
```

The runner waits for convergence before opening the prompt. Launcher exit
terminates both QEMU processes and releases their
sockets while preserving evidence logs. Keep writable artifacts in a
chosen output directory, never in the read-only store share.

## Implementation sequence

First verify the pinned GoBGP route syntax and the repository FRR package's
service layout, including 200 Gbit/s IEEE decoding. Add and lock the
microvm input, then adapt the shared constructor and paired socket runner
from xtcp2. Add the topology and guest modules, bring up the session, and
verify both received communities. Add convergence and independent
withdrawal assertions before exposing the app and KVM check. Validate Nix
formatting and evaluation, then execute the specific microVM check on
x86_64-linux. Validate aarch64 separately before exporting its lab targets;
evaluation alone does not establish a runtime pass.
