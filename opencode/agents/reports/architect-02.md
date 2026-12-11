# architect-02 — Keycloak hostname isolation (security-01 finding #1)

## 1. Mechanism chosen: a second listener on the existing `main` Gateway, exact hostname, `allowedRoutes.namespaces.from: Selector`

Not a separate `Gateway` object. `main` is bound to the single MetalLB
`/32` this cluster has (ADR 0006); a second `Gateway` needs its own
address, deterministic assignment and its own DNS record — infrastructure
ADR 0006/0009 explicitly deferred to the internet-facing-split case, not
triggered by an intra-cluster isolation problem. Reaching for it here would
manufacture the exact "second address" complexity ADR 0006's own
Consequences section flags as future work, for a problem that doesn't need
it.

`allowedRoutes.namespaces.from: Same` is also rejected: "Same" means same
namespace as the *Gateway* (`envoy-gateway-system`), not the Keycloak
namespace. Architect-01's plan puts the Keycloak `HTTPRoute` in
`keycloak-config`'s own namespace, alongside its `Keycloak`/`CNPG` CRs —
consistent with this repo's stated convention that HTTPRoutes live beside
the workloads they route to (see the `ReferenceGrant` note already in
`gateway.yaml`). `Same` would force the HTTPRoute into
`envoy-gateway-system`, breaking that convention for no gain.

`Selector` matching a label on the Keycloak namespace is chosen: a new
listener, `hostname: "keycloak.k8s-prod.home.fam-melcher.net"` (exact, not
wildcard — Gateway API ranks non-wildcard hostnames above the wildcard
listener regardless, but `Selector` is the actual admission control, not
route precedence), `allowedRoutes.namespaces: {from: Selector, selector:
{matchLabels: {kubernetes.io/metadata.name: <keycloak-namespace>}}}`. The
auto-populated `kubernetes.io/metadata.name` label needs no coordination
with whatever creates the namespace — it always exists, unlike a
hand-authored label that depends on how `keycloak-config` ships its
Namespace object (`CreateNamespace=true` vs an explicit manifest, an
open question from architect-01's report, ADR 0004's ownership rule). This
sidesteps that dependency entirely.

## 2. Files touched

- `clusters/k8s-prod/apps/gateway/resources/gateway.yaml` — **existing
  file, unified diff** (per G3). Adds two new listener entries (`http`
  redirect-eligible + `https`, matching the existing wildcard pair's
  shape) with the exact Keycloak hostname and the `Selector` clause above.
  No change to the existing wildcard `http`/`https` listeners or their
  `from: All` — ADR 0009's acceptance stands unmodified for every other
  hostname, exactly as the brief requires.
- `clusters/k8s-dev/apps/gateway/resources/gateway.yaml` — **not touched**.
  Keycloak is k8s-prod-only per architect-01's scope; no dev listener to
  add.
- No new file under `tree/`, no new Application, no new `kustomization.yaml`
  entry. This is a content change inside the `gateway` app's existing
  per-cluster resource set (ADR 0007's per-cluster-content shape), not a
  new app.
- The new `https` listener's `certificateRefs` needs its own Secret name
  (e.g. `keycloak-tls`) distinct from `wildcard-k8s-prod-tls`, since
  cert-manager derives one `Certificate` per listener carrying a hostname +
  `tls.mode: Terminate` + `certificateRef` (ADR 0011). One extra
  Certificate/Secret pair, not tracked in git (same as the existing
  wildcard cert).

## 3. ADR compliance and scope confirmation

ADR 0002 (strategic-merge patch discipline) governs *overlay-over-base*
field overrides; `gateway.yaml` here is per-cluster content, not a
base+patch pair, so the applicable rule is G3's unified-diff requirement,
which this satisfies directly. ADR 0003 (ServerSideApply) is unaffected —
no CRD changes, the `Gateway` object stays far under the annotation-size
limit. ADR 0006's `CreateNamespace` ownership rule is untouched: this
change creates no namespace. ADR 0008 (no sync waves) is preserved — the
new listener is content inside the same `gateway` Application, converging
by the same retry/no-wave mechanism already in place; no new ordering edge
is introduced. Against security-01's five WARNING findings: none are
reopened — this change only adds admission scoping on one listener; it
does not touch the admin-console hostname sharing (#4), redirect-URI
behavior (#3), bootstrap secrets (#5), operator RBAC (#6), or node CA
trust (#7). No `NetworkPolicy` is proposed, per the scope fence.

---

DONE
