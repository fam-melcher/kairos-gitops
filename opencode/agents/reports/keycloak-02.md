# keycloak-02 — cluster-admins group-assignment boundary (fix for security-01 #2)

## 1. Exact fields, under `KeycloakRealmImport.spec.realm`

Confirmed via `keycloak.org/operator/realm-import`: the CR is
`apiVersion: k8s.keycloak.org/v2beta1`, `kind: KeycloakRealmImport`, and
`spec.realm` accepts a **full `RealmRepresentation`** (the same object Keycloak's
own export produces). All fields below live under that `spec.realm:` key:

```yaml
apiVersion: k8s.keycloak.org/v2beta1
kind: KeycloakRealmImport
metadata:
  name: kairos-realm
spec:
  keycloakCRName: keycloak      # matches keycloak-01's Keycloak CR name
  realm:
    realm: kairos
    enabled: true
    registrationAllowed: false          # closes self-registration
    registrationEmailAsUsername: false  # inert once above is false; set for defense-in-depth
    groups:
      - name: cluster-admins
      - name: cluster-viewers
    # No top-level `defaultGroups: [...]` key present at all — that field
    # (RealmRepresentation.defaultGroups, an array of group *paths*, e.g.
    # ["/some-non-privileged-group"]) is Keycloak's mechanism for
    # auto-enrolling every new user into listed groups. Omitting it entirely
    # (or, if some default groups are wanted for other purposes, ensuring the
    # array does NOT contain "/cluster-admins" or "/cluster-viewers") is what
    # keeps the privileged groups admin-console-assigned only.
```

**Confidence: RealmRepresentation.registrationAllowed and .defaultGroups
field names — inferred from long-standing, stable Keycloak admin/export JSON
schema and admin-console semantics** (the interactive Admin REST API doc page
I fetched renders via JS and did not expose per-field descriptions in text
mode, so I could not pull the field description string verbatim this round —
only the wrapper CR shape (`spec.realm` = full RealmRepresentation) is
directly verified against upstream operator docs). These two field names
have been stable across many Keycloak major versions and are the same ones
`keycloak-01`'s own realm-export research path would produce; still worth a
verifier's `kubectl get keycloakrealmimport -o yaml` byte-for-byte check
(§4 below) rather than trusting this citation alone.

## 2. How `cluster-admins` membership is actually granted

Per-user group membership (`UserRepresentation.groups: [...]`) is set either
(a) inline in this same `spec.realm.users[]` import list, or (b) after import,
by an admin using the Admin Console's Users → *user* → Groups tab, or the
Admin REST API (`PUT /admin/realms/{realm}/users/{id}/groups/{groupId}`) —
both require realm-admin credentials, not end-user self-service. **There is
no self-service group-join UI in stock Keycloak** (no "join group" flow exists
in the standard user account console); the only way this could accidentally
become self-service is via:

- **`registrationAllowed: true`** (already set `false` above) combined with
  a non-empty `defaultGroups` containing the privileged path — closed by
  omitting/excluding those paths from `defaultGroups`.
- A custom **Group Membership** required-action or self-service theme
  override — not part of this design; no such customization is proposed, so
  nothing to set.
- `GroupRepresentation`-level **fine-grained admin permissions**
  (`ManagementPermissionReference`, exposed via `/groups/{id}/management/permissions`)
  could in theory grant a non-admin role manage-membership rights on
  `cluster-admins` — this is an opt-in feature (fine-grained admin
  permissions), off by default, and not enabled anywhere in this design; no
  field needs to be set since the default (`enabled: false`/absent) is
  already safe. Flag for the verifier to grep the rendered import for any
  `"permissions"` or `"authorization"` sub-block under the `cluster-admins`/
  `cluster-viewers` group entries — none should exist.

## 3. New-file status

**Confirmed: this is a NEW file.** I searched this repo (`find` across
`/Users/michael/dev/kairos-gitops` for `*realmimport*`/`*keycloak-config*`) and
nothing under `tree/` currently ships any `KeycloakRealmImport`,
`Keycloak`, or realm content — keycloak-01's report was research/design only,
no manifest exists yet. The orchestrator should route this as a **G2 new-file
task** under the planned `keycloak-config` Application, not a patch to an
existing resource.

## 4. Verification method (not prose review)

Post-render, a verifier must fetch the actual rendered
`KeycloakRealmImport` YAML (`kustomize build` output, or
`kubectl get keycloakrealmimport <name> -n <ns> -o yaml` once applied) and
assert programmatically (e.g. `yq`):
1. `.spec.realm.registrationAllowed == false`.
2. `.spec.realm.defaultGroups` is either absent, or (if present for other
   purposes) does not contain `"/cluster-admins"` or `"/cluster-viewers"`.
3. No `management`/`permissions`/fine-grained-authorization block exists under
   either group's entry in `.spec.realm.groups[]`.
4. No `users[]` entry in the import pre-seeds `cluster-admins`/
   `cluster-viewers` membership other than the intended bootstrap admin
   account(s), reviewed by name.

This gives a byte-level, non-prose check the verifier agent can run against
the rendered manifest rather than trusting the design narrative.

---
DONE — all four questions answered directly; two points marked
inferred-not-directly-fetched (exact `RealmRepresentation.registrationAllowed`/
`defaultGroups` field descriptions, since the Admin REST API doc page renders
via client-side JS and did not yield per-field text on fetch) but both are
long-stable, well-known Keycloak fields and match keycloak-01's own basis;
verifier should confirm the rendered YAML directly per §4 either way.
