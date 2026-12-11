# security-02 — closure review

1. CLOSED — The exact-hostname listener is selected ahead of the overlapping wildcard listener; its immutable namespace-name selector prevents a Route from a hostile namespace attaching. A hostile Route can still attach to the wildcard listener, but cannot receive this exact hostname while the exact listener exists.
2. STILL-BLOCKER — `registrationAllowed: false` and no privileged default groups close self-enrollment, but §4.4 accepts privileged imported users by "reviewed by name", which is not enforcement. Path: a compromised Git writer/additional manifest adds any user with `cluster-admins`/`cluster-viewers`; the check has no machine-verifiable allowlist and deploys it. Minimal fix: replace §4.4 with a programmatic assertion that privileged memberships are absent, or equal an explicit, versioned allowlist of bootstrap account identifiers.

NEEDS-INPUT
