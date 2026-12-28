# Runbook — upgrading Kairos on a cluster

One `NodeOpUpgrade` upgrades the whole cluster, one node at a time. The design
and the evidence for that are in [ADR 0014](../adr/0014-kairos-upgrades-one-reviewed-nodeopupgrade.md);
this is the procedure.

**Do not land any change under `clusters/<cluster>/upgrades/` while a round is
running.** `prune: true` deletes the in-flight object, which cascade-deletes its
`NodeOp` and Jobs, and the controller does not uncordon on deletion — the node
stays cordoned with nothing left to release it. From operator v0.5.0 the only
exception is a node that is still draining: it is uncordoned.

## 1. Before the pull request

```sh
kubectl get nodes -o wide                       # all Ready, none SchedulingDisabled
kubectl -n kube-system get pods                 # nothing pending or crashlooping
sudo k3s etcdctl endpoint status --cluster -w table   # every member healthy
```

Take an etcd snapshot and copy it off the node — see
[etcd-snapshot.md](etcd-snapshot.md).

Pre-pull the target image on **every** node. The preflight Pod has a hard-coded
120 second deadline that covers pulling *and* unpacking the image; a node that
misses it is marked Failed, `stopOnFailure` halts the round, and the manifest's
name is burned (a retry needs a new name).

```sh
sudo k3s crictl pull <target image>
```

Note the version the nodes run now, for the comparison afterwards:

```sh
grep KAIROS_VERSION /etc/kairos-release
```

## 2. The pull request

The pull request is normally generated. The planner prints the plan as JSON:

```sh
python3 .github/scripts/kairos_upgrade_plan.py
```

and writes the change and the pull request body for one cluster and lane:

```sh
python3 .github/scripts/kairos_upgrade_plan.py --cluster k8s-prod --lane review --apply --notes /tmp/body.md
```

The result replaces the round file listed under `clusters/<cluster>/upgrades/`
with a new one and updates that directory's `kustomization.yaml` — it does not
add a second round. (When nothing is listed yet, it adds the file, taking the
last round from git history as the current state.) The target version goes in the file name and in
`metadata.name` — a reused name is a spec update, whose behaviour upstream
declares undefined. The generated file looks like this:

```yaml
apiVersion: operator.kairos.io/v1alpha1
kind: NodeOpUpgrade
metadata:
  name: hadron-prod-v0-4-1
  namespace: kairos-system
spec:
  image: quay.io/kairos/hadron:v0.4.1-standard-amd64-generic-<kairos>-k3s-<k3s>-k3s1
  nodeSelector:
    matchLabels:
      kairos.io/managed: "true"
  concurrency: 1
  stopOnFailure: true
```

Pair it with a `kairos-configs` pull request bumping `scripts/build-iso.sh`, so a
node reinstalled from an ISO does not come back older than the cluster. Neither
merges without the other.

CI rejects the manifest if it does not bound itself: no selector, two node
operations in one pull request, `matchExpressions`, `concurrency` other than 1
without a hostname, a missing `stopOnFailure`, or `force: true` on a
cluster-wide round.

## 3. While it runs

```sh
kubectl -n kairos-system get nodeopupgrade,nodeop -w
kubectl get nodes -w
kubectl -n kairos-system get nodeop <name> -o jsonpath='{.status.nodeStatuses}' | jq
```

Expected per node: `Preflight` → `Draining` → `Running` → `Completed` with
`rebootStatus: pending` → node goes NotReady → node returns Ready →
`rebootStatus: completed`, and only then does the next node start. A node
already at the target version is skipped by preflight without a reboot.

From operator v0.5.0, a drain that has not finished within 5 minutes marks the
node Failed and uncordons it. With `stopOnFailure: true` that stops the round,
and its name is burned: start a new round with a new name (ADR 0018). A
`NodeOpUpgrade` cannot change the timeout. It creates the `NodeOp` with
`DrainOptions{Enabled: true}` only, and its spec has no drain field. The node
status message names the Pods that blocked the drain (`Drain timed out after
5m0s; waiting for Pods to leave the node: …`). The same 5 minutes also cover
the wait for the reboot Pod to be ready, including its image pull; the message
then says so instead of naming Pods. A CNPG instance can take up to
180 s to stop (ADR 0021), which leaves about 2 minutes of margin.

If a node fails, the round stops there by `stopOnFailure`. Except after a drain
timeout (above), the failed node stays cordoned on purpose — see [node-upgrade-abort.md](node-upgrade-abort.md) and
[node-upgrade-rollback.md](node-upgrade-rollback.md).

## 4. After

```sh
kubectl get nodes -o custom-columns=NAME:.metadata.name,KUBELET:.status.nodeInfo.kubeletVersion
ssh <node> 'grep KAIROS_VERSION /etc/kairos-release; k3s --version'
sudo k3s etcdctl endpoint status --cluster -w table
```

There is nothing to close. The round stays listed, so a new or replaced node
gets it within about five minutes (already-upgraded nodes are skipped by
preflight). The next round replaces it — see
[ADR 0018](../adr/0018-persistent-upgrade-round-and-automated-proposals.md).

Read a round's Job logs within 7 days after each Job finished
(`kubectl -n kairos-system logs job/<name>`). Then Kubernetes removes the Job
and only the NodeOp status message remains (ADR 0040).

## Stopping automatic rounds

Auto-lane pull requests merge themselves once the required checks pass. To stop
that for a while, open an issue (or a pull request) with the label
`kairos-upgrade-blocked`. While any open item carries the label, the
kairos-upgrade workflow holds auto-merge and turns it off on pull requests that
had it. Close the issue to resume. Auto-merge is also held for
`min_round_gap_hours` after the cluster's round file last changed on `main`.

To stop automatic rounds altogether, set `"unattended": false` in
`.github/kairos-upgrade.json`. Scheduled runs then only plan and report in the
job summary, and no auto-merge is enabled. A pull request that already has
auto-merge on keeps it, because dry runs change nothing; switch it off by hand
with `gh pr merge --disable-auto <number>`. Review-lane pull requests are never
auto-merged.
