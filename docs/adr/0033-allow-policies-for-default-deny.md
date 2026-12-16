# 0033 — Allow policies for the cluster-wide default deny

- Status: Accepted
- Date: 2026-12-16

## Context

ADR 0029 put every pod outside `kube-system`, `kairos-system` and
`operator-system` into default deny, with Cilium in audit mode. It left the
allow policies open: "for each namespace we write allow policies from what we
see". Three days of AUDIT data are now available. They show four kinds of
flows:

- pods talking to other pods in their own namespace (Argo CD controller to
  repo server, Harbor core to Redis, Keycloak to its database);
- operators and controllers calling the API server, and the API server
  calling admission webhooks;
- Prometheus scraping other namespaces, the Envoy gateway forwarding to its
  backends, the CNPG operator polling its database instances;
- a few components reaching the internet: the Argo CD repo server, the ARC
  controller and listeners, cert-manager, Grafana.

Cilium offers its own policy kinds with features that standard Kubernetes
NetworkPolicy lacks (entities such as `kube-apiserver`, DNS names, cluster
scope). Standard NetworkPolicy works with every CNI that enforces policies,
and the knowledge carries over to clusters that do not run Cilium.

Two findings from checking the data:

- Cilium does not match `ipBlock` rules against cluster nodes by default;
  node addresses belong to its `host` and `remote-node` identities. An
  `ipBlock` for the control-plane addresses, as the `arc-runners` policy
  already uses for the API server, does not match until
  `policy-cidr-match-mode` includes `nodes`.
- The AUDIT export is too short-lived. It lives on a tmpfs under
  `/var/run/cilium`, so the node reboots of a NodeOp round wipe it, and at
  about 2.8 KB per entry the busiest node fills 10 MB times 5 files in about
  15 hours. ADR 0029's exit criterion, "no unexpected AUDIT entries for
  several days", cannot be checked with that.

## Decision

- **Allow policies are standard Kubernetes NetworkPolicies.** Cilium-specific
  kinds stay only where standard NetworkPolicy cannot express the rule:
  - `default-deny` stays the one `CiliumClusterwideNetworkPolicy` of
    ADR 0029. Standard NetworkPolicy is namespaced only; a default deny per
    namespace would leave a forgotten namespace open instead of closed, and
    the cluster-scoped successor (AdminNetworkPolicy) is not available here.
  - The existing `monitoring` CiliumNetworkPolicies (ADR 0032) stay for now;
    moving them to standard NetworkPolicy is a separate cleanup.
- **Pods may talk to pods in their own namespace.** This is a rule for every
  namespace under default deny: the platform namespaces today, and every
  namespace created later, platform or user. Without it, default deny drops
  traffic between the components of one application (Argo CD controller to
  repo server, Keycloak to its database), and every internal flow would have
  to be listed and kept in step with each chart update.
- The rule is one NetworkPolicy per namespace, always named
  `allow-same-namespace`, always with the same content:

  ```yaml
  apiVersion: networking.k8s.io/v1
  kind: NetworkPolicy
  metadata:
    name: allow-same-namespace
  spec:
    podSelector: {}
    ingress:
      - from:
          - podSelector: {}
    egress:
      - to:
          - podSelector: {}
    policyTypes: [Ingress, Egress]
  ```

  An empty `podSelector` in a namespaced policy means "any pod in this
  namespace".
- **A namespace is not complete without it.** Whoever adds a namespace adds
  its `allow-same-namespace` in the same change: the platform namespaces get
  it from the allow application below, user namespaces from whatever creates
  them (the future user-space ADR has to include it).
- **CI enforces it.** A check over the rendered cluster fails when a
  namespace that an Argo CD application deploys into has no
  `allow-same-namespace`, unless it is one of the namespaces excluded from
  default deny, or `kube-node-lease` or `kube-public`, which never run pods.
  Namespaces a Helm chart creates on its own, outside its Application's
  destination, are not seen by the check. A forgotten policy is then a red
  pull request, not an outage after enforcement.
- **Flows between namespaces and to the outside are listed per namespace,**
  one file per namespace, with policies named after what they allow. The
  recurring shapes:
  - `allow-api-server`: egress to the control-plane node addresses, TCP 6443.
    Cilium needs `policyCIDRMatchMode: [nodes]` for this (see below).
  - `allow-webhook`: ingress on the webhook port from any source. This is
    the one exception to the namespace boundary below. Limiting it to the
    node addresses would depend on which source address the CNI gives
    traffic from the host, and the webhooks in this cluster all declare
    `sideEffects: None`: they answer review requests and change nothing
    in the cluster themselves. The charts' own policies do it the same way.
  - `allow-prometheus`: ingress from the Prometheus pods in `monitoring`, on
    the metrics ports only.
  - `allow-gateway-entry`: the Envoy proxies accept TCP 10080 and 10443 from
    any source. The LoadBalancer Service maps 80 and 443 to these ports
    because the proxy runs as non-root; policy sees the pod port.
    `allow-gateway-backends`: the proxies forward only to the routed backends,
    and each backend accepts the proxies only on its service port
    (`allow-gateway` in the backend's namespace).
- **Internet access is by address range, for four components only,** each on
  the ports it needs: the Argo CD repo server and the ARC controller and
  listeners on 443, the cert-manager controller on 443 plus DNS to the six
  recursive resolvers of `base/cert-manager` (which have to stay in step with
  the policy). The range is `0.0.0.0/0` without the private and special
  ranges, the pattern of the existing `harbor-scanner-grype` policy: public
  internet, never the LAN. DNS-name rules are Cilium-only and need its DNS
  proxy; they are not used.
- **Grafana does not get internet access.** Its external flows all go to
  grafana.com: the update and usage-report checks and the news feed. They
  are turned off in the Grafana settings (`check_for_updates`,
  `check_for_plugin_updates`, `reporting_enabled`, `news_feed_enabled`).
- **A separate application, `cluster-network-allow`, owns the allow
  policies,** with automated sync and prune. Its AppProject may create
  `NetworkPolicy` in the platform namespaces and nothing else. `default-deny`
  stays alone in `cluster-network-policy`, synced by hand as ADR 0029
  decided: that rule guards against default deny reaching agents that are not
  in audit mode, a risk the allow policies do not have. Once enforcement is
  on, a missing flow is fixed by a commit that reaches the cluster without a
  manual step.
- The policies that exist today stay: the Argo CD, Keycloak operator and
  Ceph CSI operator NetworkPolicies from their charts, and the
  `harbor-scanner-grype` and `arc-runners` NetworkPolicies. The allows of all
  policies add up.
- **Cilium settings:** `policyCIDRMatchMode: [nodes]`, so `ipBlock` rules can
  select node addresses. The AUDIT export moves to a host directory under
  `/var/lib`, which persists on Kairos, and writes only the fields needed to
  read a flow (Hubble `fieldMask`), so it keeps days instead of hours.
  Adding the host path changes the agent DaemonSet, so the agents restart
  on their own when the change syncs; each agent is then checked for
  `PolicyAuditMode` enabled, `policy-cidr-match-mode` `nodes` and a growing
  `/var/lib/cilium-audit/events.log`, as in ADR 0029.

## Consequences

- Audit mode stays on while the policies roll out. It applies to standard
  NetworkPolicies as well: flows they allow are no longer reported, and what
  remains in the AUDIT export is exactly what is still missing.
- A NetworkPolicy always isolates the pods it selects in the directions it
  lists; there is no "additive only" switch. This costs nothing here, because
  `default-deny` already isolates every pod in these namespaces. It matters
  only in the excluded namespaces, where no allow policy is placed.
- Same-namespace traffic is unrestricted. A compromised pod can reach every
  pod in its namespace; the boundary is the namespace, except for the
  webhook ports (below). Products that need more separation get more
  namespaces, not finer policies.
- This includes `arc-runners`: runners that run at the same time can reach
  ports a job opens on purpose, never another job's environment or files. A
  compromised job can already deploy to the cluster and push to Harbor by
  design, so this adds little.
- Webhook ports are open to every pod. A pod can send review requests, but
  every webhook here declares `sideEffects: None`, so it cannot change
  cluster state through them. A webhook with side effects needs its own,
  narrower rule.
- The API server rules name the three control-plane addresses. A node that
  comes back with a different address needs the policies changed, as the
  `arc-runners` policy does today.
- A namespace created without `allow-same-namespace` breaks its own
  workloads once enforcement is on. For namespaces managed in this repository
  the CI check catches that; namespaces created outside Git are not covered,
  which is one more reason to create them only through Git.
- Every new cross-namespace flow, webhook or external endpoint needs an
  entry in the namespace's file before enforcement, or it shows up as AUDIT
  and is dropped afterwards.
- `kube-system`, `kairos-system` and `operator-system` stay excluded, as in
  ADR 0029.
- The exit criteria of ADR 0029 stay unchanged; switching enforcement on is
  still a separate change.

This supersedes one sentence of ADR 0029, "For each namespace we write allow
policies from what we see": the policies are written as decided above. The
`runners` NetworkPolicy of ADR 0023 keeps refusing traffic from outside
`arc-runners`. The rest of ADR 0029 stands.
