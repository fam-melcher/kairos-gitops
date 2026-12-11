Goal:            Specify exactly how k3s apiserver OIDC trust configuration and Keycloak's
                 CA get delivered to three k3s server nodes running Kairos, and what a
                 NodeOp/NodeOpUpgrade can and cannot do for this.

Inputs:          opencode/agents/reports/architect-01.md (the plan this depends on).
                 Locally: docs/adr/0012-kairos-operator-from-upstream-kustomize.md,
                 docs/adr/0013-appproject-and-ci-guardrails.md,
                 docs/adr/0014-kairos-upgrades-one-reviewed-nodeopupgrade.md (you have
                 read these already if resumed; otherwise read in full). Fetch upstream:
                 k3s's documented mechanism for passing extra apiserver arguments
                 (`kube-apiserver-arg` in k3s config, or `/etc/rancher/k3s/config.yaml`),
                 and Kairos's documented mechanism for delivering files/config to an
                 immutable-root node (cloud-init stages, `/oem/`, `kairos-operator`'s
                 `NodeOp` capabilities per its README/CRD docs at
                 https://github.com/kairos-io/kairos-operator).

Answer these:
1. How does a k3s server (all 3 nodes are servers, embedded etcd, no workers) actually
   receive extra `kube-apiserver-arg` flags (e.g. `--oidc-issuer-url=...`,
   `--oidc-client-id=...`, `--oidc-username-claim=...`, `--oidc-groups-claim=...`,
   `--oidc-ca-file=...`)? Is this a static pod manifest edit, a k3s config.yaml field,
   a systemd unit drop-in, or something else? Cite the mechanism precisely.
2. Given these are Kairos nodes (immutable OS image, no persisted `/usr/local`, ADR
   0014's finding that even k3s itself comes from the image), where does k3s's own
   *config file* (as opposed to the binary) actually live, and is it inside or outside
   the immutable image layer? This determines whether a config change requires a
   NEW OS image build (out of this repo's control — image lives in `kairos-configs`)
   or can be delivered as a file drop via `kairos-operator`'s `NodeOp` at runtime.
3. Can `kairos-operator`'s `NodeOp` CRD (as opposed to `NodeOpUpgrade`) write an
   arbitrary file to a node's disk and/or restart the k3s systemd unit? What does its
   `spec.command` actually run under (privileged HostPID container, per ADR 0013's
   RBAC table) — could a `NodeOp` be used to (a) place a CA bundle file for the OIDC
   issuer, and (b) drop or edit `/etc/rancher/k3s/config.yaml` and restart k3s?
   State whether this is something this repo's CI guards (ADR 0013's nodeop-guard)
   would even permit (recall: NodeOp is intentionally excluded from `kairos-upgrade`'s
   AppProject, ADR 0014 — so a NodeOp for this purpose would need its OWN AppProject
   or to run under kairos-operator's, and needs the "one node named by hostname, or
   NodeOpUpgrade-only cluster-wide mode" bounding rule from ADR 0013/0014).
4. Given (2) and (3), what are the costed options for delivering apiserver OIDC flags
   to all 3 nodes: (a) a NodeOp per node (bounded, reviewable, but needs its own
   AppProject + CI guard change), (b) a change to the node OS image in the separate
   `kairos-configs` repo (out of this repo's control, needs a human to action there),
   (c) something else you find (e.g. Kairos's `stages` YAML applied via cloud-config
   that's baked at provision time only, vs. re-runnable). Cost each: what changes,
   who approves it, whether it needs a node reboot, whether it's reviewable in THIS
   repo at all.
5. Same delivery-mechanism question, but for the OIDC issuer's CA certificate
   (`--oidc-ca-file`) if Keycloak's TLS is issued by the existing cert-manager
   Let's-Encrypt ClusterIssuer (a PUBLIC CA, so no custom CA file may be needed at
   all — check whether Let's Encrypt's chain is already in the node's system trust
   store, which would eliminate this problem entirely. This is worth resolving
   before recommending any node file delivery for a CA).
6. Does the issuer URL need to be reachable from each node at apiserver-startup time
   (a boot-order dependency), or does k3s's apiserver retry/lazily validate OIDC
   config? If Keycloak's own address depends on Envoy Gateway + MetalLB (both
   themselves pods on these same 3 nodes), flag precisely: is there a bootstrap
   circularity where node N's apiserver can't start because it needs Keycloak, but
   Keycloak needs the apiserver's cluster to be up? State whether k3s's apiserver
   OIDC authenticator plugin fails startup or fails lazily per-request if the
   issuer is unreachable (this determines whether the circularity is fatal or just
   a delayed-convergence non-issue, per this repo's ADR 0008 philosophy of
   "convergence by retry, not gating").
7. Recommend the exact content of `opencode/human/NODE-CHANGES.md` (you are not
   writing it, just specifying what should go in it): exact file content and
   exact delivery mechanism for whichever option in Q4/Q5 you recommend, per
   goal condition G5.

Output contract: Numbered answers 1-7, each citing what you verified via fetched
upstream docs versus what you inferred, explicitly. If you cannot resolve the
boot-circularity question (Q6) with confidence, say so and propose the safest
default assumption for the design to proceed on. End with the status line.

Budget:          1800 words.

Out of scope:    Do not design the realm or Kubernetes RBAC (keycloak agent's job,
                 running in parallel with you); do not write files under opencode/human/
                 yet; do not propose changes to kairos-configs directly — flag them as
                 an option only, since this repo cannot edit that repository.
