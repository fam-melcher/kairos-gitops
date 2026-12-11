Goal:            Write the manifests specified in opencode/human/DESIGN.md as
                 real files: new files under opencode/human/tree/ (mirroring
                 real repository paths) and unified diffs under
                 opencode/human/patches/ for the one existing file that
                 changes. Invent nothing beyond what DESIGN.md specifies; if
                 something is ambiguous or requires fetching an upstream
                 artifact you cannot verify, return NEEDS-INPUT naming the
                 exact ambiguity instead of guessing.

Inputs:          opencode/human/DESIGN.md (the full spec),
                 opencode/human/NODE-CHANGES.md (NodeOp/cloud-config content,
                 for reference only -- do NOT write NodeOp manifests, that is
                 explicitly out of scope, see below),
                 base/kairos-operator/** (precedent for a version-only
                 upstream-Kustomize-dir app + its own AppProject),
                 base/cert-manager-config/** and
                 clusters/k8s-prod/apps/cert-manager-config/** (precedent for
                 a content-carrying app pointing back at this repo with
                 source.path repoint, SkipDryRunOnMissingResource+retry),
                 clusters/k8s-prod/apps/gateway/resources/gateway.yaml (the
                 existing file you must patch),
                 clusters/k8s-prod/kustomization.yaml (the root file listing
                 every app -- your new apps must be added here too).

Answer these / produce these files:
1. `opencode/human/tree/base/keycloak-operator/{application.yaml,appproject.yaml,kustomization.yaml}`
   -- version-only app, upstream Kustomize dir
   `github.com/keycloak/keycloak-k8s-resources/kubernetes`, CreateNamespace=true,
   ServerSideApply=true (both required per DESIGN.md §1.1). Narrow AppProject:
   fetch the actual rendered manifest at tag 26.7.4 and measure its resource
   kinds the way ADR 0013 measured kairos-operator's, rather than copying
   kairos-operator's whitelist verbatim. If you cannot fetch upstream to
   measure this, say so explicitly in your report and return NEEDS-INPUT for
   this file specifically -- do not guess the whitelist.
2. `opencode/human/tree/clusters/k8s-prod/apps/keycloak-operator/{kustomization.yaml,version-patch.yaml}`
   -- targetRevision: "26.7.4".
3. `opencode/human/tree/base/cnpg-operator/{application.yaml,kustomization.yaml}`
   -- version-only app wrapping the pinned single-file manifest
   (https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.0.yaml)
   in a minimal local Kustomize base per DESIGN.md §1.2's "open point".
   project: default, CreateNamespace NOT set (manifest ships its own
   Namespace), ServerSideApply=true.
4. `opencode/human/tree/clusters/k8s-prod/apps/cnpg-operator/{kustomization.yaml,version-patch.yaml}`
   -- pins the manifest URL/ref at 1.30.0 (state exactly how your chosen base
   shape parameterizes this per-cluster, since CNPG has only one consumer
   today -- if there is truly nothing to override per-cluster, say so and
   still produce a version-patch.yaml consistent with this repo's every-app-
   has-one convention, or explain why not).
5. `opencode/human/tree/base/keycloak-config/{application.yaml,kustomization.yaml}`
   and `opencode/human/tree/clusters/k8s-prod/apps/keycloak-config/{kustomization.yaml,version-patch.yaml,resources/kustomization.yaml,resources/keycloak.yaml,resources/keycloakrealmimport.yaml,resources/cnpg-cluster.yaml,resources/httproute.yaml,resources/clusterrolebindings.yaml}`
   -- exact content per DESIGN.md §1.3, including the security-fixed
   `KeycloakRealmImport` (registrationAllowed: false, no defaultGroups key,
   groups cluster-admins/cluster-viewers), the Keycloak CR
   (spec.ingress.enabled: false, spec.bootstrapAdmin.user.secret referencing
   a Secret name of your choosing that you state explicitly), the CNPG
   Cluster CR (storageClass: name it as a clearly-marked placeholder
   `<CEPH-CSI-RBD-STORAGECLASS-NAME>` since OPEN-QUESTIONS.md records this as
   unverified -- do not guess a real name), the HTTPRoute (parentRefs: main,
   hostname keycloak.k8s-prod.home.fam-melcher.net), and the two
   ClusterRoleBindings from DESIGN.md §1.3 verbatim.
6. `opencode/human/patches/clusters-k8s-prod-apps-gateway-resources-gateway.yaml.diff`
   -- unified diff (diff -u style) against the CURRENT
   clusters/k8s-prod/apps/gateway/resources/gateway.yaml, adding the third
   listener pair per DESIGN.md §2 (exact hostname
   keycloak.k8s-prod.home.fam-melcher.net, allowedRoutes.namespaces.from:
   Selector matching kubernetes.io/metadata.name: keycloak, a distinct TLS
   Secret name e.g. keycloak-tls). Do NOT touch the existing wildcard
   listeners. This MUST be a diff, never a full rewritten copy of the file
   (G3's rule).
7. `opencode/human/patches/clusters-k8s-prod-kustomization.yaml.diff` -- unified
   diff adding `apps/keycloak-operator`, `apps/cnpg-operator`,
   `apps/keycloak-config` to the existing clusters/k8s-prod/kustomization.yaml
   resources list.

Output contract: One line per file written (path + one-sentence description),
then a short list of anything you treated as NEEDS-INPUT rather than guessed,
then the status line.

Budget:          2500 words (this is a large, multi-file task -- fatter call
                 preferred over splitting it).

Out of scope:    Do not write any NodeOp manifest or its AppProject -- that is
                 explicitly deferred to a human decision per
                 OPEN-QUESTIONS.md item 4; NODE-CHANGES.md's cloud-config
                 content is reference material only, not something you author
                 as a repo file. Do not touch anything outside
                 /Users/michael/dev/kairos-gitops, including ~/.claude/. Do
                 not invent an AppProject resource whitelist you cannot
                 justify by measurement -- return NEEDS-INPUT instead. Do not
                 write opencode/human/VERIFY.md -- that is the verifier's job.
