Goal:            Fix BLOCKER #2 from security-01: the `cluster-admins` group
                 assignment boundary is unspecified — nothing in the design states
                 that self-registration is disabled or that the privileged groups
                 are admin-only / non-default.

Inputs:          opencode/agents/findings/security-01.md (finding #2 only),
                 opencode/agents/packets/keycloak-design-01.md,
                 opencode/agents/reports/keycloak-01.md (your own prior report, for
                 the realm/client/RBAC section).

Answer these:
1. Specify the exact realm-level settings that close this gap:
   `registrationAllowed: false` (or equivalent field in the realm import), and
   confirm `cluster-admins` / `cluster-viewers` are NOT in the realm's
   `defaultGroups` (or equivalent). State the exact YAML field path/key in the
   `KeycloakRealmImport` CR this belongs under.
2. State how membership in `cluster-admins` is granted in practice (admin-console
   only, no self-service group-join flow) and whether the realm import format has
   any field that could accidentally make it self-service (e.g. group management
   permissions, default roles) — name it if so, and set it to the safe value.
3. Confirm this is a change to the `KeycloakRealmImport` resource already planned
   under `keycloak-config` (i.e. this is a NEW file under `tree/`, not a patch,
   since nothing existing ships this realm import yet) — say so explicitly so the
   orchestrator can mark this correctly for G2 vs G3.
4. State how a human/verifier can confirm the imported realm actually enforces
   this (e.g. a specific field to check post-render), since security-01 explicitly
   said "verify the imported realm enforces those properties; a prose review is
   insufficient."

Output contract: The exact realm-import fields/values to set (as they'll appear in
the YAML), confirmation of new-file status, and the verification method. End with
the status line.

Budget:          500 words.

Out of scope:    Do not touch anything outside
                 /Users/michael/dev/kairos-gitops. Do not redesign the Gateway/
                 exposure (that is architect-02's job, running in parallel on a
                 different finding). Do not propose secret-management tooling.
