Goal:            Fix BLOCKER #1 from security-01: the shared `main` Gateway lets a
                 hostile HTTPRoute in any namespace hijack the Keycloak hostname via
                 route precedence, because `allowedRoutes.namespaces.from: All` on
                 the existing wildcard listener admits routes from every namespace.

Inputs:          opencode/agents/findings/security-01.md (finding #1 only),
                 opencode/agents/packets/keycloak-design-01.md,
                 opencode/agents/reports/architect-01.md (your own prior report, for
                 the Gateway/exposure section),
                 docs/adr/0009 (the ADR that accepted the current
                 `allowedRoutes.namespaces.from: All` Gateway shape).

Answer these:
1. Design a listener/route isolation mechanism for the Keycloak hostname that does
   not depend on a human reviewing HTTPRoutes (ADR 0009's acceptance of
   cluster-wide route creation stands for every OTHER hostname; only the identity
   issuer's hostname needs to change). Consider: a second, dedicated Gateway
   listener for `keycloak.k8s-prod.home.fam-melcher.net` with
   `allowedRoutes.namespaces.from: Same` (or `Selector` matching only the Keycloak
   namespace), vs. a wholly separate `Gateway` object. Pick one and justify it
   against ADR 0002/0003/0006 (patch discipline, ServerSideApply, CreateNamespace
   rules) and ADR 0008 (no sync waves).
2. State exactly which file(s) this changes (base vs. cluster overlay), whether it
   is a new file under `tree/` or a patch against an existing file (the `main`
   Gateway definition itself, if it needs a new listener, is an EXISTING file --
   that must be a unified diff per G3, never a rewritten copy).
3. Confirm this does not reopen any of the 5 WARNING-level findings in
   security-01.md, and does not require anything outside the stated scope fence
   (no NetworkPolicy).

Output contract: A short design note: the listener/Gateway shape chosen, the exact
file(s) touched (path + new-file-or-patch), and one paragraph confirming ADR
compliance. End with the status line.

Budget:          600 words.

Out of scope:    Do not touch anything outside
                 /Users/michael/dev/kairos-gitops. Do not redesign the realm/RBAC
                 (that is keycloak-02's job, running in parallel on a different
                 finding). Do not propose NetworkPolicy.
