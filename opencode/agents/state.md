# State

Run started: 2026-09-16. Invocation ceiling: 24 (stop expanding scope at 20).

## Done conditions

| # | Condition | Status |
|---|---|---|
| G1 | `opencode/human/DESIGN.md` explains the whole design, incl. rejected alternatives | ☑ |
| G2 | Every new file under `opencode/human/tree/`, at its real repo path | ☑ |
| G3 | Every change to an existing file is a unified diff under `opencode/human/patches/` | ☑ |
| G4 | `kustomize build` succeeds for `.../apps/keycloak` and `.../resources`, recorded in `opencode/human/VERIFY.md` | ☑ |
| G5 | Node-level changes specified in `opencode/human/NODE-CHANGES.md` | ☑ |
| G6 | `opencode/human/OPEN-QUESTIONS.md` lists assumptions and human-only inputs | ☑ |
| G7 | `opencode/human/RISKS.md` records accepted security findings | ☑ |

## Repo facts absorbed (from ADRs 0001–0014)

- App-of-apps, two-level: `base/<app>/` (cluster-neutral) + `clusters/<name>/apps/<app>/`
  (overlay: `version-patch.yaml` for scalar values and/or `source.path` repoint, optionally
  `resources/` for per-cluster content) + one line in `clusters/<name>/kustomization.yaml`.
  Base is never independently deployable (ADR 0001, 0005).
- Strategic merge patch only for scalar overrides; never patch a list (ADR 0002). Per-cluster
  *content* (not values) goes via patched `spec.source.path` pointing back at this repo's own
  `clusters/<name>/apps/<app>/resources/` (ADR 0007), name `version-patch.yaml` even when it
  carries path too (existing misnomer, not to be fixed opportunistically).
  Helm-values-carrying apps get a second patch file `helm-values-patch.yaml` (ADR 0010).
  values that don't differ per cluster go in the base's `helm.values`, not the overlay (ADR 0011).
- Install from the project's own official artifact (upstream Kustomize dir or Helm chart —
  whichever is the *complete* artifact upstream ships), never vendor/rewrite upstream content
  (ADR 0004, 0010, 0012).
- `ServerSideApply=true` iff measured/documented necessity (annotation size >262144B, or
  upstream says so). Do not add unused sync options (ADR 0003, 0006, 0011, 0012).
- `CreateNamespace=true` XOR the upstream artifact ships the Namespace itself — never both
  own it (ADR 0004 failure mode; 0006, 0010, 0012 each pick one side).
- No sync waves anywhere — `Application` has no health assessment in this ArgoCD (v3.4.5,
  cluster-install). Ordering across Applications converges by `retry` (`limit:10`, backoff
  10s→3m cap) + `SkipDryRunOnMissingResource=true` on the app syncing CRs whose CRDs another
  app installs (ADR 0008). Only use this when two *different* Applications have a CRD/CR or
  webhook race; a self-contained app (CRDs+CRs in one sync) needs neither (ADR 0012).
- `ignoreDifferences` only for structurally certain drift (e.g. `caBundle` on a webhook config
  that ships empty and is patched at runtime) — never speculative (ADR 0006, 0012).
- No secret-management tooling exists or is being added. Hand-applied `kubectl` Secrets are
  the established pattern (two precedents: `ceph-csi-rbd-credentials`, Cloudflare API token).
  Any such secret must be listed in a checklist in `DESIGN.md` (ADR 0010, 0011).
- `AppProject` per app only when it's genuinely privileged/distinct (kairos-operator got one
  at ADR 0013 because of its node-level blast radius; `kairos-upgrade` got its OWN, narrower,
  project rather than sharing — ADR 0014). Most apps run under `project: default`. Decide
  per ADR 0013 §"Where the AppProject lives": inline in `base/<app>/` alongside the
  Application, listed in the same kustomization.yaml, if genuinely warranted.
- Gateway API (Envoy Gateway) is the only ingress; no `Ingress` objects. One `Gateway` per
  cluster, HTTP-only wildcard listener today (`*.k8s-prod.home.fam-melcher.net` →
  `192.168.30.3`), TLS added via cert-manager Gateway-API annotation
  (`cert-manager.io/cluster-issuer`) on a listener — NOT a standalone `Certificate` object.
  `allowedRoutes.namespaces.from: All` — anyone able to create an HTTPRoute in any namespace
  can publish on the cluster's Gateway (accepted, LAN-only).
- cert-manager is installed (`cert-manager` namespace), two ClusterIssuers exist on prod:
  Let's-Encrypt production (used on prod) — DNS-01 via Cloudflare, `dns01RecursiveNameserversOnly`.
  New HTTPRoute/Gateway listener for Keycloak should reuse this, not invent new PKI plumbing.
- Storage: `ceph-csi-rbd` StorageClass exists on `k8s-prod` only (pool `k8s-prod-rbd`,
  replicated 3/2, ~1.2TiB). Use it for Keycloak's DB PVC if Postgres runs in-cluster.
- Three k3s server nodes (embedded etcd), no workers/taints, k3s v1.35.8, Kairos v4.3.0.
  No kubeconfig ever touches this machine; nothing is verified by contacting the cluster —
  only `kustomize build` and reading upstream docs/source.
- CI: `render.yml` builds every root; `nodeop-guard.yml` guards NodeOp/NodeOpUpgrade blast
  radius (irrelevant to Keycloak unless it somehow needs a NodeOp — it should not).
- One maintainer, no second reviewer — do not propose "someone reviews it" as a control.

## Scope reminders

In scope: Keycloak app+DB, its realm, exposure (Gateway/HTTPRoute/TLS), PKI trust chain to
the apiserver (`--oidc-*` flags or equivalent), Kubernetes RBAC objects binding Keycloak
groups to permissions.

Out of scope (one-line mention only, park in OPEN-QUESTIONS.md "Deferred"): CI/workload
identity federation, GitHub Actions runners, DB backup, NetworkPolicy baselines, secret
tooling, audit-log shipping, admission policies, unrelated app changes.

Do not open: `IMPLEMENTATION-PLAN-PRODUCTION-*.md`, `kairos-operator-upgrade-plan*.md`,
`*-VERDICT.md`, `tmp/**`, `.claude/**`.

## Invocation log pointer

See `opencode/agents/loop-log.md`.

## Next action

All seven done conditions are met. Run complete. See
`opencode/agents/loop-log.md` for the full 20-ish-invocation trail and
`opencode/human/OPEN-QUESTIONS.md` for what remains for a human to decide or
supply (StorageClass name, groups-claim format confirmation, NodeOp
AppProject approval, bootstrap Secret application, and the operator RBAC
audit gate recorded in RISKS.md #4).
