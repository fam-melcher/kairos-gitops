# Node changes

This repository cannot edit files on the k3s/Kairos nodes directly. Everything
below is a specification for what must exist on each of the three `k8s-prod`
server nodes, and how it gets there, per `opencode/agents/reports/k3s-kairos-01.md`.

## What must exist on each node

k3s embeds kube-apiserver in-process — there is no static-pod manifest to
edit. The apiserver's extra flags come from k3s's own config mechanism:
`/etc/rancher/k3s/config.yaml` plus drop-ins under
`/etc/rancher/k3s/config.yaml.d/*.yaml`, loaded regardless of how k3s was
installed or is running.

On Kairos, the durable owner of that drop-in must be a **persistent
cloud-config file under `/oem`** (Kairos's durable config layer, re-read in
lexicographic order at boot) — not a direct edit of the runtime `/etc` path,
which does not survive a reboot/upgrade on this OS.

**Exact file**: `/oem/90-k3s-oidc.yaml`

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
              - oidc-issuer-url=https://keycloak.k8s-prod.home.fam-melcher.net/realms/fam-melcher
              - oidc-client-id=kubectl
              - oidc-username-claim=preferred_username
              - oidc-groups-claim=groups
```

No `--oidc-ca-file` is planned: kube-apiserver falls back to the host's root
CA set when this flag is absent, and Keycloak's cert-manager-issued
certificate chains to Let's Encrypt's public ISRG roots, which a maintained
Kairos image should already trust. **This is unverified against the actual
node image** (no node access from this repo) — see RISKS.md #7. If it turns
out the image does not carry ISRG Root X1, the fix is adding a CA bundle file
delivery to this same cloud-config, not a different mechanism.

## Delivery mechanism: costed options

| Option | What changes | Reviewable in this repo? | Runtime cost | Recommendation |
|---|---|---|---|---|
| **(a) Three hostname-bounded `NodeOp`s** | New Application/AppProject in this repo permitted to sync `NodeOp` (does not exist today — `kairos-upgrade`'s AppProject explicitly excludes `NodeOp`, only allows `NodeOpUpgrade`, per ADR 0013/0014). One `NodeOp` per server node, each targeting exactly one `kubernetes.io/hostname` via `matchLabels`, writing `/host/oem/90-k3s-oidc.yaml`, `rebootOnSuccess: true` | Yes, fully, once the app exists | Full node reboot per node: that node's apiserver, controller-manager, scheduler, and embedded etcd member disappear until it comes back. **One at a time only** — all three nodes are etcd members; two down at once risks quorum loss. | **Recommended.** |
| (b) Change node OS/provisioning source in `kairos-configs` | External repo (not this one) adds image-shipped `/system/oem` content or install-time `k3s.args` | No | None until nodes are reprovisioned/upgraded; then same one-node-at-a-time reboot cost, typically via `NodeOpUpgrade` | Alternative if install-time ownership in `kairos-configs` is preferred; not reviewable here. |
| (c) Manual out-of-band SSH copy to `/oem` per node | Human copies the file and reboots each node by hand | No | Same reboot cost as (a) | Not recommended — no git record, least reviewable. |

**Chosen: (a).** New `NodeOp` spec per node:

```yaml
spec:
  nodeSelector:
    matchLabels:
      kubernetes.io/hostname: <one server hostname>
  command: |
    # writes /host/oem/90-k3s-oidc.yaml with the content above
  concurrency: 1
  cordon: true
  drainOptions:
    enabled: true
  rebootOnSuccess: true
  stopOnFailure: true
```

Three separate PRs/merges, one per node, each reviewed independently — ADR
0013's single-hostname guard means this cannot be one cluster-wide `NodeOp`.
This also requires a **new AppProject** scoped to allow `NodeOp` for exactly
this purpose; that AppProject's exact `sourceRepos`/`destinations`/resource
whitelist is implementer work, not specified further here since no such app
exists yet to measure against.

## Bootstrap ordering — not a fatal circularity

Kubernetes' OIDC authenticator initializes **asynchronously** (background poll
every 10s against the issuer; requests fail with `oidc: authenticator not
initialized` until ready — this is lazy, not a hard apiserver startup gate,
verified against Kubernetes source by k3s-kairos-01). A cold restart of all
three nodes can bring each apiserver up before Keycloak/Envoy/MetalLB are
themselves Ready; OIDC logins simply fail until Keycloak becomes reachable.
This matches ADR 0008's "convergence by retry, not gating" philosophy already
used elsewhere in this repo — no special handling is required.

## Verification gate before first rollout — PASSED

Per security-01 finding #7: verify the real Kairos node image's CA trust
store contains ISRG Root X1 (or that Let's Encrypt's chain otherwise
validates) before applying the first `NodeOp`. **Confirmed on
`node-cf1b52c0`**: both ISRG Root X1 and X2 present in
`/etc/ssl/certs/ca-certificates.crt`. No `--oidc-ca-file` needed; rollout may
proceed.

</content>
