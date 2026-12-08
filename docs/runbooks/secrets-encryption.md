# Runbook — enabling secrets encryption on a running cluster

The decision and its reasons are in [ADR 0027](../adr/0027-k3s-secrets-encryption.md).
This is k3s' procedure for enabling encryption on an existing HA cluster
(k3s v1.35.3 and newer), with the NodeOp `k3s-secrets-encryption` doing the
first restart. A wrong order can leave secrets that no server can read, so do
one step, check its result, then go on.

S1 is the server the cluster was initialised on (no `server:` entry in its k3s
config); S2 and S3 are the others. Run every `k3s secrets-encrypt` command on
S1. Commands below run on a server node unless they say otherwise.

## 1. Check the starting point

```sh
sudo k3s secrets-encrypt status
```

Expect `Encryption Status: Disabled, no configuration file found` on every
server. All nodes Ready, nothing crashlooping in `kube-system`.

## 2. Snapshot

Take an etcd snapshot on S1 and copy it off the node, as in
[etcd-snapshot.md](etcd-snapshot.md), with `--name pre-secrets-encryption-$(date +%F)`.
This is the way back if anything below goes wrong. Like every snapshot from
before step 6, it holds Secrets unencrypted; step 11 removes it.

## 3. Enable on S1

```sh
sudo k3s secrets-encrypt enable
sudo cat /var/lib/rancher/k3s/server/cred/encryption-config.json; echo
```

Expect `secrets-encryption enabled` and a configuration whose only provider is
`identity`, without a key. This stores it in the datastore too; nothing is
encrypted yet. Until S1 has restarted with the flag, `status` on S1 fails with
`secret-encrypt error ID …` (the server log says the node lacks its hash
annotation); that is expected here.

## 4. Merge the NodeOp

Merge the pull request that adds `k3s-secrets-encryption`. Argo CD creates the
NodeOp, which cordons, drains and reboots one server at a time with
`secrets-encryption: true` and `secrets-encryption-provider: secretbox`.

Its preflight refuses a node unless the configuration from step 3 exists on
that node or on another server, which it asks through
`k3s secrets-encrypt status`. A refused node is Failed and halts the round
before anything is written; the NodeOp then needs a new name for a retry.

```sh
kubectl -n kairos-system get nodeop k3s-secrets-encryption -o yaml
```

Wait until every node is done, Ready and uncordoned.

## 5. Check the start stage

```sh
sudo k3s secrets-encrypt status
```

Expect, on every server:

```
Encryption Status: Disabled
Current Rotation Stage: start
Server Encryption Hashes: All hashes match
```

Do not go on while the hashes differ; a server that has not restarted with the
flag shows up here.

## 6. Rotate keys on S1

This is the step that turns encryption on. From here until step 7 is done,
S2 and S3 cannot read secrets that S1 has re-encrypted, so do step 7 right
after this one.

```sh
sudo k3s secrets-encrypt rotate-keys
sudo k3s secrets-encrypt status
```

Repeat `status` until `Current Rotation Stage: reencrypt_finished`. Progress
is also visible as events on S1's node object. A few dozen secrets take
seconds.

## 7. Restart the servers

One server at a time, waiting for each to be Ready, because two servers down
at once lose etcd quorum. S2 and S3 first, since they are the ones still
missing the key:

```sh
# on S2, then S3, then S1
sudo systemctl restart k3s
kubectl get nodes        # from your workstation, until the node is Ready
```

A plain restart is enough; no drain, pods keep running.

## 8. Check encryption is on

```sh
sudo k3s secrets-encrypt status
```

Expect, on every server:

```
Encryption Status: Enabled
Current Rotation Stage: reencrypt_finished
Server Encryption Hashes: All hashes match
```

and a `XSalsa20-POLY1305` key marked active.

## 9. Check the data at rest

k3s ships no `etcdctl`, so read the datastore file itself. Read-only, on any
server:

```sh
sudo grep -a -o 'k8s:enc:[a-z]*:v1:' /var/lib/rancher/k3s/server/db/etcd/member/snap/db | sort | uniq -c
```

Expect a `k8s:enc:secretbox:v1:` count at least as large as
`kubectl get secrets -A --no-headers | wc -l`.

Then a canary, from your workstation:

```sh
kubectl -n default create secret generic encryption-canary --from-literal=v=canary-$(date +%s)
kubectl -n default get secret encryption-canary -o jsonpath='{.data.v}' | base64 -d; echo
```

On a server, grep the datastore for that value; it must not be found:

```sh
sudo grep -a -c '<value printed above>' /var/lib/rancher/k3s/server/db/etcd/member/snap/db
```

Expect `0`. Then `kubectl -n default delete secret encryption-canary`.

## 10. Clear old plaintext from the datastore

The re-encryption wrote new revisions; the old plaintext ones stay in etcd
until the API server compacts them (every few minutes) and on disk until etcd
is defragmented, which k3s does when it starts. Wait at least 15 minutes after
step 6, then restart the servers once more, one at a time as in step 7.

## 11. Remove the plaintext snapshots

Scheduled snapshots taken before step 6 rotate out on their own after the
retention period. Remove the step 2 snapshot, its off-node copy, and any other
on-demand snapshot from before step 6 once the cluster has run for a week
without a reason to roll back:

```sh
sudo k3s etcd-snapshot ls
sudo k3s etcd-snapshot delete <name>
```

## Rolling back

Before step 6 nothing is encrypted. The flag with a key-less configuration
changes nothing; removing it again needs a superseding NodeOp that deletes the
`/oem` file and `/etc/rancher/k3s/config.yaml.d/96-secrets-encryption.yaml`
in the same step.

After step 6, on S1:

```sh
sudo k3s secrets-encrypt disable
sudo k3s secrets-encrypt status
```

This puts the plaintext provider first, keeps the key for reading, and
rewrites every secret in plaintext. Then restart the servers as in step 7 and
check `status` shows `Disabled` with all hashes matching. Keep the flag: a
server started without it cannot read a secret that is still encrypted.

Last resort is restoring the step 2 snapshot with k3s'
`server --cluster-reset --cluster-reset-restore-path=<snapshot>` procedure;
read k3s' current documentation at the time you need it.
