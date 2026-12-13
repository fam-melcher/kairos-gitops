# 0026 — k3s hardening flags

- Status: Accepted
- Date: 2026-12-08

## Context

The k3s hardening guide lists the component flags that bring a k3s cluster in
line with the CIS Kubernetes Benchmark. Pod Security is covered by ADR 0025.
The remaining flags are read by k3s only at start, so they belong in a k3s
config drop-in on every server, like the OIDC and Pod Security settings.

## Decision

One persistent NodeOp, `k3s-hardening` (ADR 0016; `k3s-hardening-v2` since
it also sets `etcd-expose-metrics` for ADR 0032), writes a drop-in with the
guide's flags for k3s v1.29 and newer:

- `protect-kernel-defaults`: the kubelet refuses to start when the kernel
  tunables it depends on differ from its defaults, instead of quietly changing
  them. The same NodeOp ships those tunables as a sysctl.d file, because with
  this flag the kubelet no longer sets them itself.
- API server audit log at level `Metadata`: who did what to which object, not
  the request bodies, so no Secret content reaches the log. Health checks,
  leases, events and reads by nodes and control-plane components are not
  logged; reads by service accounts and people are. Rotated at 100 MB with 10
  backups.
- `service-account-extend-token-expiration=false`: projected service account
  tokens keep their requested lifetime instead of being extended to a year.
- `terminated-pod-gc-threshold=100`: finished pods are garbage-collected early.
- Kubelet `streaming-connection-idle-timeout=5m`, the guide's
  `tls-cipher-suites`, and `pod-max-pids=4096` against PID exhaustion.

The `default` ServiceAccounts in `default`, `kube-node-lease` and `kube-public`
get `automountServiceAccountToken: false` from the `cluster-baseline` app, so a
pod that names no ServiceAccount gets no API token. That app owns only this
field on objects Kubernetes creates, and never prunes or deletes them.

List-valued keys use `+`, so they append to the OIDC and Pod Security flags
instead of replacing them. The NodeOp targets control-plane nodes, which are all
nodes today; a worker pool would need the kubelet part on its own.

`EventRateLimit` followed later (2026-12-13): its configuration lives in the
admission configuration file that the Pod Security NodeOp owns, so
`k3s-pod-security-v3` adds it there with the guide's server limit (qps 5000,
burst 20000) and turns the plugin on next to `NodeRestriction`.

Not done:

- `AlwaysPullImages` and `request-timeout`: the guide marks both permissive.
  The first ties every pod start to the registry.
- Secrets encryption: [ADR 0027](0027-k3s-secrets-encryption.md), because an
  existing cluster needs the `k3s secrets-encrypt` procedure rather than a
  flag.

## Consequences

- The audit log takes at most about 1.1 GB per server under
  `/var/lib/rancher/k3s/server/logs`. Size, not age, limits how far back it
  reaches; check that before relying on it for an investigation.
- A wrong kernel tunable now stops the kubelet on that node rather than going
  unnoticed.
- A process limit per pod applies; a workload that needs more than 4096 needs
  this value raised.
- Idle `kubectl exec`, `port-forward` and `logs -f` sessions close after five
  minutes.
- Reverting means a superseding NodeOp that removes the `/oem` file and the
  files it wrote under `/etc/rancher`, which is persistent on Kairos, in the
  same step, then reboots. The sysctl.d file lives in the ephemeral `/etc` and
  goes with the `/oem` file; removing only the `/oem` file leaves
  `protect-kernel-defaults` in place without its tunables, and the kubelet
  does not start.
