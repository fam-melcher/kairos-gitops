# 0028 — Cilium as the CNI

- Status: Accepted
- Date: 2026-12-08

## Context

k3s ships its own pod network: Flannel with a VXLAN overlay for pod traffic,
kube-proxy with iptables for Services, and kube-router's controller for
NetworkPolicy. That is enough to run workloads, but it has limits we now run
into:

- NetworkPolicy is namespaced. A cluster-wide default deny needs a policy
  engine that has a cluster-scoped policy kind.
- There is no way to see which connections exist or which packet a policy
  dropped, which makes writing policies guesswork.
- Policies match on IP addresses and ports only; no DNS names, no L7.

Cilium replaces all three components with eBPF programs in the kernel. It has
`CiliumClusterwideNetworkPolicy`, identity-based policies on labels, FQDN and
L7 rules, an audit mode that reports what a policy would drop, and Hubble for
flow visibility. It is also the network stack of AKS' "Azure CNI powered by
Cilium", so the model carries over to managed clusters. The node kernel
provides the eBPF features Cilium needs.

## Decision

- Cilium is the CNI. k3s runs with `flannel-backend: none`,
  `disable-network-policy: true` and `disable-kube-proxy: true`.
- Native routing instead of an overlay: all servers share one L2 segment, so
  Cilium installs direct routes to each node's pod CIDR. No encapsulation, the
  full MTU, and pod addresses stay visible in plain routing tables.
- Cilium replaces kube-proxy. Each agent talks to the API server on its own
  node (every node is a server), so Cilium does not depend on the control-plane
  VIP, whose kube-vip pods in turn need Service routing from Cilium. An
  agent-only node would need a different setting.
- IPAM mode `kubernetes`: Cilium uses the pod CIDRs k3s already assigns to the
  nodes, so the pod range does not change.
- Hubble relay and UI are enabled. The UI is published through the Gateway
  behind the identity provider (`cilium-config` app, runbook `hubble.md`).
  Their certificates come from the chart's certgen Job: the default method
  draws new certificates on every render, which Argo CD would show as a
  permanent diff.
- MetalLB keeps announcing LoadBalancer addresses for now. Cilium's own
  LoadBalancer IPAM and L2 announcements can replace it later, as a separate
  change.
- Argo CD manages Cilium as a Helm application, chart version pinned and
  updated by Renovate like the other charts.
- A persistent NodeOp (ADR 0016) writes the three k3s settings, so they stay
  declarative once the switch is done.

## The switch

`flannel-backend` and `disable-network-policy` are critical cluster values:
every server must have the same, or a server joining refuses to start. The usual NodeOp pattern, one server at a
time, therefore cannot make the switch. It happens in a maintenance window:

1. etcd snapshot, kept off the cluster together with the server token and the
   secrets encryption configuration (ADR 0027), without which the snapshot's
   Secrets cannot be read.
2. The settings go into a k3s drop-in on every server; all three servers
   reboot, which clears Flannel's interfaces and kube-proxy's rules and gives
   every pod a fresh sandbox.
3. Cilium is applied from the workstation against one server's address, with
   the chart version and values that Argo CD later manages; the VIP is not
   needed.
4. Argo CD adopts the running Cilium objects.

The steps, checks and rollback live in `docs/runbooks/cilium-migration.md`.
There is no rehearsal cluster. The cluster is built to be recreated from this
repository; the snapshot is the faster way back.

## Consequences

- Every service is down during the window, expected 30 to 60 minutes.
- Existing NetworkPolicies keep working; Cilium enforces the standard API.
- A cluster-wide default deny becomes possible, rolled out first in audit
  mode, with Hubble showing what it would drop. That is a separate change.
- Bootstrapping a new cluster needs Cilium before Argo CD can run. That lives
  in the node installation repository and follows separately. Until it does,
  a newly installed server would start with Flannel and not match the others,
  so no server is reinstalled before then. Reboots and upgrades of existing
  servers keep the settings, which are persistent under `/etc/rancher`.
- kube-vip reaches the API server through the in-cluster Service address,
  which only Cilium translates. If Cilium fails, kube-vip loses its lease and
  the VIP drops within seconds, just when it is needed for the repair. The
  Service also balances across all servers, so the VIP can stay on a node whose
  own API server is down. With `KUBERNETES_SERVICE_HOST=127.0.0.1` and
  `KUBERNETES_SERVICE_PORT=6443`, kube-vip checks only the API server on its
  own node and needs nothing from Cilium. The NodeOp `kube-vip-boot-render`
  renders the manifest with these values on every boot, on existing and new
  servers (ADR 0030).
- Debugging moves from iptables to `cilium` and `hubble` tooling.
- *2026-12-28:* the agent and Envoy DaemonSets roll out one node at a time
  (`maxUnavailable: 1`). The chart default of 2 restarted two of the three
  agents together on the 1.20.6 upgrade, and the kube-vip lease moved to
  another node at 20:18 UTC (kube-vip logs). One at a time limits that to one
  node's restart; it does not stop the lease from moving.
