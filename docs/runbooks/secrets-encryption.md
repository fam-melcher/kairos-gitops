# Runbook — enabling secrets encryption on a running cluster

The decision and its reasons are in [ADR 0027](../adr/0027-k3s-secrets-encryption.md).
This is k3s' procedure for enabling encryption on an existing HA cluster
(k3s v1.35.3 and newer). The NodeOp `k3s-secrets-encryption` does the first
restart in two stages: first the server where `enable` ran, then the others. A
wrong order can leave Secrets that no server can read, so do one step, check
its result, then go on.

S1 is the server where you run every `k3s secrets-encrypt` command; S2 and S3
are the others. Commands run on a server node unless they say "workstation".

## 0. Rehearsal (optional)

Run steps 1–13 once on a throwaway three-server k3s v1.36.6 cluster (k3d, or
three VMs), setting the flag by hand instead of through the NodeOp. It costs an
hour and shows what each `status` looks like before it matters.

## 1. Check the starting point

```sh
sudo k3s secrets-encrypt status
```

Expect `Encryption Status: Disabled, no configuration file found` on every
server. All nodes Ready, nothing crashlooping in `kube-system`.

## 2. Snapshot

Take an etcd snapshot on S1, as in [etcd-snapshot.md](etcd-snapshot.md), with
`--name pre-secrets-encryption-$(date +%F)`. This is the way back if anything
below goes wrong. Restoring it also needs the server token, so keep both
together.

**This copy holds every Secret of the cluster unencrypted and, with the token,
gives full access to the cluster.** Keep it on an admin workstation, outside
any cloud-synced folder, on an encrypted disk.

On S1, look up the snapshot's exact file name (k3s appends the node name and a
timestamp) and note the checksums. The directory is readable only by root, so
a glob in your own shell would stay literal; use the full name:

```sh
sudo k3s etcd-snapshot ls
sudo sh -c 'cd /var/lib/rancher/k3s/server && sha256sum db/snapshots/<file> token'
```

Workstation, in a new directory:

```sh
umask 077
mkdir pre-secrets-encryption && cd pre-secrets-encryption
ssh <S1> "sudo sh -c 'cat /var/lib/rancher/k3s/server/db/snapshots/<file>'" > snapshot
ssh <S1> "sudo sh -c 'cat /var/lib/rancher/k3s/server/token'" > token
sha256sum snapshot token > SHA256SUMS
ls -la; cat SHA256SUMS
```

`umask 077` makes the directory 700 and the files 600.

The two sums must match the ones from S1, and the snapshot must not be empty.
Do not go on to step 3 otherwise. Step 14 deletes this copy.

## 3. Enable on S1

```sh
sudo k3s secrets-encrypt enable
sudo cat /var/lib/rancher/k3s/server/cred/encryption-config.json; echo
```

Expect `secrets-encryption enabled` and a configuration whose only provider is
`identity`, without a key. It is stored in the datastore too; nothing is
encrypted yet. Until S1 has restarted with the flag, `status` on S1 fails with
`secret-encrypt error ID …` (the server log says the node lacks its hash
annotation); that is expected here.

## 4. Label S1

Workstation:

```sh
kubectl label node <S1> secrets-encryption/stage=s1
```

The first stage of the NodeOp selects only this node. Its preflight refuses
the node unless the configuration from step 3 is on it.

## 5. First stage: merge the NodeOp

Merge the pull request that adds `k3s-secrets-encryption`. Argo CD creates the
NodeOp, which cordons, drains and reboots S1 with `secrets-encryption: true`
and `secrets-encryption-provider: secretbox`.

```sh
kubectl -n kairos-system get nodeop k3s-secrets-encryption -o yaml   # workstation
```

Wait until S1 is done, Ready and uncordoned. Then on S1:

```sh
sudo k3s secrets-encrypt status
```

Expect `Encryption Status: Disabled` and `Current Rotation Stage: start`.

## 6. Second stage: the other servers

A second pull request changes the same NodeOp object; the file it writes, and
so its marker, stays the same:

- `nodeSelector` drops `secrets-encryption/stage`, leaving every
  control-plane node.
- The preflight keeps the marker check and the local-file check, and adds one
  more way to pass: some control-plane node carries the annotation
  `k3s.io/encryption-config-hash`. Only a server that started with the flag
  has it, and after step 5 that is S1. Anything else is refused.
- `k3s kubectl` needs more than the preflight's 128Mi default.

```yaml
  nodeSelector:
    matchLabels:
      node-role.kubernetes.io/control-plane: "true"
  preflightResources:
    requests:
      cpu: 200m
      memory: 256Mi
    limits:
      cpu: 200m
      memory: 256Mi
  # Pass only on positive proof that `enable` ran: its configuration on this
  # node, or a server that has started with the flag.
  preflight:
    command:
      - sh
      - -c
      - |
        f=/host/oem/96-k3s-secrets-encryption.yaml
        if [ -e "$f" ]; then
          if grep -qxF '# k3s-secrets-encryption v1' "$f"; then
            echo "96-k3s-secrets-encryption.yaml already at v1" > /dev/termination-log
            exit 0
          fi
          echo "$f exists without the k3s-secrets-encryption v1 marker; refusing to overwrite" >&2
          exit 1
        fi
        if [ -s /host/var/lib/rancher/k3s/server/cred/encryption-config.json ]; then
          exit 0
        fi
        # The pod has its own network namespace; ask the API server through
        # its Service address, which is in the server certificate.
        ann=$(chroot /host k3s kubectl \
          --server "https://${KUBERNETES_SERVICE_HOST}:${KUBERNETES_SERVICE_PORT}" \
          get nodes -l node-role.kubernetes.io/control-plane=true \
          -o jsonpath='{.items[*].metadata.annotations.k3s\.io/encryption-config-hash}') || exit 1
        if [ -n "$ann" ]; then
          exit 0
        fi
        echo "no server has started with secrets encryption yet" >&2
        exit 1
```

Only the marker branch may write to `/dev/termination-log`: when the preflight
succeeds, the operator treats any text there as "skip this node"
(`advancePreflight`, `nodeop_controller.go:2034`–`:2051`), so anything else
written there would mark a node done without the flag.

Why editing the object is enough, in kairos-operator v0.4.0
(`internal/controller/nodeop_controller.go`): the controller watches NodeOp
objects (`:193`), so the edit triggers a reconcile, and it requeues every five
minutes anyway (`:187`). Each pass lists the target nodes from the current
selector (`:1625`, `getTargetNodes` at `:1573`) and starts a preflight for
every node that has no entry in `status.nodeStatuses` yet (`:1687`–`:1691`,
`:1711`); S1's entry stays Completed and is not run again. Nothing in the CRD
or a webhook forbids changing the spec. One exception: with `stopOnFailure`,
any Failed node stops all new work (`:1634`, `:1664`). If stage 1 failed, the
second stage needs a new object name instead, with a preflight that also
accepts the v1 marker as done.

Wait until S2 and S3 are done, Ready and uncordoned. The label on S1 can go:
`kubectl label node <S1> secrets-encryption/stage-`.

## 7. Check the start stage

On every server:

```sh
sudo k3s secrets-encrypt status
```

Expect:

```
Encryption Status: Disabled
Current Rotation Stage: start
Server Encryption Hashes: All hashes match
```

That comparison skips servers without an annotation, so also check, from the
workstation:

```sh
kubectl get nodes -l node-role.kubernetes.io/control-plane=true \
  -o custom-columns=N:.metadata.name,H:.metadata.annotations.k3s\\.io/encryption-config-hash
```

Every server must show the same `start-<hash>`. Do not go on otherwise.

## 8. Rotate keys on S1

This is the step that turns encryption on. From here until step 9 is done,
S2 and S3 cannot read Secrets that S1 has re-encrypted, so do step 9 right
after this one.

```sh
sudo k3s secrets-encrypt rotate-keys
sudo k3s secrets-encrypt status
```

Repeat `status` until `Current Rotation Stage: reencrypt_finished`. Progress
is also visible as events on S1's node object. A few dozen Secrets take
seconds.

## 9. Restart the servers

One server at a time, waiting for each to be Ready, because two servers down
at once lose etcd quorum. S2 and S3 first, since they are the ones still
missing the key:

```sh
# on S2, then S3, then S1
sudo systemctl restart k3s
kubectl get nodes        # workstation, until the node is Ready
```

A plain restart is enough; no drain, pods keep running. `k3s.service` is
`Type=notify` and reports ready only once etcd and the API server are up, so
`systemctl restart` returns when the server is serving again.

## 10. Rewrite every Secret once

Secrets written through S2 or S3 between steps 8 and 9 were stored
unencrypted. Rewrite all of them now that every server encrypts. Workstation:

```sh
kubectl get secrets -A -o json | kubectl replace -f -
```

A `Conflict` error means a controller changed that Secret meanwhile, which
already stored it encrypted; run the command again until it ends without
errors. Any other error: stop and find out why before going on.

## 11. Check encryption is on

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

## 12. Check the data at rest

k3s ships no `etcdctl`, so read the datastore file itself. Read-only, on any
server:

```sh
sudo grep -a -o 'k8s:enc:[a-z]*:v1:' /var/lib/rancher/k3s/server/db/etcd/member/snap/db | sort | uniq -c
```

Expect a `k8s:enc:secretbox:v1:` count at least as large as
`kubectl get secrets -A --no-headers | wc -l`.

Then a canary. Workstation:

```sh
kubectl -n default create secret generic encryption-canary --from-literal=v=canary-$(date +%s)
kubectl -n default get secret encryption-canary -o jsonpath='{.data.v}' | base64 -d; echo
```

On a server, grep the datastore for that value; it must not be found:

```sh
sudo grep -a -c '<value printed above>' /var/lib/rancher/k3s/server/db/etcd/member/snap/db
```

Expect `0`.

Optional, per key and authoritative: an `etcdctl` from the etcd v3.6 release
(k3s v1.36 embeds etcd 3.6), copied to `/usr/local/bin` on S1 (`/tmp` is
mounted `noexec`) and run read-only:

```sh
d=/var/lib/rancher/k3s/server/tls/etcd
sudo /usr/local/bin/etcdctl --endpoints https://127.0.0.1:2379 \
  --cacert $d/server-ca.crt --cert $d/client.crt --key $d/client.key \
  get /registry/secrets/default/encryption-canary --print-value-only | head -c 48; echo
```

Expect it to start with `k8s:enc:secretbox:v1:secretboxkey-`. Then
`kubectl -n default delete secret encryption-canary`, and
`sudo rm /usr/local/bin/etcdctl`.

## 13. Clear old plaintext from the datastore

The rewrites in steps 8 and 10 left the old values in older revisions. They
stay in etcd until the API server compacts them (every few minutes) and on
disk until etcd is defragmented, which k3s does when it starts. Wait at least
15 minutes after step 10, then restart the servers once more, one at a time as
in step 9.

Defragmenting rewrites only `member/snap/db`. etcd's write-ahead log keeps the
plaintext writes until its segment files rotate out (64 MB each, five kept;
a few hours here). Snapshots do not contain the log, but the disk of each
server is only clean once its oldest log file is newer than step 10:

```sh
sudo ls -l --time-style=full-iso /var/lib/rancher/k3s/server/db/etcd/member/wal
```

## 14. Remove the plaintext snapshots

Every snapshot taken before step 13 finished may hold Secrets unencrypted.
Scheduled ones rotate out on their own after the retention period. Once
encryption has run for a few days without a reason to roll back, and the
automatic snapshots since step 13 hold only encrypted Secrets, remove the
step 2 snapshot, any other on-demand snapshot from before step 13, and the
workstation copy from step 2 (snapshot, token and `SHA256SUMS`):

```sh
sudo k3s etcd-snapshot ls
sudo k3s etcd-snapshot delete <name>
```

## Rolling back

First remove `k3s-secrets-encryption.yaml` from
`clusters/k8s-prod/node-ops/kustomization.yaml`, so the NodeOp reaches no
further server while you roll back.

Before step 8 nothing is encrypted. The flag with a key-less configuration
changes nothing; removing it again needs a superseding NodeOp that deletes the
`/oem` file and `/etc/rancher/k3s/config.yaml.d/96-secrets-encryption.yaml`
in the same step.

After step 8, on S1:

```sh
sudo k3s secrets-encrypt disable
```

This puts the plaintext provider first and keeps the key for reading. It also
starts rewriting the Secrets, but without waiting for the API server to load
the new configuration, so some may still be written encrypted; and
`reencrypt` refuses `secretbox`. So:

1. Restart all servers as in step 9.
2. Rewrite every Secret as in step 10.
3. Check `status` shows `Disabled` with all hashes matching.
4. Wait and restart as in step 13, so old encrypted revisions are gone, then
   check that the grep in step 12 counts no `k8s:enc:` values.

Only then may the flag go. A server started without it cannot read a Secret
that is still encrypted.

Last resort is restoring the step 2 snapshot with k3s'
`server --cluster-reset --cluster-reset-restore-path=<snapshot>` procedure;
read k3s' current documentation at the time you need it.
