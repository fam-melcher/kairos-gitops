# Runbook — cluster-wide default deny

Why it looks like this: ADR 0029. One step at a time; wait for the result
before the next.

## 1. Check the audit-mode setting

After the audit-mode change is merged and synced:

```sh
kubectl -n kube-system get cm cilium-config -o jsonpath='{.data.policy-audit-mode}'
```

It must print `true`.

## 2. Restart the agents

The chart does not restart them on a ConfigMap change.

```sh
kubectl -n kube-system rollout restart ds/cilium
```

## 3. Wait for the rollout

```sh
kubectl -n kube-system rollout status ds/cilium
```

## 4. Check audit mode on every agent

```sh
for p in $(kubectl -n kube-system get pod -l k8s-app=cilium -o name); do
  echo "$p"
  kubectl -n kube-system exec "$p" -c cilium-agent -- cilium-dbg config | grep PolicyAuditMode
done
```

Every line must end in `Enabled`. If one does not, stop: do not merge the
policy.

## 5. Check the export file on every agent

```sh
for p in $(kubectl -n kube-system get pod -l k8s-app=cilium -o name); do
  echo "$p"
  kubectl -n kube-system exec "$p" -c cilium-agent -- ls -l /var/lib/cilium-audit
done
```

Every agent lists `events.log` once it has exported a flow; the directory may
be empty until the first AUDIT verdict.

## 6. Merge the policy change

Merge the pull request that adds `cluster-network-policy`.

## 7. Sync the application by hand

The application has no automated sync. In the Argo CD UI, or:

```sh
argocd app sync cluster-network-policy
```

## 8. Check the policy is valid

```sh
kubectl get ccnp default-deny
```

The `Valid` column shows `True`.

## 9. Check an endpoint sees the policy (optional)

```sh
kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg endpoint list
```

Endpoints the policy selects show their policy status with `(Audit)`.

## 10. Observe: the export file

On each agent:

```sh
kubectl -n kube-system exec <cilium pod> -c cilium-agent -- tail -n 50 /var/lib/cilium-audit/events.log
```

Each line is one flow the policies would drop. Note namespace, source and
destination, and write the allow policy for it. Repeat for some days.

## 11. Observe: one node, live

In audit mode:

```sh
kubectl -n kube-system exec ds/cilium -c cilium-agent -- hubble observe --verdict AUDIT
```

In enforcement mode:

```sh
kubectl -n kube-system exec ds/cilium -c cilium-agent -- hubble observe --verdict DROPPED
```

This shows only the node of the pod `ds/cilium` picks.

## 12. Observe: the whole cluster, live

Open the relay port:

```sh
kubectl -n kube-system port-forward svc/hubble-relay 4245:80
```

In a second terminal:

In audit mode:

```sh
hubble observe --server localhost:4245 --verdict AUDIT
```

In enforcement mode:

```sh
hubble observe --server localhost:4245 --verdict DROPPED
```

## Roll back

The application has no automated sync, so deleting the policy holds:

```sh
kubectl delete ccnp default-deny
```

To remove it for good, delete the `apps/cluster-network-policy` entry in
`clusters/k8s-prod/kustomization.yaml` and merge.

## Enforcement

Enforcement is on since this change: `policyAuditMode` is `false`. After the
merge, the agents must be restarted with `kubectl -n kube-system rollout restart ds/cilium`,
followed by `kubectl -n kube-system rollout status ds/cilium`. Then each agent
must report `PolicyAuditMode Disabled`; use the command in step 4. Blocked
flows land in `/var/lib/cilium-audit/events.log` with verdict `DROPPED` and a
`drop_reason_desc` such as `POLICY_DENIED`. For a live view, use
`hubble observe --verdict DROPPED`.

Fast rollback without a merge: on every agent, run
`cilium-dbg config PolicyAuditMode=Enabled` in the `cilium-agent` container.
This lasts until the agent restarts. Then revert this change in git.
