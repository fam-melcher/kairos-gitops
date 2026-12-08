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
  padding-oracle attacks. k3s has offered `secretbox` since v1.30.12.
- The persistent NodeOp `k3s-secrets-encryption` (ADR 0016) writes the k3s
  drop-in with `secrets-encryption: true` and
  `secrets-encryption-provider: secretbox`. Its reboot round is the first
  restart of k3s' procedure. A later server gets the same drop-in when it
  joins.
- The NodeOp's preflight refuses a node unless an encryption configuration
  exists on that node or on another server. This prevents the flag from
  arriving before `enable`.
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
  cannot read the Secrets that were re-encrypted. The runbook restarts them
  straight after.
- Snapshots taken before the change still contain plain values until they
  are deleted.
- Rotating the key later is `rotate-keys` plus a restart of every server; no
  new NodeOp is needed.
- Rolling back is `k3s secrets-encrypt disable` while keeping the flag. A
  server started without the flag cannot read a Secret that is still
  encrypted, so the flag is only removed after `disable` has finished.
