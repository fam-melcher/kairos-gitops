Goal:            Verify and specify the Keycloak install artifact, realm/OIDC design, and
                 the apiserver-side trust contract, per architect-01's plan.

Inputs:          opencode/agents/reports/architect-01.md (the plan you're building on).
                 Fetch upstream: Keycloak Operator's official installation docs
                 (https://www.keycloak.org/operator/installation) and its GitHub release
                 assets for the version you choose to pin (prefer the latest stable
                 22.x/23.x/24.x-series Operator — pick one, state why); CloudNativePG's
                 official installation docs (https://cloudnative-pg.io/documentation/) and
                 release manifest. Also read locally: base/cert-manager-config/**,
                 base/gateway/**, clusters/k8s-prod/apps/gateway/resources/** (for the
                 existing Gateway/listener shape you must attach an HTTPRoute to) —
                 read only the application.yaml/kustomization.yaml/resources files, not
                 unrelated bases.

Answer these:
1. Exact pinned versions: Keycloak Operator tag/chart version, CloudNativePG tag/chart
   version. State the install path/URL kustomize or ArgoCD would target for each,
   matching this repo's ADR 0004 pattern (an Application pointed at an upstream
   Kustomize dir, or an OCI/Helm chart — whichever the project actually publishes
   as complete).
2. Does the Operator's install manifest ship its own Namespace? Does CNPG's? (Determines
   CreateNamespace=true vs not, per ADR 0004/0010/0012's rule: never let two owners
   claim a Namespace.)
3. Measure or estimate: does any CRD in either artifact's rendered output exceed
   262,144 bytes (the client-side-apply annotation limit, ADR 0003's rule for when
   ServerSideApply=true is required)? If you cannot fetch and build locally, say so
   explicitly and state which CRD is the most likely candidate (typically the largest,
   most-field-rich CRD) for a human/implementer to verify with `kustomize build | ...`
   before this is final.
4. Design the `Keycloak` CR and `KeycloakRealmImport` (or equivalent) for a realm:
   what should the realm be named, what groups should exist for cluster access
   (e.g. `cluster-admins`, `cluster-viewers`), what OIDC client should be registered
   for `kubectl` (public client, PKCE, redirect URIs for a `kubectl oidc-login`-style
   flow — since there is no ingress-based callback receiver, decide whether this
   needs `kubectl-oidc-login`'s localhost callback, and state the client's
   `redirectUris` accordingly). Does the `Keycloak` CR create its own Ingress/Route by
   default, and if so how is it disabled in favor of the repo's own HTTPRoute (ADR 0009)?
5. What must the apiserver be told to trust this Keycloak instance? Specify the exact
   flags (`--oidc-issuer-url`, `--oidc-client-id`, `--oidc-username-claim`,
   `--oidc-groups-claim`, `--oidc-ca-file` if needed) and where the issuer URL points
   (the LAN Gateway hostname `keycloak.k8s-prod.home.fam-melcher.net`, or an
   in-cluster ClusterIP service URL — consider that the apiserver is a static pod on
   each of 3 k3s server nodes and must resolve/reach whichever URL you choose; a LAN
   DNS name resolving via the cluster's own Gateway may create a chicken-and-egg
   dependency at boot. Flag this clearly if you find it — this is exactly the kind
   of question k3s-kairos must independently confirm from the node side).
6. What Kubernetes-side RBAC objects turn a successful OIDC login into permissions —
   ClusterRoleBindings binding Keycloak group names (via the groups claim) to
   built-in ClusterRoles (`cluster-admin`, `view`), not per-user bindings (the goal's
   explicit requirement). Sketch the binding shape (subject: `Group`, name matching
   the groups claim value).
7. List every secret this needs hand-applied (Keycloak admin credentials, DB
   credentials, any client secret for confidential clients) distinct from what
   architect-01 already listed, if any differ.

Output contract: Numbered answers to the 7 questions, each stating your confidence
(verified against fetched upstream docs vs. inferred) explicitly. Flag anywhere you
could not fetch a URL or verify a claim. End with the status line.

Budget:          1800 words.

Out of scope:    Do not decide the CI/AppProject shape (architect already did); do not
                 write files under opencode/human/ yet; do not design NodeOp/node-file
                 delivery mechanics for apiserver flags — that is k3s-kairos's job, running
                 in parallel with you. If your answer to Q5 depends on how apiserver
                 flags are actually delivered to k3s's static pod, state your assumption
                 and flag it as needing k3s-kairos's confirmation rather than guessing.
