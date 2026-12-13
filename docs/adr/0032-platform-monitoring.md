# 0032 — Platform monitoring with kube-prometheus-stack

- Status: Accepted
- Date: 2026-12-13

## Context

The cluster is k3s on Kairos with three nodes, all control-plane with
embedded etcd. Argo CD manages it from this repo, with one Application and
one AppProject per platform component. Storage is Ceph RBD through ceph-csi
(storage class `standard-rwo`).

Today there is no monitoring. Only metrics-server runs, which gives live
CPU and memory for `kubectl top`. There is no history, no dashboard and no
alert. A full PVC, a failing etcd, an expired certificate or a crash-looping
Cilium agent would be found by hand, if at all.

Most platform components already expose Prometheus metrics: Cilium and
Hubble, cert-manager, Argo CD, CloudNativePG (the Harbor and Keycloak
databases), Harbor, kube-vip, MetalLB and Envoy Gateway. Ceph exposes them
through the mgr prometheus module on the external Ceph host.

What must be monitored:

1. Availability of platform endpoints as an HTTP client sees them: Harbor,
   Keycloak (including OIDC discovery, since `kubectl` login depends on it),
   Hubble UI, the Kubernetes API on the kube-vip address and the Envoy
   gateway load balancer.
2. Storage: fill level of every PVC (warning at 80 %, critical at 90 %), Ceph
   health and capacity, and node disks (the k3s data directory holds etcd,
   images and the audit log).
3. Nodes and control plane: node readiness, CPU, memory and disk pressure,
   etcd health (leader changes, DB size, fsync latency), API server errors
   and latency.
4. Workload health: crash loops, restarts, pending pods, OOM kills, and
   DaemonSets or Deployments with fewer ready replicas, above all Cilium,
   kube-vip, the MetalLB speaker and the Ceph CSI node plugin.
5. Certificates: cert-manager certificates and endpoint TLS expiry (warning
   under 14 days).
6. CloudNativePG clusters are up. Backups are not configured yet, so there
   is nothing to monitor there.
7. GitOps: Argo CD applications `OutOfSync` or `Degraded`, and Kairos
   `NodeOp` or `NodeOpUpgrade` objects in `Failed` state.

## Decision

- Use the community Helm chart `kube-prometheus-stack`: Prometheus Operator,
  Prometheus, Alertmanager, Grafana, node-exporter and kube-state-metrics.
  Add `prometheus-blackbox-exporter` for HTTP and TLS-expiry checks, driven
  by Prometheus `Probe` resources.
- It lives in this repo as its own Argo CD application `monitoring`, with its
  own AppProject and the namespace `monitoring`. It watches platform
  components, and a rebuilt cluster must come up with it.
- Storage on Ceph: Prometheus 20Gi, Grafana 1Gi, Alertmanager 1Gi. Prometheus
  keeps 15 days and is capped at 16GB, below the size of the PVC. The PVCs of
  the stack are monitored like all others.
- Rules carry a `severity` label, `warning` or `critical`, by convention.
  The operator's admission webhook checks `PrometheusRule` syntax, and CI runs
  `promtool check rules`.

### Security boundaries

- All monitoring objects of the platform (`ServiceMonitor`, `PodMonitor`,
  `PrometheusRule`, `Probe`, dashboard ConfigMaps) live in the namespace
  `monitoring`. Prometheus selects them only from `monitoring`. The Grafana
  dashboard sidecar reads ConfigMaps only there, with namespaced permissions:
  no cluster-wide ConfigMap read, and never Secrets. A cluster-wide sidecar
  could read every ConfigMap, and a Kubescape scan found possible credentials
  in ConfigMaps. Anyone who can create a `ServiceMonitor` or `Probe` can make
  Prometheus or blackbox send requests to arbitrary targets and reference
  Secrets. Prometheus selection is configured explicitly, not left to chart
  defaults: the `ServiceMonitor`, `PodMonitor`, `Probe`, `ScrapeConfig` and
  rule namespace selectors are all set to `monitoring`. The admission policy
  below is the second layer.
- Platform apps get their monitoring objects into `monitoring` in one of two
  ways. If the chart can place its `ServiceMonitor` in another namespace, it
  does, and the app's AppProject also allows `monitoring`. If it cannot, the
  `monitoring` app holds a folder for that component.
- Only Argo CD and cluster admins can create monitoring objects. A
  `ValidatingAdmissionPolicy` in the existing `cluster-admission-policy` app
  rejects `ServiceMonitor`, `PodMonitor`, `PrometheusRule`, `Probe` and
  `ScrapeConfig` outside `monitoring` (same pattern as
  [ADR 0031](0031-restrict-host-network.md)). Like there, the binding starts
  with `[Warn, Audit]` and switches to `Deny` once the audit log shows no
  hits. Platform apps whose charts render their own monitoring objects get
  the value change (place them in `monitoring` or disable them) before the
  switch to `Deny`.
- Network: each component's network policy allows its metrics port from
  `monitoring` only; this matters once default deny leaves audit mode
  ([ADR 0029](0029-cluster-wide-default-deny.md)). Egress of Prometheus and
  blackbox is limited to what they scrape or probe. Prometheus, the operator,
  kube-state-metrics and the Grafana sidecar need egress to the Kubernetes
  API. Host-network workloads (Cilium agent, kube-vip, MetalLB speaker, Ceph
  CSI node plugin, node-exporter) are not Cilium endpoints, so endpoint policy
  cannot limit their metrics ports. This gap is accepted; there is no Cilium
  host firewall. Grafana is reached through the existing Envoy gateway with an
  `HTTPRoute` and the wildcard certificate, with Grafana's own login on and
  anonymous access off. Exit criterion for the policies: no unexpected audit
  entries for `monitoring`.
- node-exporter uses `hostNetwork`, `hostPID` and a read-only `hostPath`
  mount of the root filesystem. It runs in a separate namespace
  `node-exporter`, labelled `privileged`, with the service account
  `node-exporter`, so that `monitoring` itself stays `restricted`
  ([ADR 0025](0025-pod-security-restricted-by-default.md)). The allowlist of
  ADR 0031 gets the entry `node-exporter/node-exporter`. `hostPID` and
  `hostPath` are accepted under the `privileged` label and are not covered by
  ADR 0031.
- Grafana admin credentials are the Secret `grafana-admin` (keys `admin-user`
  and `admin-password`). It is created by hand with `kubectl` as a bootstrap
  step, out of git, as with [ADR 0023](0023-self-hosted-github-runners-with-workload-identity.md)
  and [ADR 0024](0024-harbor-registry-with-grype.md). The chart references it
  through `admin.existingSecret`, and the step goes into the rebuild runbook.
  Grafana users log in through Keycloak OIDC (client `grafana`, created by
  hand). Dedicated groups `grafana-admins`, `grafana-editors` and
  `grafana-viewers` map to client roles of that client, and only those roles
  go into the token. Role mapping is strict: no role, no login. The local
  admin stays as break-glass at `/login?disableAutoLogin=true`.

### Argo CD ordering

- Ordering converges by retry, as in
  [ADR 0008](0008-ordering-without-application-health.md). Every app that
  carries `ServiceMonitor`, `PodMonitor`, `PrometheusRule`, `Probe` or
  `ScrapeConfig` objects uses `SkipDryRunOnMissingResource=true` and the
  `retry` block of ADR 0008, so a fresh cluster can sync before the CRDs
  exist.
- The `monitoring` app uses `ServerSideApply=true`, because the Prometheus
  Operator CRDs exceed the 256 KiB annotation limit of client-side apply.
- The `monitoring` AppProject whitelists only the cluster-scoped kinds the
  charts render (CRDs, ClusterRoles and bindings, the operator's admission
  webhook configurations) and allows the destinations `monitoring` and
  `node-exporter`.
- MetalLB is not scraped. Its metrics endpoint is HTTPS with a self-signed
  certificate behind token authentication, so a scrape would send the
  Prometheus token to an endpoint whose certificate cannot be checked. The
  alert `LoadBalancerWithoutAddress` covers the failure that matters, and the
  default workload rules cover the controller and speakers. Revisit when
  MetalLB serves a certificate that can be verified.

## Alternatives considered

- VictoriaMetrics k8s stack: lighter and Prometheus-compatible. Kept as the
  fallback if Prometheus proves too heavy. Switching is cheap because the
  `ServiceMonitor` objects stay.
- Grafana LGTM / Alloy full stack: too large for three nodes, and logs and
  traces are not needed now.
- Nagios, Icinga, Checkmk: check-based, no history or trends, no Kubernetes
  discovery. PVC and etcd checks would need custom plugins.
- Zabbix: heavy, and configured through its UI or API.
- Uptime Kuma, Gatus: uptime only. Gatus could be a status page later.
- Netdata: weak long-term storage and alerts as code.
- Coroot, SigNoz and similar OpenTelemetry stacks: more than needed.
- SaaS monitoring: data leaves the network.

## Resources

A local test on a single-node k3s measured about 1 GB RAM for the whole
stack right after start (Grafana about 560 Mi, Prometheus about 300 Mi, the
rest 10 to 35 Mi each) and under 0.05 CPU cores. With three nodes and more
targets, production is estimated at 1.5 to 2 GB RAM.

## Consequences

- The rollout is phased. The first phase covers nodes, workloads, PVCs,
  endpoints and TLS; component metrics and the remaining rules follow. The
  metrics-port policies in the scraped namespaces come with the default-deny
  enforcement of ADR 0029; until then, Prometheus and blackbox egress is
  deliberately broad. The runbook `docs/runbooks/monitoring.md` keeps the
  current coverage.
- Until Alertmanager has a receiver, alerts are only visible in Prometheus
  and Grafana. Nothing notifies anyone yet.
- Monitoring inside the cluster fails together with the cluster. A check
  from outside that asks whether the cluster is reachable at all is a known
  gap and a follow-up.
- Every new platform component needs its monitoring objects in `monitoring`
  and a network policy rule for its metrics port. A component that forgets
  the second one is scraped fine in audit mode and silently unmonitored once
  default deny is enforced.
- Once the admission policy is in `Deny`, a chart that insists on creating a
  `ServiceMonitor` in its own namespace is rejected and needs a value change
  or a folder in the `monitoring` app.
- A separate privileged namespace for node-exporter is one more exception to
  keep in the Pod Security and `hostNetwork` lists.
- etcd metrics need k3s's `etcd-expose-metrics`, which the `k3s-hardening-v2`
  NodeOp sets. etcd then serves its metrics over plain HTTP without
  authentication on port 2381 of every server's node address, so anything in
  the node network can read them. They carry operational data (leader, database
  size, latencies), no keys or values; the client port stays TLS-only.

## Not part of this decision

- Alert notifications and routing. Alertmanager has no receiver yet.
- Central log collection (for example Loki) and tracing.
- Monitoring of userspace and tenant workloads. This is excluded on purpose
  and gets its own ADR later.
- Home network and Ceph host hardware (UniFi, SMART). They do not belong in
  the platform repo.
