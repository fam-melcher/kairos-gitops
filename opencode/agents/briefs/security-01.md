Goal:            Adversarially review the Keycloak design packet for security findings,
                 rating each BLOCKER (must be fixed or explicitly accepted in RISKS.md)
                 or lower.

Inputs:          opencode/agents/packets/keycloak-design-01.md (the compressed design).
                 Also read, for the full design context behind any finding you need to
                 chase down: opencode/agents/reports/architect-01.md,
                 opencode/agents/reports/keycloak-01.md,
                 opencode/agents/reports/k3s-kairos-01.md.

Answer these:
1. Is the OIDC client (`kubectl`, public, PKCE) correctly scoped — could a public
   client with these redirect URIs be abused (e.g. localhost redirect hijacking,
   missing `redirectUris` exact-match enforcement)?
2. Is the groups-claim -> ClusterRoleBinding design sound? Specifically: can any
   authenticated Keycloak user cause themselves to be placed in `cluster-admins`
   (e.g. self-service group registration, realm misconfiguration, default-enabled
   registration)? Does the design need `registrationAllowed: false` and admin-only
   group assignment stated explicitly?
3. Is `allowedRoutes.namespaces.from: All` (already accepted in ADR 0009 for the
   existing Gateway) an issue now that Keycloak's login/token endpoints share the
   same Gateway/address as everything else? Could a compromised or malicious
   HTTPRoute in another namespace intercept Keycloak's Host header traffic?
4. Is exposing Keycloak's admin console on the same public-ish (LAN-wide) hostname
   as the realm's user-facing login endpoint a risk? Should the admin console be
   restricted (separate hostname, HTTPRoute-level restriction, or NetworkPolicy —
   noting NetworkPolicy baselines are explicitly out of scope for this whole
   project per the orchestrator's scope fence, so if you want one, it must be
   named as an accepted gap in RISKS.md, not designed here)?
5. Is running Keycloak's bootstrap admin credential and CNPG DB credential as
   hand-applied Secrets (this repo's established, unavoidable pattern — no
   secret-management tooling exists or will be added) an acceptable residual risk,
   or does it need any additional compensating control that fits within this
   project's scope fence?
6. Does the design give the Keycloak Operator's own ServiceAccount/ClusterRole
   any privilege that could itself be a self-escalation vector, the way ADR 0013
   flagged for kairos-operator? (You do not have exact RBAC verbs measured for the
   Keycloak Operator or CNPG per the packet's "Flagged/unverified" section --
   name this as a verification gap, rate its risk, and say whether it blocks
   proceeding or can be verified later by the implementer/verifier.)
7. Does delivering apiserver `--oidc-*` flags via a privileged host-mounted NodeOp,
   one node at a time, introduce a risk beyond what ADR 0013 already accepts for
   NodeOp in general? Is the "no oidc-ca-file, rely on host CA store containing
   Let's Encrypt's ISRG root" decision a risk if unverified on the actual node
   image (flagged as unverified in the packet)?
8. Any other finding you consider a BLOCKER that isn't covered above.

Output contract: A numbered list of findings. Each finding states: severity
(BLOCKER / WARNING / NOTE), the specific risk, and your recommendation (fix the
design now vs. accept and record in RISKS.md). Findings rated BLOCKER must be
unambiguous about what would need to change to clear them. End with the status
line.

Budget:          1200 words.

Out of scope:    Do not redesign anything yourself (no rewriting the realm, no
                 inventing NetworkPolicy, no proposing secret-management tooling —
                 those are explicitly out of scope for the whole project); your job
                 is to find and rate, not to fix.
