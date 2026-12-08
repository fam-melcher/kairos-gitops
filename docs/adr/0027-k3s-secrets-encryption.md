# 0027 — k3s secrets encryption at rest

- Status: Accepted
- Date: 2026-12-08

## Context

The API server stores Secrets in etcd. Without an encryption configuration
they are stored as plain values, so anyone holding the etcd data directory or
an etcd snapshot can read them. k3s manages the encryption configuration
itself through `--secrets-encryption` and the `k3s secrets-encrypt` command.

For a fresh cluster the flag is enough. A cluster that already runs needs
k3s' procedure for enabling it later (k3s v1.35.3 and newer): `enable` on one
server, restart every server with the flag, `rotate-keys` on that server,
restart every server again. The configuration and its keys travel between
servers in the datastore, encrypted with the server token, and a server only
takes them over when it starts with the flag. A server that starts with the
flag while the datastore has no configuration generates a key of its own,
which the other servers do not have.

## Decision

- Secrets are encrypted at rest with k3s' `secretbox` provider
  (XSalsa20-Poly1305), not the default `aescbc`. Both are local-key providers
  that the hardening guide accepts. Kubernetes' documentation rates
  `secretbox` as strong and advises against `aescbc` because CBC is open to
  padding-oracle attacks. k3s documents `secretbox` as available since its
  April 2025 releases (v1.30.12+k3s1 and newer).
- The persistent NodeOp `k3s-secrets-encryption` (ADR 0016) writes the k3s
  drop-in with `secrets-encryption: true` and
  `secrets-encryption-provider: secretbox`. Its reboot round is the first
  restart of k3s' procedure.
- That round runs in two stages, and each node needs positive proof before it
  gets the flag. First only the server where `enable` ran, selected by a node
  label set by hand; its preflight requires the configuration `enable` wrote
  on that node. Then every server; a preflight passes when the configuration
  is on the node or another server already carries k3s' encryption hash
  annotation, which only a server started with the flag has. The NodeOp
  processes nodes in an order we do not control, so a single stage could
  reach another server first.
- The `k3s secrets-encrypt` steps and the second restart are manual and
  follow [the runbook](../runbooks/secrets-encryption.md), because each step
  depends on checking the result of the one before it.
- KMS with an external key store is not used: it would need a key service
  that is up before the API server, which this cluster does not have.

## Consequences

- The key lives on every server under `/var/lib/rancher/k3s/server/cred/`
  and, encrypted with the server token, in the datastore and every etcd
  snapshot. This protects a copied snapshot or disk, not a compromised
  server. Restoring a snapshot needs the server token as well as the
  snapshot.
- Between `rotate-keys` and the restart of the other servers, those servers
  cannot read the Secrets that were re-encrypted, and Secrets written through
  them stay unencrypted. The runbook restarts them straight after and then
  rewrites every Secret once.
- Snapshots taken before the old revisions are compacted and defragmented
  away still contain plain values until they are deleted.
- Defragmenting does not touch etcd's write-ahead log. The plain values
  written before the change stay in its segment files on each server's disk
  until those rotate out, a few hours later. Snapshots do not include the
  log.
- A newly installed server joins without the flag. Until the NodeOp has
  rebooted it, its API server cannot read encrypted Secrets and writes new
  ones unencrypted. A follow-up puts the flag into the node install
  configuration, so a server has it from its first start.
- Rotating the key later is `rotate-keys` plus a restart of every server; no
  new NodeOp is needed.
- Rolling back is `k3s secrets-encrypt disable` while keeping the flag,
  followed by a restart of every server and a rewrite of every Secret:
  `disable` starts rewriting before the API server has loaded the new
  configuration, and k3s' `reencrypt` does not support `secretbox`. A server
  started without the flag cannot read a Secret that is still encrypted, so
  the flag is only removed after no encrypted value is left.
