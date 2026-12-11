# Implementation plan — workload identity and human SSO on `k8s-prod`

**Repository:** `kairos-gitops` (this one), with a bounded, named change to
`homelab-kairos` (the provisioning repo the README calls `kairos-configs`).
**Input:** `../kanidm-k3s/HANDOVER-PRODUCTION-GITOPS-2026-08-11.md` — treated as evidence
from a throwaway lab, not as a specification.
**Status:** planning. Nothing in this document has been implemented, and no production
cluster was contacted while writing it.

This plan is written to be executed by an implementer who was not part of the design
discussion. Where a decision was reversed during review, the reversal is stated with its
reason, so the reversal is not quietly re-litigated during implementation.

---

## 1. Current state

### 1.1 What this repository is

An ArgoCD app-of-apps repository serving two k3s clusters. `base/<app>/` holds a
deliberately non-deployable `Application` (it omits at least `targetRevision`);
`clusters/<cluster>/apps/<app>/` is a Kustomize overlay supplying what differs per cluster;
`clusters/<cluster>/kustomization.yaml` lists the enabled apps, and its presence is what
makes ArgoCD build that path as a Kustomize tree rather than a plain directory (ADR 0005).

Three app shapes exist today, and every new app must be one of them:

| Shape | Overlay patches | Example |
|---|---|---|
| version-only | `targetRevision` | `argocd`, `metallb` |
| content-carrying | `targetRevision` + `source.path` → the overlay's own `resources/` | `metallb-config`, `gateway`, `cert-manager-config` (ADR 0007) |
| values-carrying | `targetRevision` + `helm.values` | `ceph-csi-rbd` (ADR 0010) |

`kustomize build clusters/k8s-prod` currently renders 8 `Application` objects and nothing
else — the `resources/` trees are reached only through each child Application's
`source.path` and are **not** part of the cluster tree. Any pre-merge check that builds only
the cluster tree therefore validates none of the actual cluster content.

Binding conventions, from the ADRs:

- **Provenance** (ADR 0004, ADR 0010): install what the project itself publishes; do not
  vendor or transcribe upstream manifests.
- **No sync waves** (ADR 0008): `argoproj.io/Application` has no health assessment in stock
  ArgoCD v3.4.5, so waves cannot gate one app on another. Ordering converges by explicit
  `retry` plus `SkipDryRunOnMissingResource`. Auto-sync does not reattempt a sync that
  failed against the same commit SHA.
- **Sync options are present only when something requires them** (ADR 0003): `ServerSideApply`
  is justified by a measured byte count against client-side apply's 262,144-byte limit.
- **Strategic-merge patches**, matched by resource identity, never JSON6902 (ADR 0002).

### 1.2 What production is

Derived entirely from `homelab-kairos`, because **no kubeconfig for `k8s-prod` exists on
this workstation**. Nothing below was read from a running cluster.

- Three Kairos (hadron 4.1.2) nodes, **all k3s servers with embedded etcd** — there is no
  worker node and no taint. k3s `v1.35.5-k3s1`; Traefik and servicelb disabled.
- kube-vip control-plane VIP `192.168.30.2`; MetalLB L2 pool is the single address
  `192.168.30.3`, serving the Envoy Gateway.
- Gateway `main` in `envoy-gateway-system` already terminates TLS on
  `*.k8s-prod.home.fam-melcher.net` with a Let's Encrypt wildcard (DNS-01 via Cloudflare,
  ADR 0011), and both listeners carry `allowedRoutes.namespaces.from: All`.
- Storage: ceph-csi-rbd, default StorageClass `standard-rwo`, pool `k8s-prod-rbd` on
  `mimir` (replicated 3/2). The node plugin runs privileged with `hostPID` on all three
  nodes, in a namespace labelled `pod-security.kubernetes.io/enforce: privileged`.
- Two Secrets are already applied out-of-band, by hand: `ceph-csi-rbd-credentials` and
  `cloudflare-api-token`.
- Node configuration reaches k3s through `/etc/rancher/k3s/config.yaml.d/*.yaml` drop-ins,
  rendered by Kairos cloud-config fragments guarded by one-shot sentinels in `/oem`.
- ArgoCD is bootstrapped once by the genesis node and then self-manages; the root
  Application syncs `clusters/k8s-prod` at `HEAD` with `prune` and `selfHeal`.

Facts about that arrangement that shaped this plan, each established during review:

1. **Fragments never reach an installed node.** `iso/dispatch.sh` fetches them only in the
   live installer, and Kairos merges all `/oem/*.yaml` into one `90_custom.yaml` at install
   (`homelab-kairos` ADR 0016). Git is the *rebuild* path; the running cluster needs a
   runbook. No ISO rebuild is required for a new fragment, though: `CONFIG_BASE_URL` is
   `<repo>/<branch>` (`scripts/build-iso.sh:216`) and fragments are fetched from it at install
   time (`iso/dispatch.sh:203`), so a future install picks up new content from that branch —
   provided each node's `fragments.list` lists the fragment.
2. **k3s has no config reload** — the generated unit has no `ExecReload=`. `KillMode=process`
   means containerd and running pods survive a `systemctl restart k3s`.
3. **k3s drop-in list keys replace by default**; `kube-apiserver-arg+:` appends. Two
   drop-ins already exist, so a second producer of that key is a matter of time.
4. **On Kairos, `/etc` and `/var` are ephemeral overlay.** Only a fixed bind-mount list
   persists: `/etc/rancher/**`, `/var/lib/rancher/**` and `/var/log` do; **`/etc/hosts`
   does not**.
5. **etcd snapshots are defaults only** — every 12h, retention 5, written per node under
   `/var/lib/rancher/k3s/server/db/snapshots`, so every snapshot dies with the node it
   protects. Nothing is configured in `homelab-kairos`.
6. **`kairos-operator` is planned for this repository but not merged.** Four untracked
   drafts sit at the repo root (`kairos-operator-upgrade-plan*.md`); the v2 plan was reviewed
   and returned *approve with changes*, gated on four blocking fixes and a k3s-binary-path
   prerequisite. It matters here because its `NodeOp` CR is exactly the missing delivery
   mechanism: upstream describes it as spawning **privileged Pods on matching nodes with the
   host root filesystem mounted**, for "pushing configuration files to nodes… running custom
   maintenance scripts", with `cordon`, `drainOptions`, `rebootOnSuccess`, `concurrency`,
   `stopOnFailure` and a per-node `preflight`. Its controller creates its child exactly once
   per object name, so each run is a new, immutably-named object — the same
   one-manifest-per-node pattern that plan already chose for `k8s-prod`.
7. **Envoy Gateway defaults to one replica.** The hairpin path from a node's apiserver to
   the MetalLB address is reliable — kube-proxy DNATs host-originated traffic locally — so
   the exposure is endpoint count, not topology: zero ready Envoy pods means all three
   apiservers lose the issuer simultaneously.

### 1.3a Scope

This change takes the lab's validated Keycloak result into production. That is the whole brief,
and the following is what it requires:

Keycloak and its database; the realm as code with the object graph the lab proved; the IdM
hostname, its certificate, its Gateway and route; the apiserver `authentication-config` and
what it trusts; group-bound RBAC with Pod Security on CI target namespaces; the human
kubeconfig and passkey flow; and the per-node runbook that enables the apiserver change.

Six adversarial reviewers produced a great deal of adjacent hardening — NetworkPolicy
baselines, off-box etcd snapshots, off-node audit shipping, `kairos-operator` alignment, CA
hierarchy work, admission policies, and repo hardening beyond what invariant 5 needs. **None of
it is required for Keycloak to work.** It is real and mostly worth doing, and it is collected in
§13 so it can be scheduled on its own merits instead of inflating this change. Where a review
finding *is* required — the JWKS host, mTLS configuration, the `azp` list, the trust-file
delivery — it stays in the body above.

### 1.3 What does not exist yet

No identity provider, no OIDC configuration on the apiserver, no audit policy, no
NetworkPolicy anywhere in the repository, no GitHub Actions runners, no secret-management
tooling, and no backup of anything.

---

## 2. Target architecture

```
GitHub Actions job                        Human at a browser
  │ OIDC assertion, used twice:              │ auth code + PKCE + second factor
  │  client_assertion + grant assertion      ▼
  ▼                                     Keycloak, realm `k8s`
Keycloak, realm `k8s` ─── one issuer ──►  (in k8s-prod, own Gateway, own address)
  │ access token, aud=kubernetes             │ ID token
  ▼                                          ▼
kube-apiserver ×3  ──  --authentication-config, one trusted issuer
  ▼
RBAC, bound to groups only: idp:/k8s/k8s-prod/<scope>/<role>
```

### 2.1 Invariants (these are the design; everything else is implementation)

1. The apiserver trusts exactly one issuer. GitHub is upstream of the IdM, never of the
   cluster — deleting the realm revokes every non-ServiceAccount identity.
2. No long-lived CI credential exists anywhere: the workload client authenticates with the
   job's own GitHub OIDC assertion (`clientAuthenticatorType: federated-jwt`).
3. **A workload client can reach exactly one grant type.** `serviceAccountsEnabled`,
   `standardFlowEnabled`, `implicitFlowEnabled` and `directAccessGrantsEnabled` are all
   false, and no token-exchange permission is granted. Keycloak's claim enforcer runs only
   for the JWT authorization grant and token exchange; every other grant returns a token
   with **no claim policy applied at all**.
4. Audience and replay are enforced server-side; the apiserver additionally pins `azp` to a
   closed, enumerated list of clients.
5. Branch binding is enforced twice, by mechanisms that fail differently: a GitHub
   deployment branch policy (the run does not start) and the Keycloak `ref` claim enforcer
   (the exchange is rejected). It is **not** an approval gate — see §12.
6. Group claims carry full paths, and a CEL rule rejects any token whose groups are not
   absolute, so weakening the mapper becomes a failed login rather than a silent
   authorization change.
7. CI containment is a generated least-privilege Role **and** Pod Security `restricted`.
   `edit` is never used — for CI or for humans.
8. Humans authenticate with a second factor; the break-glass group is empty by default;
   revocation is disable **and** session termination **and** group removal.
9. Every generated Kubernetes object name carries the `idp-` prefix.
10. **`create` on `nodeops` or `nodeopupgrades` is cluster-admin-equivalent.** The operator
    executes them as privileged, host-root containers on selected nodes. That verb must never
    appear in any `idp-`-prefixed Role or ClusterRole, nor in any binding to a human or a CI
    group, and admission restricts creation to ArgoCD's application-controller (row 11a).

### 2.2 The IdM runs inside `k8s-prod`

Chosen over a dedicated VM (which removes the circular dependency but adds an OS lifecycle
managed by neither repository) and over the dev cluster (which is deliberately disposable).
The circular dependency is answered rather than denied:

- Break-glass is node-local and unaffected by any IdM outage: `/etc/rancher/k3s/k3s.yaml`
  over SSH, which is client-certificate authentication.
- A down IdM means new logins fail; it does not mean the cluster fails.
- The apiserver starts even when the issuer is unreachable — verified in source
  (`k8s.io/apiserver/plugin/pkg/authenticator/token/oidc/oidc.go` initialises the
  authenticator asynchronously and polls every 10s). A missing *file*, however, is a hard
  startup failure, so the flag and the file must always ship together.

### 2.3 PKI — two legs that never meet

A single TLS listener presents one chain per SNI. There is no chain that satisfies both a
browser (needs a public root) and an apiserver pinned to a private root, and putting both
roots in `certificateAuthority` re-opens the problem the pin exists to solve. The structured
authentication config separates them: `issuer.discoveryURL` may differ from `issuer.url`, the
`iss` claim is still matched against `url`, and `certificateAuthority` applies to the
connection.

**One earlier draft of this section was wrong, and the correction is load-bearing.** It said
Kubernetes overrides the JWKS host to the discoveryURL host. It does not. `oidc.go` installs a
RoundTripper that rewrites **exactly one** URL — `issuer.URL + /.well-known/openid-configuration`
— and every other request, the JWKS fetch included, passes through unmodified to whatever
`jwks_uri` the discovery document declares, while still being validated against
`certificateAuthority`. So the JWKS host is **Keycloak's** to emit, not Kubernetes' to rewrite,
and getting it wrong fails closed: measured on 26.6.4, a server with `hostname` set to the
public URL emits a public `jwks_uri` no matter which host the request arrived on, so the
apiserver would fetch it from the Let's Encrypt name while pinned to the internal root — TLS
failure, no key set, every token rejected.

Two consequences, both mandatory rather than optional:

- **`spec.hostname.backchannelDynamic: true` is required**, not a fallback. It makes
  `jwks_uri` follow the request host. Measured: `issuer` stays on the public URL in every
  variant, so `iss` matching is unaffected — that half of the design holds.
- **The internal listener must set `X-Forwarded-Host` and `X-Forwarded-Proto: https`** with a
  `RequestHeaderModifier` that uses `set`, not `append`. Without `X-Forwarded-Proto`, the
  emitted `jwks_uri` degrades to `http://` — a silent downgrade to a plaintext JWKS fetch that
  no CA pin can catch, because there is no TLS to validate. `set` also overwrites any
  client-supplied value (§2.3.1).

| Leg | Name | Certificate | Resolved by |
|---|---|---|---|
| Humans | `idm.idp.k8s-prod.home.fam-melcher.net` | Let's Encrypt, existing ClusterIssuer | LAN DNS (explicit A record) |
| Apiserver | `idm-internal.idp.k8s-prod.home.fam-melcher.net` | dedicated in-namespace cert-manager `Issuer` | **only** the node host entries; deliberately absent from LAN DNS |

The IdM name sits **outside** `*.k8s-prod.home.fam-melcher.net` — a DNS wildcard matches
exactly one label — so the main Gateway cannot serve it and its certificate is not valid for
it. This, not an `allowedRoutes` selector, is what closes the hostname-hijack path: CI
namespaces would carry a selector label by design, and Gateway API ranks an exact path match
above a prefix match, so a route in any admitted namespace could otherwise have become the
apiserver's JWKS source under a valid certificate.

**Two** CA private keys are hand-applied — one per Issuer, so no single CA can mint both the
IdM server certificate and the kcc client certificate — rather than generated in-cluster, so
a rebuild does not regenerate a root that the node file pins. Recorded honestly: those keys
are reachable from the cluster they anchor. That is the handover's PoC exception 1 in reduced
form (one exact hostname, not a wildcard), and the alternative is reachable by the same
principal through the Cloudflare token — refusing the internal CA would not shrink the set of
principals who can impersonate the issuer, only downgrade a preventive control to a detective
one. The residual is a *persistence* property, not an escalation one: a stolen key survives
remediation of the cluster-admin path. §11 records the improvement that closes it.

### 2.4 Realm as code, with no Terraform

The realm is a YAML file in this repository, applied by `keycloak-config-cli`. **This was
tested, not assumed**: `adorsys/keycloak-config-cli:6.5.1-26.5.5` drives Keycloak 26.6.4
correctly, and every object in the lab's Terraform graph is expressible — identity-provider
config keys, `federated-jwt` client authentication, the `jwt.credential.*` federated
credential, protocol mappers with full group paths, users with `federatedIdentities`, the
group tree, client policies carrying `jwt-claim-enforcer` and the `client-attributes`
condition, the MFA browser flow and its binding, and realm event configuration.

Three operational corrections came out of that testing and are load-bearing:

- **`import.cache.enabled=false`** on both the Job and the CronJob. On the default, kcc skips
  the whole import when the file is unchanged, so periodic re-assertion corrects nothing —
  demonstrated by hand-editing a redirect URI on the human SSO client and watching it survive.
- **`import.managed.user` does not exist** and is silently ignored. Human accounts and human
  group memberships survive because they are *undeclared*, not because of a purge setting.
  `import.managed.group` stays at its default `full`, because `no-delete` would let a removed
  entitlement group survive with its members still joined while the ClusterRoleBinding still
  names its path.
- **kcc never deletes users** (`Purging users isn't supported in keycloak-config-cli!`). So an
  orphan-user reaper runs before kcc in the same Job: list users carrying the management
  marker, diff against the declared catalogue, delete the difference, log every deletion.
  Without it, offboarding leaves a pre-authorised identity whose federated credential still
  matches a GitHub subject. **"Fail closed" here means: refuse to delete anything when the
  catalogue is absent, unparseable or empty** — not "exit non-zero after deleting". An empty
  mount must not delete every managed identity on a CronJob schedule.

**Terraform is not used.** Investigated and rejected: the Keycloak Operator's
`KeycloakRealmImport` (no purge of clients, groups or policies); Crossplane `provider-keycloak`
(a second control plane for one consumer); Terraform/OpenTofu (state to store, encrypt, back
up and lock, plus an apply runner and its admin credential — no capability gap justifies it).
kcc keeps its state inside Keycloak, so there is no external state at all.

### 2.5 kcc's own credential

x509 client authentication, not a password:

- The management client lives in the **`master` realm**, so no token it issues can carry
  `iss = …/realms/k8s` and it cannot authenticate to the apiserver whatever mapper it later
  acquires. Its service account holds only the `k8s-realm` client roles `manage-clients`,
  `manage-users`, `manage-realm`, `query-groups`, `view-events`.
- mTLS terminates **at the Keycloak pod**, not at Envoy, and kcc reaches the Service
  directly — which also keeps the admin API off the Gateway entirely.
- Four-step bring-up, then the operator's bootstrap admin user **and** its
  `<name>-initial-admin` Secret are both deleted; the operator recreates the account from
  that Secret otherwise. `idp-reconcile` asserts on every run that `master` holds no
  unexpected user.

A ServiceAccount-token variant was investigated and **falsified**: kcc exposes no
client-assertion path, and Keycloak's Kubernetes identity provider authenticates clients
only — the sole route to an admin token would be `client_credentials` on a
`serviceAccountsEnabled` client, which is exactly the bypass invariant 3 forbids.

### 2.6 Kubernetes authorization

- One namespace per CI-deployed workload, `pod-security.kubernetes.io/{enforce,audit,warn}:
  restricted`.
- `Role idp-deploy` per such namespace: core objects, apps, batch, networking and Gateway
  routes. No secrets, no `pods/exec`, no `pods/portforward`, no serviceaccounts, no
  `*/token`, no RBAC objects, no `networkpolicies` (which would let CI undo its own
  default-deny), and — named explicitly rather than merely absent — **no `nodeops` or
  `nodeopupgrades`**, per invariant 10. The same exclusion applies to `idp-operate`.
- Humans get built-in `view` cluster-wide — it excludes Secrets by construction — plus
  `idp-operate` bound per namespace with the same exclusions as `idp-deploy`.
  **`edit` is not bound.** It grants Secret reads in every namespace (including the realm
  admin credential and the Cloudflare token) and `pods/exec` into the privileged
  `csi-rbdplugin` DaemonSet, which is node root on a control-plane node.
- Break-glass: `ClusterRoleBinding idp-cluster-admin` → `cluster-admin`, bound to a group
  that is empty by default, joined by hand and left again.

### 2.7 CI runners

Phase 2, and gated. Every production node is a control-plane node running etcd. The
decisive, citable constraint is narrower than "shared kernel": **NetworkPolicy cannot
restrict a pod's traffic to its own node**, so a runner on a control-plane node can always
reach that node's etcd, kubelet and apiserver ports regardless of policy. (Reach is not
compromise — etcd additionally requires its client certificate.)

Options, in preference order: **B** runners outside the cluster (end state); **A′** runners
pinned by `nodeSelector` to one named control-plane node, not tainted (tainting would evict
the ceph and kube-vip DaemonSets), with the full control set below; **A** a dedicated Kairos
agent node — re-costed, because it contradicts `homelab-kairos` ADR 0006 ("control plane
nodes only") and the role is chosen by a TLS probe in `dispatch.sh`, not by `fragments.list`.
Running on control-plane nodes without controls is rejected; GitHub-hosted runners are
impossible (the apiserver and IdM are LAN-only).

Control set: **org-scoped** `githubConfigUrl` with a GitHub runner-group allow-list — repo
scope would require the App to hold `Administration: read/write`, which can remove the branch
protection this design's branch binding depends on; `containerMode` absent (the `kubernetes`
modes grant the runner's own ServiceAccount `pods/exec` and `secrets`); runner image pinned
by digest; `automountServiceAccountToken: false`; no host mounts, no runtime socket; PSA
`restricted`; the ARC controller in a different namespace from the runners, so its GitHub App
private key is not co-located with workflow code.

### 2.7.1 Repo-side hardening — the chosen compensating control

Placement is decided (§12 decision 3): runners pin to one named control-plane node. The defence
therefore concentrates on keeping hostile code off that machine in the first place. Ordered by
how much each actually buys:

1. **Nothing that installs dependencies runs on the self-hosted runner.** One exception has
   to be resolved rather than discovered: the lab's login action installs `kubectl` from
   `dl.k8s.io` at runtime (`action.yml:166-179`), which is exactly what this rule forbids.
   Bake `kubectl` into the digest-pinned runner image and call the action with
   `kubectl-version: ""` so the install step is skipped. Do not weaken the rule to fit it. Build and test on
   GitHub-hosted runners; the self-hosted job is checkout, Keycloak login, `kubectl apply`,
   consuming an image **by digest** built elsewhere. This removes the one trigger class repo
   hardening cannot otherwise touch — a compromised transitive dependency executing
   `postinstall` on the node next to etcd — because that is code the workflow deliberately
   invited. Everything below is secondary to this.
2. **The check that enforces rule 1 — equal in rank to it, not secondary.** Rule 1 is a
   policy; this is the only thing that makes it true, and with decision 9 in force it is the
   only automated gate between a commit and host-root-adjacent execution. Specified as an
   **allow-list over resolved jobs**, because the obvious deny-list formulation is undecidable:
   `runs-on: ${{ vars.RUNNER }}` evades a label scan, "contains a build step" is arbitrary
   shell (`make`, `curl | sh`, a remote kustomize base), and installing steps are often `uses:`
   (`actions/setup-*`) rather than `run:`. So:
   - fail any job whose `runs-on` is not a known GitHub-hosted label unless its
     `(repository, workflow, job id)` triple is in one committed allow-list; any `runs-on`
     containing `${{ }}` fails automatically — decidable, where "does this build" is not;
   - for allow-listed jobs, allow-list the steps: every `uses:` from a pinned-SHA list
     (checkout, the internal login action, nothing else), every `run:` an exact committed
     string, no `${{ }}` interpolation inside `run:`, no `container:`/`services:`;
   - resolve reusable workflows and local composite actions and apply the same list to
     everything reachable.

   It must also live **outside the repositories it guards** — a check in the guarded repo's own
   `.github/workflows/` is editable by the very pull request that adds the forbidden step, and
   with no reviewer one commit can weaken the check and use the weakness. Implement it as a
   reusable workflow in an internal actions repository the workload repos cannot write to,
   referenced by SHA, and register it as a **required status check in the org ruleset**, so
   weakening it is a ruleset change rather than a file edit in the PR under test. This is the
   same reasoning §2.7.1 already applies when excluding `kairos-gitops` from the runner group.
3. Runner-group allow-list names explicit repositories, never "all"; `kairos-gitops` and
   `homelab-kairos` are excluded (their CI needs no LAN access).
4. No `pull_request_target` and no `workflow_run` in any repository with runner access; fork
   pull requests cannot execute on self-hosted runners.
5. Actions policy restricted to `actions/*` plus one internal actions repository; every action
   SHA-pinned, with CI asserting each pin resolves to the tag its comment claims — the lab's
   own `# v6.0.0` comment pointed at the v6.1.0 commit.
6. Org default `GITHUB_TOKEN` read-only (N22); a ruleset on `main` — no force push, no deletion, no bypass,
   required status checks, linear history, and explicitly **not** required review, which
   decision 9 abolished; the environment's deployment branch policy pinned to `main`.

**What this does not cover**, recorded so it is not mistaken for coverage: a compromised
maintainer account, or **any** malicious change the sole maintainer merges. With decision 9 in
force there is no review step, so this is not a subset of changes — it is every change,
including one introduced by a compromised action nobody read. Both reach the runner, and node
root there is cluster-admin. That is the accepted cost of choosing probability reduction over
blast-radius reduction.

Two additions the control set was missing:

- **A NetworkPolicy, without which N10b cannot pass.** Default-deny ingress and egress in the
  runner namespace; allow DNS, TCP/443 to GitHub, `192.168.30.3:443` (the IdM) and
  `192.168.30.2:6443` (the apiserver VIP); `ipBlock` `except` entries for all three node IPs
  on 2379/2380/10250, the Ceph mons on 6789/3300, and the ArgoCD server and repo-server
  Services. Carry a comment that own-node traffic is exempt regardless — otherwise a reader
  believes this protects the node the pod runs on.
- **`kairos-gitops` and `homelab-kairos` are excluded from the runner group.** Their own
  workflows run on GitHub-hosted runners: T0.1–T0.5 and the one-`NodeOp`-per-PR check need no
  LAN access, and running them in-cluster would put the check that gates host-root delivery on
  a node inside the cluster it delivers to, next to a workflow file the same PR can edit. The
  self-hosted scale set exists solely for workload repositories deploying into `apps`; the
  allow-list is named in `docs/identity.md` so N12 has something to test against. The org
  default `GITHUB_TOKEN` permission is read-only (N22).

---

### 2.8 How the apiserver change reaches the nodes

Two delivery paths exist, and they answer different questions. Neither replaces the other.

| Path | Reaches | Mechanism |
|---|---|---|
| **Rebuild** | a node being installed | `kairos-configs` fragment, fetched by `dispatch.sh` at install time |
| **Running cluster** | the three nodes as they are now | a per-node `NodeOp` from this repository — writes the files under the mounted host root and restarts k3s |

The `NodeOp` path is the primary one for day 2 and for every later change to the trusted
issuer or the `azp` list. What it gives that a hand-run SSH loop cannot: the change is a
reviewed commit and it is applied identically on each node.

**What it does not give, stated precisely, because the obvious wording is wrong.**
`concurrency` and `stopOnFailure` are **per-object** fields — two `NodeOp` objects reconcile
independently, each reading only its own spec and its own node statuses. A single PR adding
three manifests therefore acts on all three nodes at once. Given that a malformed
authentication config is a hard apiserver startup failure (§1.2 fact 1), that is three dead
apiservers, no API, no ArgoCD, no controller left to abort with — and recovery is SSH to each
node, which is the path this mechanism exists to replace. Nothing reboots, so Kairos's
A/B/recovery boot order does not help either.

So the ordering guarantee is **not** a property of the operator. It comes from exactly two
things, and both must exist before row 31 are authored:

1. **CI enforcing one new `NodeOp` manifest per pull request**, over every path that can
   produce a `NodeOp` or `NodeOpUpgrade`. The `kairos-operator` plan already requires such a
   check but scopes its glob to `clusters/*/upgrades/active/`; row 31 live elsewhere and
   would not be covered.
2. **A human `/readyz?verbose` gate between nodes.** This cannot be the container's command:
   the Pod runs on the node whose apiserver it just restarted and cannot gate on the other
   two. The gate in §8.1 stays a human step in both delivery modes.

The SSH runbook in §8.1 remains today's path — the operator is not installed — and the
break-glass path whenever the cluster cannot schedule.

**This corrects a rationale stated earlier in the design, and the correction is narrower than
it first looked.** Round 1 justified keeping the trust file out of this repository on the
grounds that anything able to rewrite what the apiserver trusts must not be reachable from the
plane it authenticates. Two different principals were folded into that sentence, and they must
be separated:

- **Merge access to this repository.** The boundary was already gone, and `kairos-operator`
  did not remove it: the root Application syncs `HEAD` with `prune` and `selfHeal`, ArgoCD's
  application-controller holds `*` on `*`, and `ceph-csi-rbd` already runs a privileged
  `hostPID` DaemonSet in a `privileged`-labelled namespace — a merge could schedule a
  privileged hostPath pod today. What the operator changes is that this path becomes
  *routine, legible and expected*: a `NodeOp` writing to host root is the design working as
  intended, and produces no anomaly signal to distinguish it from the sanctioned change. That
  is a different and worse property than a new privileged DaemonSet appearing in ArgoCD's
  resource tree. The file therefore stays in `kairos-configs` for **rebuild correctness**, not
  as a security boundary. Branch protection plus `CODEOWNERS` governs git — but **that control
  is not established, it is aspirational, and as drafted it cannot fire**: the `kairos-operator`
  plan's `CODEOWNERS` is `* @fam-melcher`, and `fam-melcher` is an **Organization** account.
  GitHub requires code owners to be individual users or teams, and silently assigns no owner
  when the entry is invalid — so "require review from code owners" would match nothing. With a
  single maintainer, "require one approving review" is equally non-operational, because nobody
  can approve their own pull request; the realistic steady state is that the bypass setting
  gets turned off. Before this is cited as a control it must be: a team or user handle with
  write access, a Tier 0 check that `GET /repos/…/codeowners/errors` is empty, and a named
  second reviewer (§12 decision 10). If there is no second reviewer, say so here and drop
  required review from the control set — the honest remainder is row 11a's admission policy and
  the human `/readyz` gate, both of which are real. Note also that the operator's own
  `AppProject` explicitly disclaims constraining what the operator does at runtime.
- **A principal below cluster-admin** — a compromised container, or the CI identity. That half
  of the original rationale is still real and still worth protecting. `NodeOp` is a namespaced
  custom resource watched cluster-wide, so anyone holding `create nodeops` obtains privileged
  host-root execution on selected nodes with no merge, no review and no `CODEOWNERS` involved.
  Nothing grants that verb today, but by accident rather than by design. Invariant 10 and the
  admission policy in row 11a turn the accident into a decision.

Consequences to carry into implementation:

- `NodeOp` is not reconciled like a Deployment. Editing `spec` in place is a no-op, so each
  application is a new object (dated name, or `generateName` with `kubectl create`).
- The kcc realm Job and a `NodeOp` are both once-only objects for the same reason; the
  content-hash naming in §5.1 row 14 and the dated naming here are the same pattern.
- `drainOptions` on this operator is a hand-rolled delete loop that ignores
  PodDisruptionBudgets and does not wait for termination, and it cannot drain a k3s control
  plane at all (it is a host process, not Pods). For this change, **do not** cordon or drain:
  the apiserver restart is `KillMode=process`, so workloads are untouched. Set
  `rebootOnSuccess: false` — a restart is required, a reboot is not.

## 3. Selected specialists, and why

The loop was: propose, review independently, revise, repeat. Six specialists were selected;
two were mandatory.

| Specialist | Mandatory | Why this change needs them |
|---|---|---|
| **Principal Platform Architect** | yes | Owns fit with the repository's ADRs, component count, bootstrap on a fresh provision, day-2 and recovery. |
| **Principal Security Architect** | yes | Owns trust boundaries. The change makes an in-cluster workload the authority for every human and machine identity in the cluster. |
| Keycloak / IAM engineer | no | The realm-as-code decision rests on whether one tool can express a specific object graph against a specific Keycloak version. That is answerable only by someone who will read the source and run it. |
| GitOps / ArgoCD engineer | no | Five new Applications land in a repository with hard conventions and a documented history of sync mechanisms failing in non-obvious ways (ADR 0003, ADR 0008). |
| k3s / Kairos engineer | no | The apiserver change is delivered by an immutable-OS provisioning repo whose fragment lifecycle is the single least intuitive thing in the environment. |
| CI/CD + GitHub Actions/ARC engineer | no | Workload identity is half GitHub-side, and the runner is where arbitrary third-party code executes. |

Considered and **not** selected: a Ceph/storage engineer (the storage decision is one PVC on
an existing StorageClass), a dedicated Postgres/DR engineer (folded into the Platform
Architect's remit), and a network engineer (split-horizon DNS and hairpin behaviour were
assigned to the k3s/Kairos reviewer, where they are inseparable from node configuration).

Every reviewer was given the same instruction: reject only with concrete evidence — a
repository `file:line`, an upstream document actually fetched, or an experiment actually run
— and every blocking finding must carry an implementable required change.

---

## 4. Review rounds and decisions

Three rounds, the maximum allowed. Verdicts:

| Round | Platform | Security | Keycloak | GitOps | k3s/Kairos | CI/ARC |
|---|---|---|---|---|---|---|
| 1 | REJECT | REJECT | — | REJECT | REJECT | REJECT |
| 2 | REJECT | REJECT | REJECT | — | — | — |
| 3 | REJECT | **ACCEPT** | — | — | — | — |
| 4 | REJECT | REJECT | REJECT | REJECT | REJECT | REJECT |
| 5 | REJECT | **ACCEPT** | *(session limit)* | REJECT | REJECT | REJECT |

Round 5 followed the rescoping (§1.3a) and the closing of all nine decisions. Platform stated
its rejection was "nothing architectural… all closable without another specialist"; k3s/Kairos
explicitly endorsed the §13 scope call. The one architectural finding was GitOps': the second
MetalLB address had no deterministic assignment, which ADR 0006 predicted in advance and which
would fail every login closed after a rebuild. All round-5 findings are applied; none has been
re-reviewed, and the Keycloak specialist's round-5 pass did not complete.

Rounds 1–3 were the planned budget. Round 4 was run at the user's explicit request after the
`kairos-operator` discovery (§4.5) changed a delivery mechanism and retracted a rationale.

### 4.1 Round 1 — the proposal was wrong in five independent ways

Seventeen blocking findings. The ones that changed the architecture rather than its detail:

- **The IdM would have been hijackable from any namespace.** The main Gateway serves a
  wildcard with `allowedRoutes.from: All`, and Gateway API ranks an exact path match above a
  prefix match — so any namespace could publish `idm.…/realms/…/certs` under the real
  wildcard certificate and become the apiserver's JWKS source. Forged cluster-admin tokens,
  from a Role granting no secrets and no exec.
- **Cluster-wide `edit` for humans was transitively cluster-admin.** The design applied that
  exact finding to CI and then discarded it for humans, at cluster scope.
- **CloudNativePG was justified by a capability it cannot deliver here.** Every CNPG backup
  method needs an object store or a CSI snapshot controller; this environment has neither
  (k3s ships no snapshot controller — `k3s-io/k3s#2865`). What remained was ~10 CRDs and 9
  `failurePolicy: Fail` webhooks for credential generation. **Dropped.**
- **keycloak-config-cli as an ArgoCD sync hook cannot work.** ArgoCD v3.4.5 excludes hooks
  from health *and* sync status, so a failed realm import reports Synced/Healthy and
  auto-sync never retries — and this repository has already been burned by a hook that
  blocked syncs indefinitely (ADR 0003).
- **Node fragments never reach a running node**, so "add a fragment" would have applied to
  nothing until a full three-node reinstall.
- **"Repo-scoped runner scale set" was inverted**: repo scope requires a strictly more
  powerful GitHub App permission (`Administration: read/write`) than org scope.
- **The immutable-subject claim was backwards for this org.** `kairos-gitops` predates the
  2026-07-15 cutover, so a rename *flips* the subject format and breaks authentication —
  the opposite of what the handover states.

### 4.2 Round 2 — the fixes had their own faults

- Both mandatory gates independently rejected the PKI fix and independently proposed the same
  resolution: `issuer.discoveryURL`. The v2 wording ("a chain containing both") is
  impossible, and its stated fallback would have restored the original finding intact.
- The security gate found the wildcard still covered the IdM name even with a selector,
  because CI namespaces carry the selector label by design. Fixed by moving the name out of
  the wildcard's scope.
- The platform gate found the Postgres password Job was not a converging GitOps object: a
  static Job's pod template is immutable, `pg_dump` carries no role passwords, and
  Secret-versus-database drift had no reconciliation path.
- The Keycloak specialist ran the tool against a real Keycloak 26.6.4 and produced the three
  corrections in §2.4 — including that the CronJob, as designed, would have been a no-op.
- The security gate established that the database dump is credential material (Keycloak
  stores TOTP secrets as plaintext JSON), and that a restore silently re-enables revoked
  humans.

### 4.3 Round 3 — final gate, and where it landed

Round 3 asked both mandatory gates a closed question: are your blocking findings resolved,
yes or no.

**Security: ACCEPT.** Both of its blocking findings are closed by mechanism rather than by
policy — the apiserver never traverses the public web PKI, and the IdM name sits outside the
wildcard, so the `allowedRoutes` Selector and the admission policy are redundancy rather than
the control. It explicitly confirmed the in-cluster CA key does not block, on the reasoning in
§2.3, and raised four items below blocking, all folded in (§2.3, §5.1 rows 8 and 10, §11).

**Platform: REJECT**, on exactly one blocking finding, with a specific required change: §5's
reversal to an enumerated `azp` list created a catalogue seam across the two repositories with
no stated mechanism. It confirmed every other round-2 finding closed, and explicitly confirmed
the hand-applied CA key as correctly disposed.

**The three-round budget was spent at that point.** The required change is written up as
§5.3 and is, in this author's judgement, exactly what was asked for — but it has not been
reviewed by the gate that demanded it, so the architecture is recorded as **blocked**, not
accepted. This is a review-budget outcome, not a disagreement: no reviewer contests any
decision in this plan. Closing it needs one short review pass over §5.3 alone.

### 4.5 Round 4 — the `kairos-operator` discovery, and six rejections

The user pointed out that the plan had ignored four untracked drafts in this repository for
adopting `kairos-operator`. That was a real omission: its `NodeOp` CR is the node-delivery
mechanism §2.8 needed, and its existence retracts a security rationale rounds 1–3 had relied
on. The delta went back to all six specialists. All six rejected it, and the findings were
worth the round:

- **Kubernetes does not override the JWKS host to the discoveryURL host.** The claim in §2.3
  was false, and had been carried since round 2 as if verified. `oidc.go` rewrites exactly one
  URL — the well-known endpoint — and the JWKS fetch passes through to whatever the document
  declares, validated against the pinned CA. Measured on Keycloak 26.6.4: the design as
  written fetched JWKS from the public Let's Encrypt name while pinned to the internal root.
  Every login would have failed closed. `backchannelDynamic` moves from fallback to required,
  and the internal listener must set `X-Forwarded-Proto`, or `jwks_uri` silently degrades to
  `http://`.
- **`NodeOpSpec` has no `volumes`, `volumeMounts`, `env` or `serviceAccountName`.** The Job is
  one container with hostPath `/` and a command. The ConfigMap the plan intended to mount was
  unconsumable — it would have been a third committed copy of the bytes that nothing reads.
- **`spec.truststores` is not mTLS.** It supplies trust material; `https-client-auth` defaults
  to `none`. Turning it on makes the management port inherit it, and the operator's plain
  `HTTPGet` probe can never present a certificate, so the pod never goes Ready.
- **`concurrency` and `stopOnFailure` are per-object**, so three manifests in one PR act on
  three nodes at once — and node status lives *inside* the `NodeOp`, so delete-and-recreate
  re-runs it, meaning `selfHeal: true` reverts an abort and restarts the apiserver again.
- **`fam-melcher` is an Organization account**, and GitHub silently assigns no owner for an
  organization in `CODEOWNERS`. The git-side control §2.8 substituted for the retracted
  boundary could not fire.
- **The internal issuer name was unresolvable on running nodes** — §8.1 never wrote
  `/etc/hosts`, and the boot fragment never reaches an installed node. The apiserver would
  have come up clean, `/readyz` green, and every OIDC login failing.

All are fixed in the text above. None of the fixes has been reviewed.

### 4.4 Decisions that were reversed during review

Reversals are listed explicitly so they are not silently undone during implementation.

| Decision | v1 | Final | Why |
|---|---|---|---|
| Postgres | CloudNativePG | plain StatefulSet + reconciler Job | CNPG's differentiators are unusable without an object store or snapshot controller |
| Realm apply | ArgoCD sync hook | content-hashed tracked Job + CronJob, cache disabled | hooks are invisible to health and sync status; the CronJob is a no-op on default caching |
| IdM certificate | public chain, system trust store | public for browsers, internal CA pinned via `discoveryURL` for the apiserver | anyone holding the Cloudflare token can obtain a valid public certificate for the IdM name |
| IdM hostname | inside the existing wildcard | outside it, own Gateway and address | a wildcard listener that admits CI namespaces can serve the IdM name |
| Human role | `edit` cluster-wide | `view` cluster-wide + `idp-operate` per namespace | `edit` reads every Secret and can `exec` into a privileged DaemonSet |
| `azp` rule | enumerated list → prefix predicate (v2) → **enumerated list, generated** | generated from the catalogue by one script | a prefix is a naming convention, not a closed set; hot reload makes regeneration cheap |
| kcc credential | operator bootstrap admin | master-realm x509 client | the bootstrap admin is permanent, MFA-less and master-realm |
| Runner scope | repo-scoped | org-scoped + runner group | repo scope needs a more powerful GitHub App permission |
| No `EnvoyProxy` CR (ADR 0009) | none in the repo | one per Gateway | replica count, and deterministic address assignment for two Gateways; the alpha `gateway.envoyproxy.io/v1alpha1` API now enters the repo. ADR 0009's acceptance of the experimental Gateway API channel is unchanged |
| Runner placement rationale | "must not share a kernel with etcd" | "NetworkPolicy cannot restrict own-node traffic" | the original premise is already violated by this cluster |

---

## 5. Exact repository changes

Paths are absolute within each repository. Every new `base/<app>/kustomization.yaml` is the
standard two-line file listing `application.yaml`; every new
`clusters/k8s-prod/apps/<app>/kustomization.yaml` references `../../../../base/<app>` and its
patch, matching the existing overlays exactly.

### 5.1 `kairos-gitops` — new Applications

| # | File | What | Why | Depends on | Validation | Rollback |
|---|---|---|---|---|---|---|
| 1 | `base/keycloak-operator/application.yaml` | `repoURL: https://github.com/keycloak/keycloak-k8s-resources`, `path: kubernetes`, `destination.namespace: keycloak`, `CreateNamespace=true`, `managedNamespaceMetadata` for PSA labels, `ServerSideApply=true` | Official operator, no OLM. SSA is required by measurement: `keycloaks…` 519,514 B and `keycloakrealmimports…` 413,473 B, both over the 262,144-byte limit. This app owns the namespace because the manifest hardcodes `namespace: keycloak` in a ClusterRoleBinding subject and the operator watches only its own namespace | — | T0.1; app Synced/Healthy; CRDs registered | remove from `clusters/k8s-prod/kustomization.yaml`; ArgoCD prunes |
| 2 | `clusters/k8s-prod/apps/keycloak-operator/version-patch.yaml` | `targetRevision: "26.6.4"` — **bare tag, no `v`** | 26.6.0 is the first release where federated client authentication and the RFC 7523 grant are *supported* rather than preview | 1 | tag resolves | revert one line |
| 3 | `base/keycloak/application.yaml` | content-carrying; `destination.namespace: keycloak`; **no** `CreateNamespace`; `SkipDryRunOnMissingResource=true`; `retry` `limit 10`, `10s`, factor 2, cap `3m` | Widest inbound edge set in the repo: Keycloak CRDs, Gateway API CRDs and the envoy-gateway webhook | 1 | T0.1, T0.2 | prune |
| 4 | `clusters/k8s-prod/apps/keycloak/resources/postgres.yaml` | single-instance StatefulSet, `standard-rwo`, Service | Realm config is re-importable from git; only human credentials and events are unique to the DB | ceph-csi-rbd | PVC Bound; `pg_isready` | delete StatefulSet, keep PVC |
| 5 | `…/resources/db-credential-job.yaml` | **reconciler** Job, content-hash name: read-or-create the Secret, then unconditionally `ALTER ROLE`. No `ownerReference` on the Secret, no `ttlSecondsAfterFinished`. ServiceAccount: `create` on secrets, `get`/`update` restricted by `resourceNames: [idp-keycloak-db]`, **no `list`** | The Secret is the single source of truth and the two stores converge from either direction. `resourceNames` does not apply to `create`, so without the restriction this ServiceAccount could read `<kc>-initial-admin` | 4 | A5 (run twice, Secret byte-identical) | delete Job; Secret persists |
| 6 | `…/resources/keycloak.yaml` | `Keycloak` CR: `instances: 2`; `hostname.hostname` = the public IdM URL; **`hostname.backchannelDynamic: true`** (§2.3 — the design does not function without it); `db` → the Secret; `http.tlsSecret` + explicit `http.httpEnabled` so the Envoy-to-pod scheme is defined; `truststores` (kcc client CA); `admin.tlsSecret`; and `additionalOptions: [{https-client-auth: required}, {https-management-client-auth: none}, {proxy-trusted-addresses: …}]` — **and state how that list stays correct across Envoy pod reschedules**, since pod IPs change and the maintainable-looking answer (widen it to the pod CIDR) makes every pod a trusted proxy, at which point row 10's NetworkPolicy is the sole remaining control | **`truststores` alone is not mTLS** — it supplies trust material while `https-client-auth` defaults to `none`, so the pod would accept connections presenting no client certificate and a `client-x509` client would have nothing to match. Measured on 26.6.4: with `required` the management port inherits it and the operator's plain `HTTPGet` readiness probe can never present a certificate, so the pod never goes Ready — hence `https-management-client-auth: none`. `admin.tlsSecret` is needed or the operator's own admin connection fails the same way. If `httpEnabled` is false the Service exposes only 8443 and rows 7–8 need a `BackendTLSPolicy` carrying the internal CA | 4, 5, 9 | pods Ready; `/health/ready`; V3′ | scale to 0 |
| 7 | `…/resources/gateway-idm.yaml` | `Gateway idm` in `keycloak`: HTTPS listener on the public name (LE certificate) and a second on the internal name (internal Issuer), `allowedRoutes` selector on `kubernetes.io/metadata.name: keycloak`, `EnvoyProxy` with `replicas: 2`. The internal route carries a `RequestHeaderModifier` that **sets** `X-Forwarded-Host` to the internal name and `X-Forwarded-Proto: https` | Only path to human login and JWKS refresh; chart default is 1 replica. The header modifier is what makes Keycloak emit an `https://` internal `jwks_uri`; `set` rather than `append` also overwrites a client-supplied value | MetalLB address | Gateway Programmed; V4′ | delete; nothing else references it |
| 8 | `…/resources/httproute-idm.yaml` | Path **allow-list**: `/realms/k8s/.well-known/`, `/realms/k8s/protocol/openid-connect/`, `/realms/k8s/login-actions/`, `/resources/`, `/robots.txt`; everything else 404 via `HTTPRouteFilter` | Naming only `/admin` and `/realms/master` as exclusions leaves dynamic client registration published to the LAN. `.well-known/` is required and easy to miss: `kubectl oidc-login` performs OIDC discovery against `issuer.url` — the **public** name — so omitting it fails human login closed at the first step | 7 | N17, plus a positive human-login test | delete |
| 9 | `…/resources/pki.yaml` | Two cert-manager `Issuer`s (server, kcc client) referencing hand-applied CA Secrets; `Certificate` for each leg; kcc client `Certificate` with `keystores.pkcs12` | Rebuild-stable roots; no single CA mints both legs | hand-applied Secrets | certificates Ready | delete; re-issue |
| 12 | `base/keycloak-realm/application.yaml` + overlay | content-carrying; `retry` `limit 15`, `30s`, factor 2, cap `5m` | Readiness edge, not a registration edge — a class ADR 0008 does not cover | 3 | T0.1 | prune |
| 13 | `…/apps/keycloak-realm/resources/realm.yaml` | The realm: IdP `github-actions` with the four validated config keys, group tree, `kubelogin` public client with PKCE, per-workload clients, users with `federatedIdentities`, client policies, MFA browser flow, event configuration | The whole identity model, as one reviewable file | — | A1–A4 | revert commit; CronJob re-asserts |
| 14 | `…/resources/kcc-job.yaml` | Job, **content-hash name**; initContainer = orphan-user reaper; kcc image pinned as `6.5.1-26.5.5@sha256:…` — the **digest**, not the tag alone, or the pin floats; `KEYCLOAK_AVAILABILITYCHECK_ENABLED=true`, `_TIMEOUT=600s`; `IMPORT_CACHE_ENABLED=false`; keystore mounted | Hooks are invisible to ArgoCD health; kcc never deletes users; cache-on makes re-runs no-ops | 6, 9, 13 | A1, A3 | previous commit's Job re-runs |
| 15 | `…/resources/kcc-cronjob.yaml` | Same image and settings, on a schedule | Console drift produces no Kubernetes diff, so the Job alone never corrects it | 14 | A6 | suspend |
| 16 | `…/resources/reconcile-cronjob.yaml` | Reports, never mutates: orphan clients, duplicate `(iss,sub)`, one-grant-type check, human membership vs intent, no unexpected `master` user, `clientPolicies` present, **and the set of cluster-scoped `ClusterRole`/`ClusterRoleBinding` objects matches a committed expected list**. Exits non-zero when a human is needed | Human membership is deliberately not enforced, so it must be observed. The RBAC assertion gives invariant 9 an observer: the operator creates `ClusterRole/nodeop-reboot` at runtime, unprefixed and untracked, which ArgoCD never sees and `prune` never removes — the same shape as the bootstrap-RBAC collision that motivates the `idp-` rule | 14 | A7 | suspend |
| 17 | `base/idp-rbac/application.yaml` + overlay + `resources/` | Namespaces with PSA `restricted`; `idp-deploy` Role per namespace; `idp-operate`; `view` cluster-wide; `idp-cluster-admin` break-glass; `idp-namespace-lister`. No `retry`, no `SkipDryRunOnMissingResource` — only built-in kinds | ADR 0003: a sync option is present only when something requires it | — | N6 (CI **and** human) | prune |
| 18 | `clusters/k8s-prod/apps/metallb-config/resources/ipaddresspool.yaml` | second address for the IdM Gateway, **with deterministic assignment** — either two `IPAddressPool`s with `spec.serviceAllocation` selecting each Gateway's Service, or an explicit address per Service via the `EnvoyProxy`'s `provider.kubernetes.envoyService`. ADR 0006 predicted this exact hazard: with `autoAssign` the allocation order between two Services is not guaranteed, and the IdM address is pinned in three places a swap does not update — the LAN A record, the node host entries (row 24) and `idm-address` in `11-cluster.yaml` (row 25). A swap on rebuild points all three apiservers' JWKS fetch at the main Gateway, which by design cannot serve the IdM name: every login fails closed | Human decision §12 | — | address assigned | revert |
| 19 | `clusters/k8s-prod/apps/gateway/resources/gateway.yaml` | `from: All` → `Selector` on `kubernetes.io/metadata.name` | No namespace needs labelling — the apiserver applies that label itself, so the existing catch-all route is not detached | — | T0.4 | revert |
| 20 | `clusters/k8s-prod/apps/gateway/resources/envoyproxy-main.yaml` + `parametersRef` on `gatewayclass.yaml` | `EnvoyProxy` replicas ≥ 2 for the main Gateway. **Not** in `apps/envoy-gateway/` — that is a Helm-source app and none of the three shapes admits a raw manifest in its overlay; the CR attaches through `GatewayClass.spec.parametersRef`, in the content-carrying app row 19 already edits | One replica makes a single pod a cluster-wide authentication dependency | — | rollout | revert |
| 21 | `clusters/k8s-prod/kustomization.yaml` | one new `resources:` line per new app, each added **in the PR that adds that app**, not as one batch | Enablement is file presence plus a list entry, never a flag | per app | T0.1 | remove the line |
| 21a | `catalogue/workloads.yaml` | **The catalogue.** Ship a three-line worked example in the same commit — one workload, one entitlement — because rows 13 and 22 both consume it and two implementers can otherwise produce incompatible files from the same prose. One entry per workload identity: `owner_login`, `owner_id`, `repo_name`, `repo_id`, `environment` or `ref`, `entitlements`, and the client ID. One entry per entitlement: scope, role, description, optional built-in ClusterRole | Three consumers read this and nothing else: the realm render (row 13), the orphan-user reaper (row 14's initContainer) and `render-authn.sh` (row 22). It is the object lab ADR 0013's lifecycle property is about | — | T0.5 | revert |
| 22 | `scripts/render-authn.sh` | **The single generator**, in *this* repository, next to the catalogue it reads. Emits `authentication-config.yaml` (issuer, `discoveryURL`, `certificateAuthority`, `audiences`, the enumerated `azp` list, the absolute-groups CEL rule, claim mappings with the `idp:` prefix), the audit policy, the drop-in, **and row 31's `NodeOp` manifest with those files inline**. Takes the catalogue path as an argument against a local checkout; never fetches over the network | Otherwise the runbook, the fragment and the NodeOp are three hand-authored copies of the same bytes, first compared at the next reinstall | 21a | T0.5 | delete |
| 22a | `.github/workflows/validate.yaml` | This repository has **no `.github/` directory at all** today. Add T0.1–T0.6, the catalogue-regeneration check (a catalogue change with no committed regeneration fails), and — folded into the same workflow the `kairos-operator` plan creates — the one-`NodeOp`-per-PR and singular-`hostname`-selector checks, globbed over **every** path that can produce a `NodeOp` and configured as a **required status check**, since §2.8 makes it load-bearing for node ordering rather than for style | Half of §5.3's seam mechanism has nowhere to run otherwise | 22 | its own run | revert |

### 5.2 `homelab-kairos` — the node change

| # | File | What | Why | Rollback |
|---|---|---|---|---|
| 23 | `configs/cluster/17-apiserver-authn.yaml` | Boot stage invoking the generator: writes the authn config (`0600`), the audit policy, then `/etc/rancher/k3s/config.yaml.d/30-authn.yaml` using **`kube-apiserver-arg+:`** | List keys replace by default; a missing file is a hard apiserver startup failure, so file first, drop-in second, same stage | remove from `fragments.list` |
| 24 | `configs/cluster/18-idm-hosts.yaml` | Boot stage, **not one-shot**, writing the host entries for both IdM names from `cluster.env` | `/etc/hosts` is ephemeral on Kairos; a sentinel-guarded write silently vanishes on first reboot | remove |
| 25 | `clusters/k8s-prod/config/11-cluster.yaml` | add `idm-host`, `idm-internal-host`, `idm-address` | ADR 0013: one place per cluster value | revert |
| 26 | `configs/base/00-base.yaml` | add authn-config digest and reload-metric checks to the status screen. **`github:Vonor` is kept** (§12 decision 5) | Drift on the trust file is otherwise invisible. The key-pinning half was considered and declined; the consequence is recorded in decision 5 and in `docs/identity.md`, not silently dropped | revert |
| 28 | `.github/workflows/validate.yaml` | regenerate from a **pinned commit** of `kairos-gitops` and fail if the committed expected file differs | The `kairos-configs` half of §5.3's equality check; the `kairos-gitops` half is row 22a | revert |
| 29 | `docs/adr/0018-apiserver-oidc-trust.md` | The two-path asymmetry (git = rebuild, runbook = day 1) and why the trust file is not in the GitOps plane | — | — |

### 5.2a `kairos-gitops` — node delivery (requires `kairos-operator`)

**This does not become a new Application.** An earlier draft created
`apps/idp-nodeconfig/resources/` and was wrong twice: it was an orphan directory with no
`base/`, no overlay and no line in the cluster `kustomization.yaml`, so ArgoCD would never have
read it; and a flat, accumulating `resources/` tree is the wrong shape for once-only CRs. The
`kairos-operator` plan has already designed the right container for them — `clusters/k8s-prod/
upgrades/` with an `active/`→`archive/` split, served by its `kairos-upgrade` Application in
`kairos-system` (a `privileged`-labelled namespace, since these Pods are privileged by design).
Row 31 land **there**, under that Application and that `AppProject`, not in a second one.

Consequences that must be carried across rather than rediscovered:

- **`selfHeal: false` on the serving Application.** Node status lives inside the `NodeOp`
  object (`nodeop_controller.go:1347-1349` starts work for any node with no status entry), so
  delete-and-recreate under the same name is not a no-op — it re-runs. With `selfHeal: true`,
  `kubectl delete nodeop …` mid-rollout is reverted within seconds and restarts that node's
  apiserver a second time. `prune: true` stays.
- **Completed manifests are `git mv`d to `archive/`**, which is outside the Kustomize
  `resources:` list. Otherwise a fresh provision replays every dated `NodeOp` ever written —
  against a node whose install-time fragment already wrote the identical file — and restarts
  all three apiservers for nothing. The repo rule is that the tree must be correct on every
  rebuild, not only on the day it lands (ADR 0008).
- The name is burned once used: re-applying a change means a new dated file, never an edit.
- The shared `AppProject` needs `operator.kairos.io/NodeOp` and core `ConfigMap` added to its
  `namespaceResourceWhitelist` — as designed it lists only `NodeOpUpgrade`, so both of these
  objects would be rejected.
- Ordering, in ADR 0008's style: `SkipDryRunOnMissingResource=true` **and**
  `retry: {limit: 10, backoff: {duration: 10s, factor: 2, maxDuration: 3m}}`. The operator
  install ships no webhook, so the only inbound edge is CRD registration — but
  `SkipDryRunOnMissingResource` covers the dry run only, and the apply itself still fails on an
  unregistered kind. No `ServerSideApply` for this content (a ConfigMap and three small CRs);
  per ADR 0003 it is absent unless the serving Application already carries it.

| # | File | What | Why | Depends on | Validation | Rollback |
|---|---|---|---|---|---|---|
| 31 | `clusters/k8s-prod/upgrades/active/nodeop-<date>-<node>.yaml` | One dated `NodeOp` per node, **one per pull request**, **emitted by `render-authn.sh`** with every file inline in `spec.command` as heredocs. It writes `/oem/19-idm-hosts.yaml` **and** `/etc/hosts`, then the authn config and audit policy, then the drop-in; runs `chroot /host systemctl restart k3s`; asserts the internal issuer resolves and its discovery document fetches against the internal CA; then polls the node-local `/readyz?verbose` until every check including `etcd` is `ok`; on a 3-minute timeout it removes `30-authn.yaml`, restarts again and exits non-zero. `image` pinned by digest, `backoffLimit: 0`, no cordon, no drain, `rebootOnSuccess: false`, `stopOnFailure: true` | `NodeOpSpec` has **no** `volumes`, `volumeMounts`, `env`, `envFrom` or `serviceAccountName` (`nodeop_types.go:12-103`) — the Job is one container with hostPath `/` and a command, so a ConfigMap cannot be mounted and the content must be inline, generated. No `HostPID` either, so the restart goes through `chroot /host`. The default image is `busybox:latest`, a mutable tag for a privileged host-root container. `backoffLimit` defaults to 6, which would re-run the whole command — restart included — up to seven times | kairos-operator, V6, V7 | own-node `/readyz` **and** issuer resolution inside the Job; human cross-node gate between PRs | **SSH only** — see §8.1. Deleting the manifest reverts nothing on the node (`handleDeletion` removes a ClusterRoleBinding and a finalizer), and with `selfHeal: false` it also does not re-run |
| 11a | `clusters/k8s-prod/apps/idp-rbac/resources/vap-nodeop.yaml` | `ValidatingAdmissionPolicy` on `nodeops`/`nodeopupgrades`: reject unless the creator is ArgoCD's application-controller ServiceAccount; reject any manifest without a singular `kubernetes.io/hostname` selector; reject `rebootOnSuccess: true` without an explicit annotation | Git access control cannot be the only control — the operator watches these cluster-wide, so the verb alone is host root. This also promotes the operator plan's "one node per manifest" PR checkbox from a human habit to an enforced invariant | — | N20 | delete |

Only after `kairos-operator` is installed and its own blocking items are closed — except row
11a, which lands with `idp-rbac` regardless, since it costs nothing when no `NodeOp` exists and
closes the verb before anything can use it. Until then, §8.1's SSH runbook is the delivery
path and row 31 are not authored.

**Shared, not duplicated.** The `kairos-operator` plan already creates the `AppProject`, the
`CODEOWNERS` file and `validate.yaml` in a repository that has **no `.github/` directory at
all** today. Row 31 use those, and extend rather than copy them: the CI check that enforces
a singular `kubernetes.io/hostname` selector and forbids `force: true` must cover every
`NodeOp` under `upgrades/active/`, not only `NodeOpUpgrade`, because a `NodeOp` with no
selector targets **all** nodes (`spec.concurrency: 0` means all). Leaving this app on
`project: default` would be worse than sharing: stock `default` permits `*/*` cluster-wide, so
the app that rewrites what the apiserver trusts would be the *less* constrained of the two.

### 5.3 The catalogue seam — how one catalogue feeds two repositories

Reverting the `azp` rule to an enumerated list (§4.4) created a seam that the prefix
predicate did not have: the catalogue lives in `kairos-gitops` (it is GitOps data and it
drives the realm file), while the generator that renders the apiserver's trust file lives in
`homelab-kairos`. Both obvious implementations are wrong — fetching the catalogue over the
network makes the apiserver's trust configuration depend on repository availability and
re-crosses the boundary drawn in §2.2, and copying the catalogue into `homelab-kairos`
recreates the two-sources-of-truth problem in a new place.

The mechanism is therefore specified, not left to the implementer:

1. **One catalogue file and the generator both live in `kairos-gitops`.** (Revised from the
   round-3 wording, which put the generator in `kairos-configs` — §2.8 moves the primary
   delivery path here, so the generator belongs next to the catalogue it reads.)
   `render-authn.sh` takes the catalogue path as an argument against a **local checkout**; it
   never fetches over the network, so no node's trust configuration is ever a function of a
   repository being reachable.
2. **The generated `authentication-config.yaml` is committed in both places, and CI enforces
   equality.** In `kairos-gitops` it is row 31's inline `NodeOp` content, per T0.5; in `kairos-configs`
   it is the expected file the install-time fragment renders. `kairos-configs` CI regenerates
   from a **pinned commit** of `kairos-gitops` and fails on mismatch; `kairos-gitops` CI fails
   when a catalogue change has no corresponding committed regeneration. Two copies remain —
   that is inherent to "a running node and a reinstalling node need the same bytes from
   different sources" — but neither can drift silently, and only one of them is hand-authored
   (neither, in fact: both are generator output).
3. **Ordering is mandatory and safe in only one direction: realm first, nodes second.** A
   catalogue entry that has not yet reached the three nodes produces a workload whose tokens
   the apiserver rejects — fail-closed. The reverse order pre-authorises a client that does
   not exist yet.

The orphan-user reaper (§2.4) reads the same catalogue file, under the same rule.

> This paragraph is the one part of the design that **no reviewer has seen**. It was written
> in response to the Platform gate's final blocking finding, after the three-round review
> budget was spent. See §4.3.

### 5.4 Not in this plan, deliberately

ARC and everything CI-side (phase 2, §12 decision 3); off-node audit shipping (§11);
sealed-secrets or SOPS (§11).

**Database backup — deliberately out of scope, by the operator's decision.** This is a
rebuildable homelab, and the cost of losing the Keycloak database is bounded and small: the
realm returns from git via kcc, and the human half — a handful of accounts, their passkey
registrations and break-glass group membership — is re-created by hand in minutes. What is
genuinely lost is Keycloak's admin event history, which §2.4 relies on as the only record of
privilege changes, because human membership is deliberately not in git. Accepted. A backup
mechanism is planned later; §11 records the constraints so they are not re-derived.

---

## 6. Implementation order

One PR per row, against a fresh branch from `main`, matching this repository's existing
history. **No PR may be opened while V2, V3′ or V4′ (§11) is open.**

Each PR adds its own line to `clusters/k8s-prod/kustomization.yaml` (row 21) rather than
batching them, so an app is enabled by the change that introduces it.

Core only. Adjacent hardening (§13) is not scheduled here.

| PR | Repo | Contents | Gate |
|---|---|---|---|
| 0 | — | Close V2, V3′, V4′ | all three answered in writing |
| 1 | gitops | #22a CI workflow skeleton (this repo has none) | T0.1–T0.3 run on a PR |
| 2 | gitops | #18, #19, #20 (address, Selector, replicas) | T0.1, T0.4; existing 404 route still attached |
| 3 | gitops | #1, #2 keycloak-operator | operator Ready, CRDs registered |
| 4 | gitops | #3 the `keycloak` Application (content-carrying, `source.path` → `apps/keycloak/resources`) + #9 PKI + the two hand-applied CA Secrets | certificates Ready. The Application must land in the same PR as the first file in the directory it serves, or ArgoCD never reads it — the orphan-directory defect §5.2a diagnoses |
| 5 | gitops | #4–#7 DB, credential Job, Keycloak CR, IdM Gateway | Keycloak Ready; A5; V4′ (`jwks_uri` string) |
| 6 | gitops | #8 route path allow-list | N17; human login reaches the login page |
| 7 | gitops | #21a catalogue, #12–#14 realm + kcc Job | A1–A4; realm present |
| 8 | gitops | #15, #16 CronJobs | A6, A7 |
| 9 | gitops | #17 idp-rbac, #11a the `NodeOp` admission policy | N6 against CI **and** human; N20, N21 |
| 10 | gitops | #22 generator, #22a T0.5 + catalogue-regeneration check | output matches every committed copy |
| 11 | kairos | #25 cluster values, #28 equality check, #29 ADR | CI regenerates from a pinned commit and matches |
| 12 | kairos | #23, #24 fragments, #26 status-screen drift checks | renders on a rebuild; not yet applied to live nodes |
| 13 | ops | **Rolling enablement, one node at a time** — §8.1's SSH runbook | per node: issuer resolves, discovery fetches, `/readyz?verbose` all `ok`, human login works |
| 14 | — | Phase 2: CI workload identity, once a repository needs it | N10a–N15 **before** any cluster identity exists |

---

## 7. Acceptance tests

### Tier 0 — workstation, no cluster

- **T0.1** `kustomize build clusters/k8s-prod` succeeds.
- **T0.2** `kustomize build clusters/k8s-prod/apps/<app>/resources` for **every**
  content-carrying app. Required because T0.1 renders only `Application` objects.
- **T0.3** rendered output passes `kubeconform` / `kubectl --dry-run=client`.
- **T0.4** every HTTPRoute in the rendered tree sits in a namespace the Gateway's Selector
  admits.
- **T0.6** `GET /repos/fam-melcher/kairos-gitops/codeowners/errors` returns an empty list. An
  unverified `CODEOWNERS` is indistinguishable from no `CODEOWNERS`, and fails silently.
- **T0.5** `render-authn.sh` output matches **every** committed copy byte for byte: the
  `kairos-configs` expected file, and row 31's `NodeOp` manifest. A catalogue change with no
  committed regeneration fails.

### Tier A — containers on the workstation (no cluster needed)

- **A1** kcc applies the realm to Keycloak 26.6.4 cleanly; re-run is idempotent.
- **A2** *negative*: a `client-attributes` condition written as a native array instead of a
  JSON string makes kcc exit non-zero **and** subsequent client reads return HTTP 500 — and
  re-importing a corrected file repairs the realm in one run.
- **A3** removing a workload entry deletes its client and client policies, and the reaper
  deletes its user, its federated identity link and its group membership.
- **A4** a hand-created human account and a hand-made group membership survive two imports.
- **A5** the credential Job run twice yields a byte-identical Secret and a working connection.
- **A6** a hand-edited `redirectUris` on the human SSO client is reverted by one CronJob run.
- **A7** the reconciler exits non-zero on: an orphan client, a duplicate `(iss,sub)`, a client
  with a second grant type enabled, and an unexpected `master`-realm user.

### Tier B — cluster (rebuilt `k8s-dev`, or `k8s-prod` in a window)

Positive: human login with a second factor yields a working kubeconfig; a CI exchange yields
a token; `kubectl auth whoami` shows `idp:<name>` and full group paths; CI creates a
Deployment in its namespace.

Negative — each must **fail**:

| # | Test |
|---|---|
| N1 | token with `aud != kubernetes` |
| N2 | token from a realm client outside the `azp` list |
| N3 | replayed client assertion → `400 Token reuse detected` |
| N4 | run from a non-`main` branch against `environment: production` — rejected by the branch policy, and with that removed, by the `ref` claim enforcer |
| N5 | the same assertion against `client_credentials`, and against every other grant type |
| N6 | CI **and human**: read secrets, create a ServiceAccount, mint a SA token, create a RoleBinding, create a privileged/hostPath pod — all denied; create and list a Deployment — allowed |
| N7 | groups mapper flipped to leaf names → apiserver rejects the token |
| N8 | disabled account with sessions terminated never passes the password form |
| N9 | `kubectl` with no credential → `Unauthorized` |
| N10a | from inside a runner: ARC's GitHub App Secret unreadable, no ServiceAccount token mounted, no docker socket, no host mounts. **Own-node** 2379/2380/10250 are reachable and asserted as such — NetworkPolicy cannot govern own-node traffic, and recording the residual is what makes option B the end state rather than a preference |
| N10b | the **other two** nodes' 2379/2380/10250 and the Ceph mons on 6789/3300 → unreachable. This is what the runner NetworkPolicy buys, and it is ordinary cross-node traffic that k3s's kube-router controller does govern |
| N11 | a workflow declaring `container:` or `services:` fails to start |
| N12 | a repository outside the runner group is never assigned a runner |
| N13 | a job without `permissions: id-token: write` fails at the login step |
| N14 | a fork pull request obtains no token and cannot execute on the scale set |
| N15 | a `refs/tags/*` or `pull_request` subject is rejected |
| N16 | an HTTPRoute outside `keycloak` claiming an IdM hostname is refused by admission |
| N17 | `POST /realms/k8s/clients-registrations/openid-connect` unreachable off-cluster |
| N18 | a pod in `keycloak` cannot reach anything outside its allow-list |
| N19 | *withdrawn* — tested revocation replay after a database restore; §5.4 removed backup from scope. Deliberate, not an editing slip |
| N20 | admission, proved as cluster-admin so RBAC is not what is being tested: a `NodeOp` from any ServiceAccount other than ArgoCD's application-controller → rejected; one whose `nodeSelector` matches more than one node → rejected; `rebootOnSuccess: true` without the annotation → rejected. The middle case is the one that stops three apiservers restarting at once |
| N21 | RBAC, before admission is reached: as the CI identity, as a human in `idp-operate`, and as a human in `view`, `kubectl create -f nodeop.yaml` in their own namespace and in `kairos-system` → denied |
| N22 | from a job on the scale set, `GITHUB_TOKEN` cannot create a branch, commit, tag or pull request in any repository in the runner group, and no App token or PAT is reachable from the pod |
| N23 | a request to the Keycloak Service carrying `X-Forwarded-Host: attacker.test` does **not** change `jwks_uri`; and if it ever does, the apiserver's key refresh **fails closed** against the pinned internal root rather than following the steered URI — assert the failure mode, not just the absence of the change. Without `proxy-trusted-addresses`, `backchannelDynamic` plus `proxy.headers` lets any pod that can reach the port steer the document the apiserver reads — and row 10 deliberately opens intra-namespace ingress to that port |

---

## 8. Rollback and recovery

### 8.1 Rolling enablement, per node, one at a time

**This is the delivery path**: run by hand over SSH, one node at a time. The `NodeOp` variant
is deferred to §13; its ordering caveats — `concurrency` and `stopOnFailure` are per-object and
guarantee nothing across objects, and the `/readyz` gate cannot live in the container — are in
§2.8. Eight steps:

0. **Preconditions, before node 1 is touched and re-confirmed between nodes.** The whole
   quorum-safety argument below assumes a 3/3 start, and nothing else checks it: all three
   nodes `Ready`; all three etcd members healthy and voting (`/readyz?verbose` on each shows
   `etcd` and `etcd-readiness` `ok`); a working root SSH session **proven on all three** and
   left open — SSH is both the delivery path and the only rollback, so unproven access to node
   2 must not be discovered after node 1 is down; and `/etc/rancher/k3s/k3s.yaml` confirmed
   usable from a second node. Abort the round if any is not met. If the cluster is already at
   2/3 from an earlier event, step 6 takes it to 1/3 with no API left to observe it.
1. `install -d -m 0700 /etc/rancher/k3s/authn /etc/rancher/k3s/audit /var/log/kubernetes/audit`
2. **Make the internal issuer name resolve, and make it survive a reboot.** Write
   `/oem/19-idm-hosts.yaml` (a real partition; Kairos executes every `/oem/*.yaml` at boot —
   the premise ADR 0016's sentinel design rests on) **and** `/etc/hosts` directly for the
   current boot. Both, in that order. Writing only `/etc/hosts` loses the entry at the next
   reboot and never regains it, because the boot fragment is not in this node's
   `90_custom.yaml`.
3. Copy the **generated** authn config and audit policy; verify with `sha256sum` against the
   generator's output, and write that digest to `/oem/.authn-config.sha256`. Row 26's drift
   check compares against this baseline; the boot stage that would otherwise write it never
   runs on an already-installed node (§1.2 fact 1), so without this step the check has nothing
   to compare against on all three live nodes.
4. **Assert the issuer is reachable before making the apiserver depend on it**:
   `getent hosts idm-internal…`, then `curl --resolve` the discovery document against the
   internal CA. Skipping this is the trap — the apiserver is explicitly allowed to start with
   an offline issuer, so it comes up clean, `/readyz` goes green, and every OIDC login fails
   with a symptom that names neither DNS nor the Gateway nor the IdM.
5. Write `/etc/rancher/k3s/config.yaml.d/30-authn.yaml` using `kube-apiserver-arg+:`.
6. `systemctl restart k3s` — containerd and running pods survive it (`KillMode=process`).
7. Wait on the node, not on a clock: `/readyz?verbose` until every check including `etcd` is
   `ok` (expect 30–90 s; treat 3 minutes as failure). Confirm all three nodes `Ready` and no
   `failed to load authentication configuration` in `journalctl -u k3s`.
8. Only then move to the next node.

**Rollback, for both delivery paths: SSH.** `rm /etc/rancher/k3s/config.yaml.d/30-authn.yaml
&& systemctl restart k3s` — the whole change is one file. If a node still will not start,
stop: leave it down (2/3 holds quorum) and do not touch the others.

There is no in-cluster rollback, and none is planned: a `NodeOp` cannot be undone by deleting
it, and authoring a corrective one needs a working apiserver on the node — exactly what is down
when a rollback is called for. **Verified SSH to all three nodes is therefore step 0**, not an
afterthought.

The residual, since §12 decision 5 keeps the `github:` shorthand: the nodes' authorized keys
resolve from an external account at every boot. It is not fatal mid-procedure — `/home` is in
Kairos's persistent bind list, so the key file written on a previous boot survives, and this
procedure performs no reboot (step 6 restarts k3s, `KillMode=process`). Outside that window, a
change to that account silently re-keys all three nodes at their next boot, and there is no
console fallback: `00-base.yaml` masks `getty@tty1`–`tty6`, sets `PasswordAuthentication no`
and `PermitRootLogin no`, and no password exists. "Lost SSH" means reinstall.

Meanwhile: the restarted apiserver drops in-flight watches (ArgoCD may briefly show
`ComparisonError`); if that node held the kube-vip lease, the VIP fails over in about 5 s.
Content changes **after** the flag is in place need no restart — the file is re-read about
every 60 s, and an invalid file leaves the previous configuration active. The **audit
policy** is read at startup only, so editing it does require another restart.

### 8.2 Recovery

| Loss | Recovery | Tested by |
|---|---|---|
| Keycloak pod | operator reschedules | — |
| Keycloak DB | **no backup exists, by decision (§5.4).** Rebuild: let the StatefulSet recreate an empty database, re-run the credential Job, re-run kcc to restore the realm from git, then re-create human accounts and re-enrol passkeys by hand and re-join break-glass membership. Keycloak's admin event history — the only record of who was granted what — is gone | A1 (realm re-import) |
| Realm corrupted or wiped | re-run kcc from git | A1 |
| Malformed client policy | re-import a corrected realm file (kcc imports policies before clients) | A2 |
| IdM unreachable | node-local kubeconfig over SSH — client-certificate authentication, unaffected by any OIDC outage | — |
| Trust file invalid or drifted | the `/oem` digest and `apiserver_authentication_config_controller_last_config_info` disagree → restore from the generator's output over SSH. Not self-announcing: an invalid file on reload leaves the **previous** config active, so authentication keeps working while the file on disk is wrong | drift check on the status screen |
| `NodeOp` applied without a matching commit | a later reinstall renders the committed fragment and silently returns that node to older trust content. The rule, not the fix: no `NodeOp` is ever applied outside a merged commit | CI one-manifest-per-PR check |
| Node lost | reinstall from ISO; the discovery probe selects the join role; remove the stale etcd member first | — |
| All three nodes lost | `--cluster-reset --cluster-reset-restore-path=<snapshot>` plus the cluster token from `secrets/k3s-token.sops.yaml` — **requires an off-box snapshot, which does not exist today** (§13) | — |
| ArgoCD lost | genesis-node bootstrap | — |

---

## 9. ADR changes

Next free number in this repository is **0012**. Four new ADRs, not seven — the review
explicitly flagged that "consolidate, do not accumulate" and seven ADRs were in tension.

- **0012 — Identity provider component set and deployment shape.** Keycloak via the official
  operator at 26.6.x; plain Postgres; rejected: CloudNativePG (backup methods unavailable
  here), hand-written Keycloak Deployment, an out-of-cluster IdM. Records why `truststores`
  alone was insufficient and what `https-client-auth` / `https-management-client-auth` do, so
  the next reader does not re-derive it from a pod that never goes Ready.
- **0013 — The realm as code, without Terraform.** keycloak-config-cli, with the measured
  gate result, the three operational corrections, and the user-deletion gap and its reaper.
  Rejected: `KeycloakRealmImport`, Crossplane, Terraform/OpenTofu — each with the reason.
  Records the deliberate exception to ADR 0004's provenance rule (a third-party tool
  configures a first-party product) and its standing cost.
- **0014 — Apiserver trust and how it reaches the nodes.** The two legs and `discoveryURL`;
  the internal CA and its hand-applied keys; the enumerated `azp` list and the single
  generator; the rebuild-versus-running-cluster split, and `NodeOp` as the delivery mechanism
  once `kairos-operator` exists. Records explicitly that the file lives in `kairos-configs`
  for rebuild correctness and **not** as a security boundary: merge access to `kairos-gitops`
  already implies privileged host execution through ArgoCD's cluster-admin, and in this
  environment **no technical control gates it** — `CODEOWNERS` cannot fire against an
  Organization account and there is no second reviewer (decision 9). The controls that do exist
  are the human `/readyz` gate between nodes and, if `NodeOp` is ever adopted, the admission
  policy in row 11a. Required review was considered and is unavailable; the reason is recorded
  so the next reader does not reintroduce it as though it were in force. Rejected: system trust store, a pinned public
  root, and fetching the catalogue over the network at boot.
- **0015 — Identity-derived authorization.** The `idp:` prefix, full group paths, the
  entitlement naming contract, `idp-`-prefixed object names, PSA `restricted`, and why `edit`
  is bound for nobody. Records the bootstrap-RBAC collision that motivates the prefix.

In `homelab-kairos`: **0018 — apiserver OIDC trust delivery** (§5.2 #29). Its ADR 0006
("control plane nodes only") must be amended if runner option A is ever chosen.

---

## 10. Documentation changes

- `README.md` — one row per new app in the "Current state" table; correct the "two kinds"
  paragraph (three exist) and the table's existing omissions (`ceph-csi-rbd`, `cert-manager`,
  `cert-manager-config`); one short section on obtaining a kubeconfig, naming `kubelogin` as
  the required client tool.
- `docs/identity.md` — **the single human-facing document**, and the only one a new operator
  should have to read: what exists and why; the blast-radius table — with **repository merge
  access ranked above break-glass SSH** (declarative multi-node scope, no anomaly signal, no
  undo) and the note that in this environment both collapse into one GitHub identity, which is
  what makes §12 decision 5 a decision about both paths; the kcc keystore as the top row of
  what a single credential grants; the group naming contract; onboarding and offboarding a repository (one
  catalogue entry **plus** pushing one generated file to three nodes); granting and revoking a
  human, with all three revocation steps; break-glass; the day-1 and recovery runbooks;
  meaningful rejected alternatives. Target length: short enough to read in one sitting.
- The lab's `HANDOVER*.md` files are **not** copied into this repository. This plan and the
  four ADRs supersede them for production; the lab repository remains the record of the
  experiments.
- One correction to carry across when restating lab findings: both 26.6.2 and 26.7.1 do log
  `Authentication failed`, so the handover's "thrown, caught and never logged" line is no
  longer true.

---

## 11. Unresolved questions

Blocking implementation (PR 0):

- **V2** — the production repository's actual OIDC subject. `kairos-gitops` predates the
  2026-07-15 immutable-subject cutover, so its subject format, and what a rename does to it,
  must be read from `GET /repos/{owner}/{repo}/actions/oidc/customization/sub` rather than
  composed by hand. Whether to opt the org in is a coordinated change: authentication is down
  between the GitHub flip and the realm update.
- **V3′** — confirm kcc 6.5.1's `keycloak.tls.keystore-*` performs client-certificate
  authentication against a `client-x509` client over pod-terminated HTTPS. **Assert first that
  `https-client-auth=required` is actually in effect**; against a server that is not asking for
  a certificate the result is meaningless either way.
- **V4′** — confirm k3s v1.35 honours `discoveryURL` + `certificateAuthority`, then assert the
  string, not a yes/no: `curl` the internal discovery URL and check that `jwks_uri` equals
  `https://idm-internal.idp.k8s-prod.home.fam-melcher.net/realms/k8s/protocol/openid-connect/certs`
  **literally, scheme included** — an `http://` there is the silent downgrade in §2.3.
  **The whole PKI design rests on this one point.** If `jwks_uri` cannot be made to resolve against the internal host,
  the fallback is *not* the struck public chain — it is an internal-CA-only certificate on the
  public name, with the root distributed to the two human workstations. Stated here so it is
  not rediscovered under pressure.

Blocking row 31 specifically (not PR 0):

- **V6** — the `NodeOp` semantics this plan relies on were verified for `NodeOpUpgrade`, one
  CRD further up the chain. Read `nodeop_controller.go` at `v0.1.1` and record with
  `file:line`: whether a bare `NodeOp` creates its per-node Job once per object name, whether a
  Completed `NodeOp` is inert on re-reconcile, whether a `spec` edit is a no-op, and whether it
  runs any preflight and under what deadline. Also confirm the `kubernetes.io/hostname` label
  values on the three prod nodes, which row 31 targets through.
- **V7** — confirm `chroot /host systemctl restart k3s` works from a `NodeOp` container on
  `k8s-dev`. `NodeOpSpec` cannot set `HostPID`, so the `nsenter` pattern the operator uses for
  its own reboot Pods is unavailable, and there is no fallback inside a `NodeOp` if this fails.

Not blocking PRs, but unanswered:

- **V5** — whether an uninitialised JWT authenticator affects `/readyz` on k3s. It does not
  need to gate PRs, but it **must** be answered before the day-1 runbook (§8.1), because
  `/readyz?verbose` is that runbook's per-node gate and therefore its rollback trigger.
- **An offline root with an in-cluster intermediate**, recommended by the Security gate as
  the improvement over §2.3's hand-applied keys: generate the root on a workstation and keep
  it offline, hand-apply only a `pathlen:0` intermediate name-constrained to
  `idp.k8s-prod.home.fam-melcher.net` (Go's verifier enforces name constraints, so the
  constraint is load-bearing on the apiserver leg), and pin the **root** in
  `certificateAuthority`. Same steady-state cost; materially cheaper recovery — rotating a
  compromised intermediate is a Secret replacement, whereas rotating a pinned root is a
  coordinated three-node edit during an active incident. See §12 decision 8.
- **Sequencing against the `kairos-operator` work.** That plan is reviewed (*approve with
  changes*) but unmerged, and gated on its own four blocking fixes plus the k3s-binary-path
  prerequisite. This plan does not depend on it — §8.1's SSH path works without it — but the
  `NodeOp` delivery in §2.8 and row 31 does. If the operator lands first, PR 10 becomes a
  commit instead of an SSH session, and every later change to the trusted issuer or the `azp`
  list becomes a reviewed manifest. The two efforts should agree on one `AppProject` and one
  set of GitHub controls rather than inventing them twice.
- **Database backup, deferred by decision (§5.4).** When it is implemented, the constraints
  the review established still apply and should not be re-derived: a `pg_dump` of this database
  is credential material (Keycloak stores second-factor secrets in `CREDENTIAL.secret_data` as
  plaintext JSON next to password hashes), so it must be encrypted before it lands with a key
  the cluster cannot read; the transfer should be pull-only so the cluster holds no credential
  into the collector; and a restore silently re-enables revoked accounts, so the restore
  procedure has to end by replaying the revocation list.
- **Re-running the bootstrap teardown.** §2.5 step 3 deletes the bootstrap admin user and its
  Secret, and relies on `idp-reconcile` to *detect* the operator recreating both. Detection
  only, for the top row of the blast-radius table — the runbook must re-run step 3 after every
  operator upgrade or `Keycloak` CR change, not only after a restore.
- Off-node **audit log** shipping. The apiserver audit policy lands in PR 9–10 and writes to
  a node-local path with rotation; a pull-based collector outside the cluster is the stated
  requirement and has no owner yet. Until then, every principal who can reach cluster-admin
  can also delete the record of having done so.
- **Secret management.** Four hand-applied Secrets will exist (Ceph, Cloudflare, and the two
  CA keys). ADR 0011 named "a secret belonging to a workload" as the trigger for sealed-secrets
  or SOPS. That trigger has arguably been met; deferring it a third time should be a written
  decision, not silence.
- Whether `k8s-dev` ever gets any of this, and whether it would trust the same issuer.
- The realm serves one cluster today. Group paths already carry the cluster name, so a second
  cluster is additive — but nothing has exercised it.

---

## 12. Human decisions required

1. **DECIDED — IdM hostnames.** `idm.home.fam-melcher.net` (public, Let's Encrypt, browsers)
   and `idm-internal.home.fam-melcher.net` (apiserver only, internal CA, resolved solely by the
   node host entries). Deliberately cluster-neutral: this string lives in `iss` and in every
   kubeconfig for as long as the realm exists, so it survives the cluster being rebuilt or
   renamed. Both sit outside `*.k8s-prod.home.fam-melcher.net`, so the main Gateway cannot
   serve either name. **Still needed as input: one free address on the prod LAN segment** for
   the IdM Gateway, and the public A record pointing at it.
2. **DECIDED — passwordless passkeys, no hardware keys.** Realm browser flow is
   `webauthn-authenticator-passwordless` REQUIRED, resident key required, user verification
   required; no password in the flow, so the realm password policy stops applying to humans.
   Keycloak recovery codes are enabled, since there is no backup authenticator. Two consequences
   recorded rather than hidden: a synced passkey puts the platform vendor's account in the
   cluster's trust path — the trade taken instead of a second hardware key — and first
   enrolment needs a temporary password plus a `webauthn-register-passwordless` required
   action, because no SMTP is configured for an admin-issued action token. The automated login
   test can no longer drive a TOTP secret and needs Chrome's virtual authenticator over CDP,
   or it becomes a manual check. Third consequence, and the one easiest to miss: a recovery
   code is a phishable single-factor bypass of the very origin-bound factor chosen to defeat
   phishing. For any account able to hold `idp:/k8s/k8s-prod/cluster/*`, the documented recovery
   path is therefore the node-local break-glass kubeconfig — already the accepted top-privilege
   route — not a recovery code.
3. **DECIDED — runners pinned to one named control-plane node, with repo-side hardening as the
   compensating control.** The trade, stated explicitly: this lowers the probability that
   hostile code reaches the runner rather than the blast radius once it does. A container
   escape on that node is still cluster-admin via `/etc/rancher/k3s/k3s.yaml`, all Secrets via
   the etcd client certs, and a rewrite of the hot-reloaded trust file. Accepted deliberately
   for a rebuildable homelab. The control set is §2.7.1; the residual it does **not** cover is
   a compromised maintainer account or **any** change the sole maintainer merges — there is no
   review step (decision 9), so the accepted cost is every merge, not merely a bad one.
4. **DECIDED — stay on the current GitHub plan; no human approval gate exists.** Required
   reviewers on environments need Enterprise for private repositories, and are not bought.
   Branch binding is therefore exactly the two automated mechanisms of invariant 5 — the
   deployment branch policy and the `ref` claim enforcer — and **merging to `main` is the only
   gate on a production deploy**. Documentation must say that plainly and must never describe
   environments as an approval control; the lab made that claim and had to withdraw it.
5. **DECIDED — keep `github:Vonor`; no key pinning, no hardware MFA mandated.** Rotating a key
   stays a GitHub-side action needing no repo edit, which is the benefit being kept. The
   consequence, recorded rather than argued: that account's key list **is** the trust list for
   node root on all three control-plane nodes, and the same account can merge to both
   repositories, so a key added there is node root with no git trace and the two highest-value
   paths remain one identity. The account's own 2FA posture is therefore the control protecting
   the cluster's most privileged access; `docs/identity.md` states this as such. §5.2 row 26 is
   reduced to the status-screen drift checks only.
6. **DECIDED — no secret-management tooling; four hand-applied Secrets.** Consistent with ADR
   0010/0011's precedent, adds no component, and keeps the self-managed ArgoCD install stock
   (ADR 0004). The cost lands entirely on rebuild, so `docs/identity.md` carries the checklist
   as a first-class item rather than prose: `ceph-csi-rbd-credentials` → `ceph-csi-rbd`,
   `cloudflare-api-token` → `cert-manager`, and the two CA private keys → `keycloak`, all
   applied **before** the apps converge. Nothing in git records that these exist, which is
   precisely why the checklist has to.
7. **DECIDED (orchestrator default) — one hand-applied CA key per Issuer, no offline root.**
   Generate each CA on the workstation, apply the key as a Secret, cert-manager issues from it,
   the root is pinned in the authn config. The offline-root-plus-name-constrained-intermediate
   variant is a PKI improvement, not a Keycloak requirement; it is listed in §13.
8. **DECIDED (orchestrator default) — `kairos-operator` is not a dependency of this work.** The
   per-node SSH runbook (§8.1) is the delivery path. `NodeOp` remains documented in §2.8 and
   §5.2a as the mechanism to adopt *if* that operator ships later, at which point the
   `AppProject`, namespace and CI alignment in §13 apply. Nothing in the core implementation
   waits on it.
9. **DECIDED (orchestrator default) — no required review; there is no second person.**
   `CODEOWNERS` is not cited as a control anywhere in this plan, because an organization
   account assigns no owner and a single maintainer cannot approve their own pull request. The
   real controls on the trust path are the human `/readyz` gate between nodes and, if `NodeOp`
   is ever adopted, the admission policy in §13.

**Remaining input needed before PR 1: one free address on the prod LAN segment, and the public
A record for `idm.home.fam-melcher.net` pointing at it.** That is the only outstanding item;
every other decision above is closed.

---

## 13. Adjacent hardening — not part of this change

Review findings that are real but not required for Keycloak to work. Each is implementable on
its own; none blocks the core. Listed so the evidence is not lost, not as a backlog commitment.

| Item | Why it came up | Where the evidence is |
|---|---|---|
| Default-deny NetworkPolicy baselines **beyond the `keycloak` namespace** | Row 10 (the `keycloak` policy) is **core**, not deferred — it is half the defence for `backchannelDynamic`. Everything else has none; k3s enforces policy by default via kube-router | §2.7.1 (phase 2) |
| Off-box etcd snapshots | k3s defaults write per-node snapshots that die with the node they protect | §1.2 fact 5, §8.2 last row |
| Off-node audit log shipping | On-node logs are deletable by every principal that can reach cluster-admin | §11 |
| `kairos-operator` / `NodeOp` delivery | Would make trust-file changes reviewed commits instead of SSH sessions; needs the shared `AppProject`, `kairos-system`, `active/`→`archive/`, `selfHeal: false`, and CI covering `NodeOp` | §2.8, §5.2a, V6, V7 |
| `ValidatingAdmissionPolicy` on IdM hostnames | Belt-and-braces once the IdM name is outside the wildcard, which already closes the hijack | Row 11, N16 |
| Offline root + name-constrained intermediate | Makes recovery from CA key compromise a Secret replacement rather than a three-node edit | §12 decision 7, §11 |
| Database backup | Out of scope by decision; constraints recorded so they are not re-derived | §5.4, §11 |
| Full repo-hardening set | Beyond what invariant 5 needs; decision 3 adopted the parts that matter | §2.7.1 |
| Runner-side tests N10a–N15, N20–N23 | Phase 2 only; nothing consumes CI identity today | §7 |

---

```yaml
phase: planning
architecture_status: blocked
review_rounds: 5
platform_architecture: rejected
security: accepted
implementation_allowed: false
human_decisions_required: 1
```

Nine decisions were put to the operator and closed: IdM hostnames, passwordless passkeys,
runner placement with repo-side hardening, GitHub plan, break-glass keys, secret management,
CA shape, `kairos-operator` sequencing, and required review. Three were closed as orchestrator
defaults where the choice was mine to make. **One input remains: a free LAN address and the A
record for `idm.home.fam-melcher.net`.**

**What `blocked` means here.** Round 4 returned six rejections, every one carrying a specific
required change, and every one of those changes is now in the text above — including three
that would have shipped a design that could not work at all (§4.5). None of the fixes has been
through a review pass.

Nothing in this plan is a standoff between specialists: no reviewer contests a decision another
reviewer made, and the two mandatory gates have converged independently on every architectural
question they were asked. What is outstanding is verification, not agreement. Unblocking needs:
one review pass over the round-4 fixes and §5.3; PR 0's three validation tasks (V2, V3′, V4′)
plus V6 and V7 before row 31; and decision 1 in §12, which nothing else can precede.

The honest reading of four rounds: the architecture has been stable since round 3 — one
issuer, no long-lived CI credential, one grant path, two-mechanism branch binding, generated
least-privilege RBAC with PSA, `edit` bound for nobody. What kept failing review was never the
architecture. It was the mechanisms underneath it, and each round found defects the previous
one could not have: they were in upstream behaviour that had to be read from source or run in
a container to know.
