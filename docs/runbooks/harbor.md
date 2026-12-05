# Runbook — Harbor

Why Harbor looks the way it does: ADR 0024. This page is the operational part:
what has to exist outside git, and the few manual operations.

## Before the first sync

Three Secrets in the namespace `harbor`, created by hand. The namespace comes
from `harbor-config`; create it first if it does not exist yet
(`kubectl create namespace harbor`; Argo CD adopts it later).

Run the commands on a machine with `kubectl` access to the cluster. Generated
values are never printed; keep a copy where the cluster's other hand-made
secrets are kept. **Losing `secretKey` makes the credentials Harbor stores in its
database unreadable.**

### `harbor-admin`

The local administrator's password, the fallback login when the identity
provider is down. No whitespace.

```sh
kubectl -n harbor create secret generic harbor-admin \
  --from-literal=HARBOR_ADMIN_PASSWORD="$(openssl rand -hex 24)"
```

### `harbor-oidc`

The secret of the identity provider's `harbor` client (below).

```sh
kubectl -n harbor create secret generic harbor-oidc \
  --from-literal=client-secret='<client secret>'
```

### `harbor-keys`

The keys the chart would otherwise regenerate on every render. `secretKey` must
be exactly 16 characters, `CSRF_KEY` exactly 32. `REGISTRY_HTPASSWD` is the bcrypt
entry for `REGISTRY_PASSWD` and the fixed user `harbor_registry_user`. `tls.*` is a
self-signed key pair that signs registry tokens; nothing else trusts it.

```sh
dir=$(mktemp -d) && cd "$dir"
openssl req -x509 -newkey rsa:4096 -nodes -days 3650 \
  -subj "/CN=harbor-token-service" -keyout tls.key -out tls.crt 2>/dev/null
# Harbor only reads the key in the traditional RSA format, not PKCS#8.
openssl rsa -in tls.key -traditional -out tls.key 2>/dev/null
regpw=$(openssl rand -hex 16)
kubectl -n harbor create secret generic harbor-keys \
  --from-literal=secret="$(openssl rand -hex 16)" \
  --from-literal=secretKey="$(openssl rand -hex 8)" \
  --from-literal=CSRF_KEY="$(openssl rand -hex 16)" \
  --from-literal=JOBSERVICE_SECRET="$(openssl rand -hex 16)" \
  --from-literal=REGISTRY_HTTP_SECRET="$(openssl rand -hex 16)" \
  --from-literal=REGISTRY_PASSWD="$regpw" \
  --from-literal=REGISTRY_HTPASSWD="$(htpasswd -nbBC 10 harbor_registry_user "$regpw")" \
  --from-file=tls.key --from-file=tls.crt
unset regpw; cd - >/dev/null; rm -rf "$dir"
```

(`openssl rand -hex 8` gives 16 characters, `-hex 16` gives 32.)

## Identity-provider client

A confidential OIDC client `harbor` in the realm, created through the admin API
(it is not in git, ADR 0023):

- Redirect URI `https://harbor.k8s-prod.home.fam-melcher.net/c/oidc/callback`.
- Harbor requests the scopes `openid profile email`. The realm has no `groups`
  scope, and Keycloak rejects unknown scopes; the client's own mapper adds the
  claim.
- A group-membership mapper that writes the claim `groups` with plain group
  names, **without** the leading `/` (Harbor compares names literally).
- Members of `harbor-admins` become Harbor administrators. Everyone else who logs
  in is onboarded without rights.

## Growing the registry volume

Nothing grows by itself. Raise `persistence.persistentVolumeClaim.registry.size`
in `base/harbor/application.yaml` and merge. ceph-csi expands the volume online;
if the registry still reports the old size, restart its pod.

## Checks after a change

- Harbor → Interrogation Services → Scanners: `grype` is healthy and the default,
  and its database date is less than a day old.
- Interrogation Services → Vulnerability: Scan-all is scheduled.
- The `harbor-config` job of the last sync succeeded
  (`kubectl -n harbor get jobs`; the hook deletes it on success, so its absence
  after a sync is fine).
