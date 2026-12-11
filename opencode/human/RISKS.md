# Risks

Accepted security findings from `opencode/agents/findings/security-01.md`
(source: `opencode/agents/reports/security-01.md`, closure review
`opencode/agents/reports/security-02.md`). The two BLOCKER findings were
fixed in the design (see DESIGN.md §2 and §3) and are not listed here as
accepted risk — they are closed. Everything below is a WARNING-level finding
explicitly **accepted rather than fixed**, per G7.

## 1. Public-client redirect-URI matcher unverified (WARNING)

**Risk**: the `kubectl` public client's two loopback redirect URIs plus S256
PKCE are the correct shape for a CLI OIDC flow, but Keycloak 26.7.4's exact
URI-matching behavior (exact match vs. wildcard/port-range) was not verified
against the pinned release. If the rendered client permits a wildcard or
port-range match, a malicious local process could capture an authorization
code; PKCE reduces this to a denial-of-service at worst, but should not be
relied on against an unverified matcher.

**Accepted because**: this is a pre-rollout, one-time check, not a structural
design flaw. **Compensating step**: the implementer/verifier must confirm the
rendered/imported client accepts only the two literal scheme/host/port/path
URIs, with no wildcard or port-range setting, before OIDC is enabled in
production. Treat this as a release gate, not a merge blocker for the design.

## 2. Keycloak admin console shares the user-facing LAN hostname (WARNING)

**Risk**: the admin console (which manages `k8s-admins`/`k8s-users`
membership) is reachable at the same LAN-wide hostname as the ordinary user
login endpoint. Anyone on the LAN can reach both; a password-spray or
Keycloak-vulnerability attack against the account plane could compromise an
admin account and grant itself `cluster-admin` via group membership.

**Accepted because**: the natural compensating control (NetworkPolicy
restricting console access) is explicitly out of scope for this whole
project, and there is no second reviewer to enforce any manual restriction
(this repo's stated operating reality). No isolation mechanism is designed.

**Residual mitigation actually in place**: BLOCKER #2's fix (DESIGN.md §3)
means at least self-registration and default-group assignment cannot grant
`k8s-admins`; an attacker still needs to compromise an existing admin
account specifically, not merely register one.

## 3. Hand-applied bootstrap/DB Secret lifecycle is unspecified beyond initial apply (WARNING)

**Risk**: whoever holds `get`/`list` privilege on Secrets in the `keycloak`
namespace can read the bootstrap admin credential, log into Keycloak, and
assign themselves `k8s-admins`; CNPG DB credentials similarly enable data
theft or availability loss if exposed. This repo's hand-applied-Secret pattern
(no secret-management tooling) is an accepted precedent (Ceph key, Cloudflare
token), not itself a new risk — but this design does not specify rotation or
retirement of the bootstrap credential once a real admin exists.

**Accepted because**: no secret-management tooling exists or is being added
(explicit project constraint) and there is no second reviewer to enforce a
rotation policy as a control.

**Compensating step recorded**: DESIGN.md §4's checklist requires the
bootstrap admin credential be retired (or at minimum, its use discontinued in
favor of a personal admin account) once the realm is confirmed working — a
manual runbook step, not an automated control.

## 4. Keycloak Operator / CNPG operator RBAC and webhook privileges unaudited (WARNING)

**Risk**: neither operator's actual rendered `ClusterRole` verbs nor webhook
`failurePolicy` were audited in this design round (only CRD byte sizes were
measured, to decide `ServerSideApply`). If either operator's controller can
write arbitrary Secrets, RBAC, or admission configuration, a compromised
operator Pod could self-escalate or tamper with the cluster's identity plane.
The narrow `keycloak-operator` AppProject (DESIGN.md §1.1) cannot be trusted
as a privilege boundary until this is measured.

**Accepted because**: this does not block *selecting* this architecture; it
blocks *applying* it. Not a design flaw to fix now.

**Compensating step recorded**: DESIGN.md §7 checklist item 4 — the
implementer/verifier must audit the pinned rendered manifests (`kustomize
build` output) and webhook `failurePolicy` before merge, and confirm the
measured permissions are compatible with the declared `AppProject` scope.
This is a VERIFY.md gate, not merely a note.

## 5. Node CA trust store — RESOLVED, confirmed present

**Original risk**: the design assumed no `--oidc-ca-file` is needed because a
maintained Kairos image should already trust Let's Encrypt's public ISRG
roots — unverified against the actual node image at design time. If wrong,
the first node's apiserver would reject all OIDC tokens after its reboot, and
rolling the same configuration to the remaining two nodes would have
produced a cluster-wide human-login outage.

**Resolved**: confirmed directly on `node-cf1b52c0` before the first
`NodeOp` rollout —
```
openssl crl2pkcs7 -nocrl -certfile /etc/ssl/certs/ca-certificates.crt | openssl pkcs7 -print_certs -noout | grep 'ISRG Root'
```
returned both `ISRG Root X1` and `ISRG Root X2`. No `--oidc-ca-file` needed;
this is no longer an open risk, just recorded here for the historical
reasoning.


</content>
