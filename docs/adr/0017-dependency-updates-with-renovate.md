# 0017 — Dependency updates with Renovate

- Status: Accepted
- Date: 2026-11-28

## Context

Every app this repo installs is pinned: a `targetRevision` in each cluster's
`clusters/<name>/apps/<app>/version-patch.yaml` (git tags for argocd, metallb,
kairos-operator and keycloak-operator; Helm chart versions for cert-manager and
ceph-csi-rbd; an OCI chart tag for envoy-gateway), a release URL for the CNPG
operator, and SHA-pinned actions plus a PyYAML pin in the workflows. Nothing
watches any of it. Dependabot cannot: it has no ecosystem for ArgoCD
Applications, Helm-chart `targetRevision`s or raw release URLs.

The Kairos OS image (Kairos, Hadron and k3s in one tag) is already covered by
`.github/scripts/kairos_upgrade.py`, because an OS round has rules no generic
tool knows (ADR 0014).

## Decision

Renovate, configured in `.github/renovate.json5`.

- **Custom regex managers, one per app, not the built-in `argocd` manager.**
  The built-in manager needs `repoURL`, `chart` and `targetRevision` in one
  document. Here the version is alone in a strategic-merge patch (ADR 0002)
  and the source is in `base/<app>/application.yaml`, so the config names each
  app's source. The manifests carry no Renovate comments.
- **Only declared managers run** (`custom.regex`, `github-actions`). The
  generic Kubernetes managers would pick up the Kairos image and the NodeOp
  images. `github-actions` also tracks each job's `runs-on` runner image and
  `python-version`; both go into the CI tooling PRs.
- **Excluded:** `clusters/*/upgrades/**` (the OS round, owned by
  `kairos_upgrade.py`) and `clusters/*/node-ops/**` (a changed NodeOp image is
  a new node operation, ADR 0016). The kustomize pin in
  `.github/actions/kustomize` stays manual: its version and its sha256 change
  together, and Renovate cannot compute the checksum.
- **Dev before prod.** One PR per cluster. Dev's opens once a release is 3
  days old, prod's at 10 days; anything outside `clusters/` waits 7 days
  (except images without release dates, see the 2026-12-29 note). The
  stagger is by release age only — Renovate cannot hold prod until the dev PR
  is merged. No cluster runs the k8s-dev overlay at the moment, so until one
  does a dev PR proves only that the manifests render.
- **Patches labelled `patch`; minor and major labelled `manual-review`,**
  assigned to the owner and opened weekly. The Dependency Dashboard issue lists
  everything detected, pending and held back.
- **Patches and digests automerge; nothing else does.** Patch updates and
  the digest pins of the GitHub Actions merge through GitHub's native
  auto-merge once the required checks, `kustomize-build` and `nodeop-guard`,
  pass. Minor and major updates stay manual, as does a major runner image.
  Argo CD (it upgrades itself, ADR 0003/0004), cert-manager, the Keycloak
  operator, the CNPG operator, kairos-operator (it reboots nodes) and
  ceph-csi-rbd (the storage driver) stay manual whatever the update type:
  each ships CRDs, controls the cluster's own reconciliation or carries data. Renovate requests
  no reviews, only assigns the owner, since `main` needs no approvals. There
  is no hourly cap on new PRs, and schedules run in Europe/Berlin time.

  *2026-12-28:* the hand-reviewed list in `.github/renovate.json5` is longer
  than the one above. It also holds Cilium (the network of every pod, ADR 0028),
  the Ceph-CSI Operator and its image (it manages the storage driver, ADR 0020),
  the ARC charts (they ship CRDs; ARC is ADR 0023), Harbor and our Grype adapter
  (Harbor runs database migrations, the adapter is our own build; both ADR
  0024), and the `curl-jq` image of the Harbor config job, which configures
  Harbor through its API. Their PRs are labelled `manual-review` and assigned to
  the owner whatever the update type, so a `patch` label means the PR merges
  once the required checks pass.

## Open

How Renovate runs is not decided: the hosted Mend Renovate GitHub App (free, no
secrets in this repo, signed commits) or a self-hosted scheduled workflow with
its own GitHub App or token. The configuration works with either.

## Consequences

- A new app needs a matching entry in `customManagers`, or Renovate silently
  ignores it.
- kairos-operator's `config/default` at a release tag still names the previous
  release's images, because upstream bumps them after tagging. The overlay pins
  the operator and node-labeler images by tag next to `targetRevision`, and
  Renovate moves all three in one PR (group `kairos-operator`). The
  ceph-csi-operator image is pinned the same way next to its install.yaml URL.
- *2026-12-29:* only Docker Hub gives Renovate release dates. Since Renovate 42
  an update without a date waits for one (`timestamp-required`), so every image
  from Quay, ghcr or GitLab stayed pending for good, and the ceph-csi-operator
  v1.1.2 PR shipped its URL without its image. Docker images now skip the age
  check when there is no date (`timestamp-optional`): an update from Quay,
  ghcr or GitLab opens with no soak, and each of those images is on the
  hand-review list, so the review replaces the wait. Docker Hub images still
  wait. The kairos-operator and ceph-csi-operator image pins take their
  versions from the GitHub tags instead, so they keep the age check and move
  with their URL. The runner image takes its versions from the
  `actions/runner` GitHub releases, so its automerged patches keep the age
  check too. Those pins are tags, not digests, because Renovate can't
  read a Quay digest from GitHub (noted in ADR 0012). A GitHub tag doesn't
  prove the image exists: check the Quay tag before merging one of these PRs.
- An app whose `base/` source moves (another chart repository, another git
  repository) needs its entry changed in the same pull request.
- `busybox:latest` in `clusters/k8s-prod/node-ops/` stays unpinned and
  untracked; pinning it is a separate, reviewed node operation.
