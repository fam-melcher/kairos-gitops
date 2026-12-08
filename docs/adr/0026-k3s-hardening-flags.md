# 0026 — k3s hardening flags

- Status: Accepted
- Date: 2026-12-08

## Context

The k3s hardening guide lists the component flags that bring a k3s cluster in
line with the CIS Kubernetes Benchmark. Pod Security is covered by ADR 0025.
The remaining flags are read by k3s only at start, so they belong in a k3s
config drop-in on every server, like the OIDC and Pod Security settings.

## Decision

One persistent NodeOp, `k3s-hardening` (ADR 0016), writes a drop-in with the
guide's flags for k3s v1.29 and newer:

- `protect-kernel-defaults`: the kubelet refuses to start when the kernel
  tunables it depends on differ from its defaults, instead of quietly changing
  them. The same NodeOp ships those tunables as a sysctl.d file, because with
  this flag the kubelet no longer sets them itself.
- API server audit log at level `Metadata`: who did what to which object, not
  the request bodies, so no Secret content reaches the log. Rotated at 100 MB,
  10 backups, 30 days.
- `service-account-extend-token-expiration=false`: projected service account
  tokens keep their requested lifetime instead of being extended to a year.
- `terminated-pod-gc-threshold=100`: finished pods are garbage-collected early.
- Kubelet `streaming-connection-idle-timeout=5m`, the guide's
  `tls-cipher-suites`, and `pod-max-pids=4096` against PID exhaustion.

List-valued keys use `+`, so they append to the OIDC and Pod Security flags
instead of replacing them.

Not done:

- `EventRateLimit`: its configuration has to live in the admission
  configuration file that `k3s-pod-security-v2` owns. It follows the next time
  that NodeOp changes anyway, rather than costing a reboot round of its own.
- `AlwaysPullImages` and `request-timeout`: the guide marks both permissive.
  The first ties every pod start to the registry.

## Consequences

- The audit log takes at most about 1.1 GB per server under
  `/var/lib/rancher/k3s/server/logs`.
- A wrong kernel tunable now stops the kubelet on that node rather than going
  unnoticed.
- A process limit per pod applies; a workload that needs more than 4096 needs
  this value raised.
- Reverting means a superseding NodeOp that removes the `/oem` file and the
  files it wrote under `/etc/rancher`, which is persistent on Kairos, then
  reboots. The sysctl.d file lives in the ephemeral `/etc` and goes with the
  `/oem` file.
