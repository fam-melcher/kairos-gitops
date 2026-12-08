# Runbook: switch the CNI from Flannel to Cilium

Implements [ADR 0028](../adr/0028-cilium-as-cni.md). One maintenance window;
every service is down from step 3 until step 6. Run the steps in order and
stop at any check that does not match.

S1, S2, S3 are the three servers; S1 is the one you take the snapshot on.
"Workstation" is the admin machine with `kubectl` and `helm` and the cluster
kubeconfig, which talks to the API through the control-plane VIP.

As long as SSH to the servers works, nothing is lost: every step up to the
snapshot restore can be undone from a shell on the servers.

## Facts this runbook relies on

- k3s keeps its CNI plugins in `/var/lib/rancher/k3s/data/cni` and the CNI
  configuration in `/var/lib/rancher/k3s/agent/etc/cni/net.d`; both are
  persistent on Kairos. Flannel's configuration there is `10-flannel.conflist`.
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
  both from `clusters/k8s-prod/apps/cilium/version-patch.yaml` and needs
  `kustomize`, `yq`, `helm` and the repo `helm repo add cilium https://helm.cilium.io`:

  ```sh
  scripts/render-cilium.sh > cilium.yaml
  ```

- Install the `cilium` CLI on the workstation, same minor version as the chart.
- All nodes Ready, all Argo CD applications Synced and Healthy.
- Argo CD loses its own network in step 3 and returns after step 6; do not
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
sudo tee /etc/rancher/k3s/config.yaml.d/97-cilium.yaml >/dev/null <<'EOF'
flannel-backend: none
disable-network-policy: true
disable-kube-proxy: true
EOF
```

Nothing changes until k3s restarts.

## 3. Restart k3s on every server at once

Stop all three, then start all three:

```sh
sudo systemctl stop k3s     # on S1, S2, S3
sudo systemctl start k3s    # on S1, S2, S3, right after the last stop
```

Check from the workstation: the API answers through the VIP and all nodes
are `NotReady` (no CNI yet). `sudo journalctl -u k3s -b` shows no
"critical configuration value mismatch".

If a server does not come back: its drop-in differs. Compare the three files.

## 4. Install Cilium

```sh
kubectl apply --server-side -f cilium.yaml
cilium status --wait
```

Expect the agents on all three nodes and the operator to be ready, and all
nodes `Ready` within a few minutes. On a server,
`ls /var/lib/rancher/k3s/agent/etc/cni/net.d` shows `05-cilium.conflist`;
`cni.exclusive` makes Cilium rename the Flannel configuration to
`10-flannel.conflist.cilium_bak`, it does not delete it. The Hubble
certificates come from a one-shot certgen Job, so the Hubble pods start once it
has completed.

## 5. Reboot each server once

The reboot clears Flannel's interfaces (`flannel.1`, `cni0`) and the
iptables rules kube-proxy left behind. One server at a time:

```sh
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data
ssh <node> sudo reboot
# wait until the node is Ready and `cilium status` is green
kubectl uncordon <node>
```

Afterwards on each server: `ip link show flannel.1` fails, `ip route` shows
routes to the other nodes' pod /24s via their node address, and
`sudo iptables-save | grep -c KUBE-SVC` is 0.

## 6. Restart the remaining pods

Pods that were not drained in step 5 still have Flannel interfaces. Restart
every pod that is not on the host network:

```sh
kubectl get pods -A -o json \
  | jq -r '.items[] | select(.spec.hostNetwork != true)
           | "\(.metadata.namespace) \(.metadata.name)"' \
  | while read ns name; do kubectl -n "$ns" delete pod "$name" --wait=false; done
```

Wait until no pod is Pending or crashlooping. CloudNativePG pods may take a
few minutes to reattach their volumes.

## 7. Hand Cilium to Argo CD

Add `apps/cilium` to `clusters/k8s-prod/kustomization.yaml` and merge. The
application must turn Synced and Healthy without changing a running object.
A diff means the values in git differ from what step 4 applied: stop and
compare before syncing. The Hubble certificates are no part of the diff: the
Job creates them at runtime, the chart's default method would draw new ones on
every render.

## 8. Check

- `cilium status`: all green, kube-proxy replacement active.
- `cilium connectivity test`. It creates its own namespace; label it
  `pod-security.kubernetes.io/enforce=privileged` first, delete it afterwards.
- DNS from a pod, a Service from another node, the LoadBalancer address of the
  Gateway from outside the cluster.
- Login through the identity provider, an image push to the registry, one
  self-hosted runner job.
- Existing NetworkPolicies still apply: a pod outside an allowed namespace is
  refused. `hubble observe --verdict DROPPED` shows only expected drops.

## 9. Make the settings declarative

Merge the NodeOp that writes `97-cilium.yaml` through `/oem` (ADR 0016). The
values now match on every server, so its rolling reboot is safe.

## Rolling back

Before step 4: on every server delete `97-cilium.yaml`, then stop all three
k3s and start all three. Flannel comes back as before.

After step 4:

1. `kubectl delete -f cilium.yaml`.
2. On every server delete `97-cilium.yaml` and
   `/var/lib/rancher/k3s/agent/etc/cni/net.d/05-cilium.conflist` and
   `10-flannel.conflist.cilium_bak`.
3. Stop all three k3s, start all three.
4. Reboot each server once, as in step 5, to remove Cilium's eBPF programs and
   interfaces, then restart the pods as in step 6.

Last resort: restore the snapshot from step 1 with k3s'
`server --cluster-reset --cluster-reset-restore-path=<snapshot>` procedure,
reading k3s' documentation at the time. If that fails too, rebuild the cluster
from this repository.
