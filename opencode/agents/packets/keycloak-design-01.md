# Decided
- Versions: Keycloak Operator `26.7.4` (`github.com/keycloak/keycloak-k8s-resources/kubernetes?ref=26.7.4`); CNPG `1.30.0` (`https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/release-1.30/releases/cnpg-1.30.0.yaml`).
- Apps: `keycloak-operator` (narrow AppProject); `cnpg-operator` (`default` project); `keycloak-config` (`Keycloak`, `KeycloakRealmImport`, CNPG `Cluster`).
- Namespaces: Keycloak Operator ships none (`CreateNamespace=true`); CNPG ships `cnpg-system` (`CreateNamespace=false`).
- Exposure: `Keycloak` CR `spec.ingress.enabled: false`; HTTPRoute on `main` Gateway at `keycloak.k8s-prod.home.fam-melcher.net`.
- Realm/Client: Realm `kairos`; public client `kubectl`, PKCE `S256`, standard flow, `redirectUris: ["http://localhost:8000/callback", "http://localhost:18000/callback"]`.
- RBAC: `kairos-cluster-admins` binds Group `cluster-admins` -> `cluster-admin`; `kairos-cluster-viewers` binds Group `cluster-viewers` -> `view`.
- Apiserver flags: `--oidc-issuer-url=https://keycloak.k8s-prod.home.fam-melcher.net/realms/kairos`, `--oidc-client-id=kubectl`, `--oidc-username-claim=preferred_username`, `--oidc-groups-claim=groups`.
- Trust: No `--oidc-ca-file` needed; kube-apiserver defaults to host CA store; Let's Encrypt chains to public ISRG roots.
- Sync options: `ServerSideApply=true` on both operators; `SkipDryRunOnMissingResource=true` and `retry` on `keycloak-config`; no sync waves.
- Secrets: Hand-applied `spec.bootstrapAdmin.user.secret` (optional `.service.secret`); CNPG credentials if not auto-generated.
- Bootstrap ordering: Async OIDC init in kube-apiserver (10s retry); soft auth failure (`oidc: authenticator not initialized`), no fatal startup gate.
# Numbers
- CRD byte sizes (limit 262,144 B): `keycloaks.k8s.keycloak.org`: 519,514 B; `keycloakrealmimports.k8s.keycloak.org`: ≥426,291 B.
- CNPG CRDs: `clusters.postgresql.cnpg.io`: 463,926 B; `poolers.postgresql.cnpg.io`: 653,469 B.
- Control plane quorum: 3 server nodes; reboot 1 at a time (maintains 2/3 etcd and apiservers).
# Flagged/unverified
- Group claim: Keycloak mapper emits path (`/cluster-admins`) vs bare name by default unless toggled off; must match RBAC subject.
- Host trust: Kairos node image root CA store containing Let's Encrypt ISRG Root X1 inferred, unverified on-node.
- CNPG app shape: ArgoCD delivery of raw single-file manifest (local kustomization wrapper vs `source.directory.recurse` vs Helm).
- StorageClass: Exact ceph-csi-rbd StorageClass name registered in cluster unverified from brief's file list.
- Operator RBAC & webhook: Keycloak Operator ClusterRole verbs not audited; webhook `failurePolicy: Fail` status unverified.
- Redirect URI: Exact 26.7.x matching behavior for localhost port-ranges vs fixed ports under recent CVE fixes.
# Node-change mechanism
- Config delivery: Drop-in `/etc/rancher/k3s/config.yaml.d/90-oidc.yaml` via persistent cloud-config `/oem/90-k3s-oidc.yaml` (`stages.initramfs`).
- ArgoCD/AppProject: Requires new dedicated Application/AppProject (NodeOp excluded from `kairos-upgrade`; cluster-wide disallowed by ADR 0013).
- NodeOp spec: Privileged host mount writes `/host/oem/90-k3s-oidc.yaml`; bounded to 1 hostname via `matchLabels` (3 separate PRs/merges).
- Settings: `concurrency: 1`, `cordon: true`, `drainOptions.enabled: true`, `rebootOnSuccess: true`, `stopOnFailure: true`.
