# Verification

`kustomize build` output for every new app-of-apps overlay and content
directory in `opencode/human/tree/`, run locally (no kubeconfig, no cluster
contact — per the orchestrator's hard constraint that no cluster may be
reached at any point).

## Commands run and results

```
$ kustomize build opencode/human/tree/clusters/k8s-prod/apps/keycloak-operator
```
**PASS** — renders the `AppProject` (measured resource-kind whitelist, see
TODO comment in `base/keycloak-operator/appproject.yaml` for the one item
still needing a rendered-manifest recheck) and the `Application` object
(`ServerSideApply=true`, `CreateNamespace=true`, `targetRevision: "26.7.4"`).

```
$ kustomize build opencode/human/tree/clusters/k8s-prod/apps/cnpg-operator
```
**PASS** — renders the `cnpg-operator` `Application` object
(`project: default`, `ServerSideApply=true`, no `CreateNamespace`,
`path: clusters/k8s-prod/apps/cnpg-operator`, `targetRevision: HEAD`).

```
$ kustomize build opencode/human/tree/clusters/k8s-prod/apps/cnpg-operator/resources
```
**PASS** — this is the one directory in this design that reaches an upstream
URL directly (CNPG's pinned single-file manifest embedded as a remote
`resources:` entry). Rendered successfully: first document is
`kind: Namespace, name: cnpg-system` (confirms keycloak-01's earlier
verification), followed by CNPG's CRDs (`backups.postgresql.cnpg.io` and
others) and controller manifests.

```
$ kustomize build opencode/human/tree/clusters/k8s-prod/apps/keycloak-config
```
**PASS** — renders the `keycloak-config` `Application` object
(`project: default`, `SkipDryRunOnMissingResource=true`, `retry` block,
`path: clusters/k8s-prod/apps/keycloak-config/resources`,
`targetRevision: HEAD`).

```
$ kustomize build opencode/human/tree/clusters/k8s-prod/apps/keycloak-config/resources
```
**PASS** — renders, in order: two `ClusterRoleBinding`s
(`fam-melcher-k8s-admins`/`fam-melcher-k8s-users`), the `HTTPRoute`, and
(further down, not reproduced in full here) the `Keycloak` CR, the
`KeycloakRealmImport` CR, and the CNPG `Cluster` CR.

## Not built locally (no upstream Kustomize fetch attempted for these)

`base/keycloak-operator`'s `Application.spec.source` points ArgoCD at
`github.com/keycloak/keycloak-k8s-resources//kubernetes?ref=26.7.4` — this is
resolved by ArgoCD at sync time, not by a local `kustomize build` of
`base/keycloak-operator` itself (which only contains the `Application`/
`AppProject` objects, same shape as `base/kairos-operator`, which this repo's
own existing convention also does not locally build against the live
upstream path). This matches the precedent already accepted in this repo.

## Open items for whoever applies this

1. Re-run `kustomize build` against the *actual* rendered
   `keycloak-k8s-resources//kubernetes?ref=26.7.4` tree (fetch it, don't
   assume) to confirm `opencode/human/tree/base/keycloak-operator/appproject.yaml`'s
   resource-kind whitelist is complete — one CRD file referenced in
   `opencode/agents/reports/keycloak-01.md` was not individually named.
2. RISKS.md #4 — operator RBAC/webhook audit is still a pre-merge gate, not
   satisfied by `kustomize build` succeeding syntactically.
3. The gateway patch (`opencode/human/patches/clusters-k8s-prod-apps-gateway-resources-gateway.yaml.diff`)
   was applied with `patch -p1` to a scratch copy of the real `clusters/`
   tree and confirmed to apply cleanly (no fuzz, no rejects); rebuilding
   `kustomize build clusters/k8s-prod/apps/gateway/resources` against the
   patched copy succeeds and renders all three listeners (`http`, `https`
   wildcard, `keycloak` exact-hostname) with the two pre-existing wildcard
   listeners unchanged.
4. `opencode/human/patches/clusters-k8s-prod-kustomization.yaml.diff` was
   applied the same way to the same scratch copy and confirmed to apply
   cleanly, adding `apps/keycloak-operator`, `apps/cnpg-operator`,
   `apps/keycloak-config` to the resources list. A full
   `kustomize build clusters/k8s-prod` against the patched+merged tree was
   not run in this round (that requires copying every `tree/` file into the
   scratch copy at its real path first) — the per-app builds documented above
   already confirm each new app renders correctly.
</content>
