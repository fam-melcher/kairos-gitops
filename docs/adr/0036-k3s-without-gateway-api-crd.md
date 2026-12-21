# 0036 — Disable k3s' packaged `gateway-api-crd` add-on

- Status: Accepted
- Date: 2026-12-21

## Context

Starting with v1.37, k3s ships a packaged add-on `gateway-api-crd`. The k3s
v1.37.0 release notes list it as "Bump Traefik and bundle gateway-api crds"
(k3s-io/k3s#14573). It is a HelmChart in `kube-system` that installs the
Gateway API CRDs at bundle v1.7.1. It sets `forceConflicts: true`,
`takeOwnership: true` and `failurePolicy: retry` (`manifests/gateway-api-crd.yaml`
at v1.37.3+k3s1).

This cluster gets the Gateway API CRDs from Envoy Gateway, through Argo CD
(bundle v1.6.1, experimental channel), and Envoy Gateway is the only ingress.
Two owners of the same CRDs is the problem: the k3s add-on is built to take
them over.

On the upgrade to v1.37.3 the install Job ran and the Helm release ended
`failed` ("forceConflicts enabled when serverSideApply disabled"), so it
changed nothing. A later k3s that fixes that error could replace the CRDs
with a version Envoy Gateway was not built against. The Job also shows up in
Kubescape (C-0211, C-0012, C-0259; its ServiceAccount in C-0015, C-0185,
C-0187).

## Decision

Disable the component in k3s, the same way as `local-storage` (ADR 0022).
`gateway-api-crd` is a valid value: `DisableItems` in `pkg/cli/cmds/stage.go`
at v1.37.3+k3s1. The drop-in
`/etc/rancher/k3s/config.yaml.d/98-disable-gateway-api-crd.yaml` contains

```yaml
disable+:
  - gateway-api-crd
```

It is written from the `/oem` file `98-k3s-disable-gateway-api-crd.yaml` by
the persistent `NodeOp` `k3s-disable-gateway-api-crd` (ADR 0016), with the
same preflight, cordon, drain and reboot as ADR 0022. The prefix 98 is unused
in both directories, and the order does not matter because `disable+`
appends. The NodeOp is also listed in `install-extract.list` (ADR 0030), so
new nodes get it at install time. k8s-dev gets the same NodeOp in a separate
change, because the CI guards allow one new node operation per pull request.

## Evidence (live test, 2026-12-21, one node)

The drop-in and the `/oem` file, byte-identical to what the NodeOp writes,
were placed on one node and k3s on that node was restarted.

- The node's deploy controller deleted the manifest and the HelmChart. The
  Helm controller ran `helm-delete-gateway-api-crd` and finished it in about
  4 seconds; the Helm release secret is gone.
- All 13 Gateway API CRDs kept their UIDs and bundle v1.6.1, because upstream
  marks them `helm.sh/resource-policy: keep` (k3s-io/k3s#14586).
- The Gateway, GatewayClass and every HTTPRoute kept their UIDs. The Gateway
  stayed Programmed, and HTTPS through the VIP answered 200 throughout.
- The policy `safe-upgrades.gateway.networking.k8s.io`, which Argo CD manages,
  kept its UID.
- The other two servers did not re-create the add-on. Their deploy
  controllers force-apply manifests only at start, and after that only when a
  file changes. So the add-on comes back only when a server without the
  drop-in restarts.

## Consequences

- One reboot per node, rolling, once. The node used for the test is skipped
  by the preflight.
- Until every node has the drop-in, a restart of k3s on a node without it
  re-creates the HelmChart and its install Job. That node's reboot by this
  NodeOp then removes it again.
- Gateway API CRD versions stay with Envoy Gateway.
- If a later k3s turns `gateway-api-crd` into a hard dependency (for
  Traefik, which is not used here), this decision has to be revisited.
