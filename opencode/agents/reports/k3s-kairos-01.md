# k3s-kairos-01 — k3s apiserver OIDC delivery on Kairos nodes

1. **How k3s receives extra apiserver flags.**  
   **Verified upstream:** K3s documents `--kube-apiserver-arg` as a **k3s server flag**, and documents the config-file equivalent in `/etc/rancher/k3s/config.yaml` plus drop-ins in `/etc/rancher/k3s/config.yaml.d/*.yaml`. It also documents that the config file is loaded regardless of how k3s is installed or executed. K3s’ CIS self-assessment additionally states: **“By default, K3s embeds the api server within the k3s process. There is no API server pod specification file.”** So this is **not** a static-pod manifest edit. It is a k3s server config/flag input that k3s turns into the embedded kube-apiserver invocation.  
   **Precise mechanism:** add repeated `kube-apiserver-arg` entries in k3s config, e.g.
   ```yaml
   kube-apiserver-arg:
     - oidc-issuer-url=https://keycloak.k8s-prod.home.fam-melcher.net/realms/kairos
     - oidc-client-id=kubectl
     - oidc-username-claim=preferred_username
     - oidc-groups-claim=groups
   ```
   A systemd override is another possible carrier for raw `k3s server ... --kube-apiserver-arg ...` flags, but upstream recommends the config file when you want configuration independent of the install script. **Inferred:** on your Kairos nodes, the practical carrier should be a file written into `/etc/rancher/k3s/config.yaml.d/`, not editing the unit `ExecStart` directly.

2. **Where k3s config lives on Kairos, and whether that means image rebuild or runtime delivery.**  
   **Verified upstream:** k3s reads `/etc/rancher/k3s/config.yaml` and `/etc/rancher/k3s/config.yaml.d/*.yaml`.  
   **Verified upstream (Kairos):** Kairos says persistent configuration is the cloud-config layer; `/oem` and optionally `/usr/local/cloud-config` persist across reboot and are re-read in lexicographic order, while `/system/oem` is the image-shipped default. Kairos also says only persistent cloud-config is durable, and its customization docs treat runtime rootfs paths as not the durable source of truth.  
   **Inference I am confident in:** the *effective k3s config file path* is under `/etc`, but on Kairos the durable owner should be a persistent cloud-config file in `/oem` (or `/usr/local/cloud-config`) that materializes `/etc/rancher/k3s/config.yaml.d/90-oidc.yaml` on boot. Therefore this change does **not inherently require a new OS image build**. What would require external `kairos-configs` work is choosing to express it as install-time `k3s.args` in the node image/provisioning config instead of as a day-2 `/oem` cloud-config drop.

3. **What `NodeOp` can and cannot do here.**  
   **Verified upstream:** `NodeOp` “spawns a privileged Pod on each matching node, automatically mounting the host's root filesystem,” and Kairos’ own after-install docs explicitly recommend using `NodeOp` to push config into `/host/oem/...` and reboot. So `NodeOp` **can write arbitrary node files** reachable via the host mount; placing an OIDC config cloud-config file under `/host/oem/` is directly documented-by-example.  
   **Verified locally:** ADR 0013 records the operator’s runtime blast radius and that `spec.command` is arbitrary command execution in a privileged, HostPID context with host filesystem access; ADR 0014 and `base/kairos-upgrade/appproject.yaml` show `NodeOp` is deliberately **excluded** from the existing `kairos-upgrade` AppProject.  
   **Inferred:** `NodeOp` can also restart `k3s` if you author a command that enters the host namespaces, e.g. `nsenter -t 1 -m -u -i -n -p systemctl restart k3s`, but that restart path is not what Kairos documents by example; the documented/persistent pattern is “write `/oem` config, then reboot.”  
   **CI/project constraint:** today this repo cannot sync a `NodeOp` from git at all. `kairos-upgrade` only whitelists `NodeOpUpgrade`; `kairos-operator` only allows the upstream repo into `operator-system`. A repo-driven `NodeOp` for this purpose needs its **own Application/AppProject** (or a reviewed widening of an existing one). ADR 0013’s guard would permit it only if it targets **one hostname**. A cluster-wide `NodeOp` with `concurrency: 1` is **not** allowed; that relaxed mode is `NodeOpUpgrade`-only.

4. **Costed delivery options for the OIDC flags on all three server nodes.**  
   **(a) Three bounded `NodeOp`s, one node per PR/run — recommended if you want this repo to review the change.**  
   - **What changes:** add a new Application/AppProject in this repo that is allowed to sync `NodeOp`; then create one hostname-bounded `NodeOp` per server. Each NodeOp writes `/host/oem/90-k3s-oidc.yaml` and uses `rebootOnSuccess: true`.  
   - **Approvals:** normal repo review **plus** a one-time review of the new AppProject/CI scope.  
   - **Runtime cost:** each node reboot restarts that node’s whole `k3s` process, which means **that node’s apiserver, controller-manager, scheduler, and embedded etcd member go away temporarily**. Because all three nodes are control-plane servers, doing more than one at once risks etcd quorum loss. One at a time leaves **2/3 etcd** and **2/3 apiservers** up.  
   - **Reviewability in this repo:** yes, fully, once the NodeOp app exists.  
   - **Sharp edge:** ADR 0013’s guard means this is realistically **three separate PRs/merges** for three nodes.

   **(b) Change the node OS/provisioning source in `kairos-configs`.**  
   - **What changes:** external repo adds either image-shipped `/system/oem` content or provision-time cloud-config/`k3s.args`.  
   - **Approvals:** human action in that separate repo; not reviewable here except as a note.  
   - **Runtime cost:** none until nodes are reprovisioned or upgraded to a new image. The *rollout* then costs one node reboot per node, usually via `NodeOpUpgrade`, with the same one-apiserver/one-etcd-member temporary loss per node.  
   - **Reviewability in this repo:** no.  
   - **Best property:** strongest permanence; the setting exists from install time onward.

   **(c) Manual out-of-band SSH copy to `/oem` per node.**  
   - **What changes:** no git change required; human copies a cloud-config file to `/oem` and reboots each node manually.  
   - **Approvals:** outside git.  
   - **Runtime cost:** same one-node-at-a-time reboot cost as above.  
   - **Reviewability in this repo:** none.  
   **Recommendation:** choose **(a)** for reviewability, or **(b)** if you want install-time ownership in `kairos-configs`. I do **not** recommend “edit `/etc/rancher/k3s/config.yaml` and restart k3s” as the durable design on Kairos; it is the least reviewable and least reboot-persistent form.

5. **OIDC CA certificate delivery, if Keycloak uses cert-manager Let’s Encrypt.**  
   **Verified upstream:** kube-apiserver’s OIDC code says if no `oidc-ca-file`/CA content is provided, it uses the **host’s root CA set**. The `--oidc-ca-file` flag is only for overriding that trust.  
   **Verified upstream:** Let’s Encrypt chains to public ISRG roots (`ISRG Root X1` / `X2`).  
   **Inferred for this specific cluster image, because I have no node access:** a maintained Kairos base distro should already trust Let’s Encrypt, so a custom `--oidc-ca-file` is probably unnecessary. That eliminates the separate “deliver CA bundle to nodes” problem entirely.  
   **Safest design default:** if Keycloak presents a normal Let’s Encrypt chain, set **no `oidc-ca-file` at all**. Only revisit node CA-file delivery if Keycloak ends up using a private CA or a nonstandard chain.

6. **Whether issuer reachability is a fatal bootstrap dependency.**  
   **Verified from Kubernetes source, not just prose:** the OIDC authenticator is initialized **asynchronously**. The code comment on `oidc.New(...)` says this “enables self-hosted providers, providers that run on top of Kubernetes itself.” It starts a background poll every 10 seconds to initialize against the issuer; until ready, token auth returns `oidc: authenticator not initialized`. That is lazy failure on OIDC auth requests, **not** a hard kube-apiserver startup gate.  
   **Implication for your topology:** Keycloak behind Envoy Gateway + MetalLB on these same three nodes is **not a fatal circular bootstrap**. On cold start, a node’s apiserver can come up before Keycloak is reachable; OIDC logins fail until Keycloak becomes reachable and discovery/JWKS fetch succeeds. That matches ADR 0008’s “convergence by retry, not gating” philosophy.  
   **Cost note:** restarting a server node to pick up the OIDC config *does* restart that node’s apiserver immediately. But once restarted, the apiserver should still start even if Keycloak is briefly unavailable.

7. **Recommended content for `opencode/human/NODE-CHANGES.md`.**  
   I recommend it specify **one hostname-bounded NodeOp per node** that writes a persistent `/oem` cloud-config, not a direct edit of `/etc/rancher/k3s/config.yaml`.  
   **Exact file to place on each node:** `/oem/90-k3s-oidc.yaml`
   ```yaml
   #cloud-config
   stages:
     initramfs:
       - name: "write k3s OIDC drop-in"
         commands:
           - mkdir -p /etc/rancher/k3s/config.yaml.d
         files:
           - path: /etc/rancher/k3s/config.yaml.d/90-oidc.yaml
             permissions: 0600
             owner: 0
             group: 0
             content: |
               kube-apiserver-arg:
                 - oidc-issuer-url=https://keycloak.k8s-prod.home.fam-melcher.net/realms/kairos
                 - oidc-client-id=kubectl
                 - oidc-username-claim=preferred_username
                 - oidc-groups-claim=groups
   ```
   **Exact delivery mechanism:** a `NodeOp` whose `spec.nodeSelector.matchLabels` names exactly one `kubernetes.io/hostname`, whose `spec.command` writes that file to `/host/oem/90-k3s-oidc.yaml`, and whose `rebootOnSuccess: true`, `cordon: true`, `drainOptions.enabled: true`, `concurrency: 1`, `stopOnFailure: true`. Repeat once per server node.  
   **Apply cost:** each application is a full node reboot. On each reboot, that node’s apiserver and local embedded etcd member disappear temporarily; because all three nodes are control-plane servers, **never run two at once**. No extra CA file is recommended if Keycloak uses Let’s Encrypt.

Summary:
- k3s OIDC flags are delivered through k3s config, not static pod edits.
- On Kairos, the durable owner should be `/oem` cloud-config that writes `/etc/rancher/k3s/config.yaml.d/90-oidc.yaml`.
- `NodeOp` can deliver that file, but this repo needs its own NodeOp Application/AppProject first.
- Cluster-wide NodeOp is not allowed by current guardrails; one hostname per NodeOp.
- If Keycloak uses Let’s Encrypt, do not plan a custom `oidc-ca-file` by default.
- OIDC issuer unreachability is a delayed-convergence issue, not a fatal apiserver startup blocker.
DONE
