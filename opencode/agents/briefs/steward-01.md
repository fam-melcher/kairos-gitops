Goal:            Compress architect-01, keycloak-01, and k3s-kairos-01 reports into one
                 ≤40-line packet for the security agent's adversarial review.

Inputs:          opencode/agents/reports/architect-01.md,
                 opencode/agents/reports/keycloak-01.md,
                 opencode/agents/reports/k3s-kairos-01.md (full files).

Answer these:    Produce the packet. Preserve: every version pin, every CRD size
                 measurement, the exact apiserver flags, the exact NodeOp/AppProject
                 mechanism, the "no oidc-ca-file needed" finding, the realm/client/RBAC
                 shape, and every place a report flagged uncertainty or something
                 unverified. Drop prose justification/rationale — keep only decisions,
                 numbers, and flagged risks/unknowns.

Output contract: A single markdown document, at most 40 lines, under headings:
                 "Decided", "Numbers", "Flagged/unverified", "Node-change mechanism".
                 Write it to opencode/agents/packets/keycloak-design-01.md.

Budget:          400 words.

Out of scope:    Do not add opinions, do not resolve the flagged unknowns, do not
                 design anything new.
