Goal:            Same as implementer-01.md — write the manifests specified in
                 opencode/human/DESIGN.md. This is a revision: implementer-01
                 refused to write ANY file because 4 sub-items needed upstream
                 verification. That was the wrong response. You must write
                 every file the brief asks for, using placeholders with
                 explanatory comments for the specific items that are
                 genuinely unresolved (this repo's actual convention: see
                 clusters/k8s-prod/apps/cert-manager-config's own comments
                 explaining unresolved/deferred details inline). Do not
                 refuse the whole task because of a handful of unresolved
                 values.

Inputs:          opencode/human/DESIGN.md (the full spec — it already states
                 every version, URL, CRD byte size, and field name that
                 required upstream verification; those verifications were
                 already done by other agents in earlier rounds and are
                 recorded as fact in DESIGN.md, keycloak-01.md and
                 architect-01.md/02.md reports — you do NOT need to
                 re-fetch anything from the internet),
                 opencode/agents/reports/keycloak-01.md (has the exact
                 verified CRD field names: spec.ingress.enabled,
                 spec.bootstrapAdmin.user.secret, the exact Keycloak/CNPG
                 pinned URLs, and the exact CRD byte-size measurements
                 already done),
                 base/kairos-operator/** (precedent),
                 base/cert-manager-config/** and
                 clusters/k8s-prod/apps/cert-manager-config/** (precedent),
                 clusters/k8s-prod/apps/gateway/resources/gateway.yaml,
                 clusters/k8s-prod/kustomization.yaml.

For the 4 items that are genuinely unresolved (per OPEN-QUESTIONS.md), do
NOT block on them. Handle each exactly like this:

1. **Keycloak Operator AppProject whitelist** — you cannot fetch the
   rendered v26.7.4 manifest yourself. Do not leave the AppProject unwritten.
   Write it using the SAME resource kinds keycloak-01's report already named
   as present in the install (ServiceAccount, ClusterRole, ClusterRoleBinding,
   RoleBinding, Service, Deployment, plus the three CRDs it named:
   `keycloaks.k8s.keycloak.org`, `keycloakrealmimports.k8s.keycloak.org`, and
   a third CRD file keycloak-01 mentioned existing but did not name — write
   a clearly marked YAML comment `# TODO(verifier): confirm this is the
   complete kind list against the actual rendered v26.7.4 manifest` above the
   whitelist, exactly the way this repo's kairos-operator AppProject cites
   ADR 0013's measurement method in a comment). This is a best-effort
   whitelist with a flagged TODO, not a blocker.
2. **CNPG single-file manifest wrapping** — write
   `base/cnpg-operator/kustomization.yaml` with
   `resources: [https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.0.yaml]`
   (kustomize supports a remote URL directly as a resource entry — this is
   not a fetch, it's a URL string in a YAML file). No ambiguity here; write
   it.
3. **ceph-csi-rbd StorageClass name** — use the literal placeholder
   `<CEPH-CSI-RBD-STORAGECLASS-NAME>` in the CNPG Cluster CR's storage class
   field, exactly as DESIGN.md instructs. This is not a blocker, it is a
   named placeholder — write the file.
4. **Groups-claim string format (bare name vs path)** — use the bare name
   (`cluster-admins`, `cluster-viewers`) in the ClusterRoleBindings, per
   DESIGN.md's explicit shape, with a YAML comment noting
   `# TODO(verifier): confirm this matches the realm's actual group-membership
   mapper output (bare name vs "/cluster-admins" path) — see OPEN-QUESTIONS.md #2`.
   Not a blocker — write the file with this comment.

Produce every file listed in implementer-01.md's numbered items 1-7 (repeated
here for completeness):
1. base/keycloak-operator/{application.yaml,appproject.yaml,kustomization.yaml}
2. clusters/k8s-prod/apps/keycloak-operator/{kustomization.yaml,version-patch.yaml}
3. base/cnpg-operator/{application.yaml,kustomization.yaml}
4. clusters/k8s-prod/apps/cnpg-operator/{kustomization.yaml,version-patch.yaml}
5. base/keycloak-config/{application.yaml,kustomization.yaml} and
   clusters/k8s-prod/apps/keycloak-config/{kustomization.yaml,version-patch.yaml,resources/kustomization.yaml,resources/keycloak.yaml,resources/keycloakrealmimport.yaml,resources/cnpg-cluster.yaml,resources/httproute.yaml,resources/clusterrolebindings.yaml}
6. patches/clusters-k8s-prod-apps-gateway-resources-gateway.yaml.diff (unified
   diff against the CURRENT file content, adding ONLY the third listener pair
   from DESIGN.md §2 — read the current file first with your Read tool, then
   produce a real diff against its actual current content, not a guess)
7. patches/clusters-k8s-prod-kustomization.yaml.diff (unified diff adding the
   three new apps to the existing resources list — read the current file
   first)

All under opencode/human/tree/ (new files, mirroring real repo paths) and
opencode/human/patches/ (diffs) respectively.

Output contract: One line per file written (path + one-sentence description),
a short list of the 4 flagged-not-blocking items above confirming you wrote
placeholders/TODOs rather than blocking, then the status line. Status must be
DONE unless you hit a genuinely NEW ambiguity not covered by the 4 items
above.

Budget:          2500 words.

Out of scope:    No NodeOp manifest. Nothing outside
                 /Users/michael/dev/kairos-gitops, including ~/.claude/. Do not
                 write opencode/human/VERIFY.md.
