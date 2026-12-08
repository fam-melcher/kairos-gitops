# Runbook: switch the CNI from Flannel to Cilium

Implements [ADR 0028](../adr/0028-cilium-as-cni.md). One maintenance window;
every service is down from step 3 until step 5. Run the steps in order and
stop at any check that does not match.

S1, S2, S3 are the three servers; S1 is the one you take the snapshot on.
"Workstation" is the admin machine with `kubectl` and `helm` and the cluster
kubeconfig, which talks to the API through the control-plane VIP.

As long as SSH to the servers works, nothing is lost: every step up to the
snapshot restore can be undone from a shell on the servers.

## Facts this runbook relies on

- With `flannel-backend: none` k3s no longer sets containerd's CNI
  directories, so containerd uses `/opt/cni/bin` and `/etc/cni/net.d`, the
  chart's defaults; both are persistent on Kairos. With Flannel, k3s writes
  its `10-flannel.conflist` to `/var/lib/rancher/k3s/agent/etc/cni/net.d` and
  rewrites it when Flannel is back.
- Every node is a server. Cilium's agents reach the API server on their own
  node (`127.0.0.1:6443`), so they do not depend on the control-plane VIP.
- The workstation kubeconfig logs in through the identity provider, which runs
  in the cluster. While the cluster is down, use `sudo k3s kubectl` on a server
  (admin client certificate, local API server).
- `flannel-backend` and `disable-network-policy` are in k3s' critical
  configuration, which a server joining the embedded etcd compares against the
  cluster (`CriticalControlArgs`, `pkg/daemons/config/types.go`;
  `compareConfig`, `pkg/cluster/bootstrap.go`). `disable-kube-proxy` is not
  compared, but is set on every server all the same.
- The pod CIDR stays 10.42.0.0/16; each node keeps the /24 k3s assigned to it
  (`kubectl get nodes -o custom-columns=N:.metadata.name,CIDR:.spec.podCIDR`).
- The servers share one L2 segment, which native routing needs.
- kube-vip, the MetalLB speakers and the Ceph CSI node plugin run on the host
  network and do not depend on the pod network.

## 0. Before the window

- The `cilium` Argo CD application is merged but not yet listed in
  `clusters/k8s-prod/kustomization.yaml`.
- Render the manifests on the workstation from exactly the chart version and
  values the application uses, and keep the file for step 4. The script reads
  both from `clusters/k8s-prod/apps/cilium/version-patch.yaml`:

  ```sh
  scripts/render-cilium.sh > cilium.yaml
  ```

- Requirements on the workstation: `kubectl`, `helm`, `kustomize`, `yq`
  (mikefarah), `jq` and the `cilium` CLI, same minor version as the chart.
- All nodes Ready, all Argo CD applications Synced and Healthy.
- Argo CD loses its own network in step 3 and returns after step 5; do not
  sync anything by hand during the window.

## 1. Snapshot

On S1, as in [etcd-snapshot.md](etcd-snapshot.md), with
`--name pre-cilium-$(date +%F)`. Look up the exact file name with
`sudo k3s etcd-snapshot ls`.

Copy the snapshot, the server token and the secrets encryption configuration
to the workstation, into a new directory. Without the encryption configuration
the snapshot's Secrets cannot be read after a restore elsewhere (ADR 0027).

```sh
umask 077
mkdir pre-cilium && cd pre-cilium
ssh <S1> "sudo sh -c 'cat /var/lib/rancher/k3s/server/db/snapshots/<file>'" > snapshot
ssh <S1> "sudo sh -c 'cat /var/lib/rancher/k3s/server/token'" > token
ssh <S1> "sudo sh -c 'cat /var/lib/rancher/k3s/server/cred/encryption-config.json'" > encryption-config.json
sha256sum snapshot token encryption-config.json > SHA256SUMS
```

Compare the sums with `sudo sh -c 'cd /var/lib/rancher/k3s/server && sha256sum db/snapshots/<file> token cred/encryption-config.json'`
on S1. **These files give full access to the cluster.** Keep them on an
encrypted disk outside any cloud-synced folder.

## 2. Write the k3s settings on every server

On S1, S2 and S3:

```sh
sudo mkdir -p /etc/rancher/k3s/config.yaml.d
sudo tee /etc/rancher/k3s/config.yaml.d/97-cilium.yaml >/dev/null <<'EOF'
flannel-backend: none
disable-network-policy: true
disable-kube-proxy: true
EOF
```

Nothing changes until k3s restarts.

## 3. Reboot all three servers

Reboot S1, S2 and S3 together. The reboot clears `flannel.1`, `cni0` and
kube-proxy's rules, and every pod gets a fresh sandbox when its node returns.

```sh
ssh <node> sudo reboot    # on S1, S2, S3
```

When k3s is up again, on each server:
`sudo grep -n cni /var/lib/rancher/k3s/agent/etc/containerd/config.toml` finds
no `cni` section, and `sudo journalctl -u k3s -b` shows no "critical
configuration mismatched". The nodes are `NotReady` (no CNI yet) and the VIP
may not answer: kube-vip's pods need the pod network.

If a server does not come back: its drop-in differs. Compare the three files.

## 4. Install Cilium

The workstation kubeconfig logs in through the identity provider, which runs
in the cluster and is down now. Use the admin kubeconfig on a server instead,
which authenticates with a client certificate against the local API server:

```sh
ssh <S1> "sudo k3s kubectl apply --server-side \
  --field-manager=argocd-controller -f -" < cilium.yaml
ssh <S1> "sudo k3s kubectl -n kube-system rollout status ds/cilium --timeout=10m"
ssh <S1> "sudo k3s kubectl -n kube-system exec ds/cilium -- cilium-dbg status --brief"
```

The field manager is the one Argo CD uses, so it takes over the objects
without ownership conflicts in step 6. Expect the agents on all three nodes
and the operator to be ready, and all nodes `Ready` within a few minutes
(`sudo k3s kubectl get nodes`). On a server, `ls /etc/cni/net.d` shows
`05-cilium.conflist`. Then kube-vip elects a leader and the VIP answers again,
which also shows that the cluster survives a cold start. The Hubble
certificates come from a one-shot certgen Job, so the Hubble pods start once
it has completed.

## 5. Wait for the workloads

Wait until all pods are Running (`kubectl get pods -A | grep -v Running`
shows only Completed ones). CloudNativePG pods may take a few minutes to
reattach their volumes. Argo CD returns by itself.

## 6. Hand Cilium to Argo CD

Before adding `apps/cilium`, both of these must show nothing:

```sh
scripts/render-cilium.sh | diff - cilium.yaml
kubectl diff --server-side --field-manager=argocd-controller -f cilium.yaml
```

A difference means git differs from what step 4 applied: stop and compare.
Then add `apps/cilium` to `clusters/k8s-prod/kustomization.yaml` and merge. The
application starts OutOfSync only for the tracking annotation; auto-sync adds
that metadata and changes nothing else. The Hubble certificates are no part of
the diff: the Job creates them at runtime, the chart's default method would
draw new ones on every render. If the certgen Job stays OutOfSync, add the
annotation `argocd.argoproj.io/compare-options: ServerSideDiff=true` to the
Application.

## 7. Check

- `cilium status`: all green, `KubeProxyReplacement: True`, and
  `Cluster Pods: N/N managed by Cilium`.
- On each server: `ip link show flannel.1` fails, `ip route` shows routes to
  the other nodes' pod /24s via their node address, and
  `sudo nft list ruleset | grep -c KUBE-SVC` is 0 (if `nft` is missing, skip
  this check).
- `cilium connectivity test`. It creates its own namespace; label it
  `pod-security.kubernetes.io/enforce=privileged` first, delete it afterwards.
- DNS from a pod, a Service from another node, the LoadBalancer address of the
  Gateway from outside the cluster.
- Login through the identity provider, an image push to the registry, one
  self-hosted runner job.
- Existing NetworkPolicies still apply: a pod outside an allowed namespace is
  refused. `hubble observe --verdict DROPPED` shows only expected drops.

## 8. Make the settings declarative

Merge the NodeOp that writes `97-cilium.yaml` through `/oem` (ADR 0016). The
values now match on every server, so its rolling reboot is safe.

## Rolling back

Before step 4: on every server delete `97-cilium.yaml`, then reboot all
three. Flannel comes back as before.

After step 4:

1. If `apps/cilium` is already in `clusters/k8s-prod/kustomization.yaml`,
   remove it and merge first. The application's finalizer deletes its
   objects, which removes the network; that is intended here.
2. On S1 (the identity provider may be down), with `sudo k3s kubectl`:
   `ssh <S1> "sudo k3s kubectl delete -f -" < cilium.yaml`, then
   `delete ns cilium-secrets`, then
   `-n kube-system delete secret hubble-server-certs hubble-relay-client-certs hubble-ui-client-certs cilium-ca`
   (the certgen Job's runtime Secrets; ignore the ones that do not exist) and
   delete the CRDs the operator created (`get crd -o name | grep cilium.io`).
3. On every server delete `97-cilium.yaml` and `/etc/cni/net.d/05-cilium.conflist`.
4. Reboot all three servers, which also removes Cilium's eBPF programs and
   interfaces.

Last resort: restore the snapshot from step 1 with k3s'
`server --cluster-reset --cluster-reset-restore-path=<snapshot>` procedure,
reading k3s' documentation at the time. If that fails too, rebuild the cluster
from this repository.
