# Runbook — monitoring

Why monitoring looks the way it does: ADR 0032. This page is the operational
part: what has to exist outside git.

## Before the first sync

One Secret in the namespace `monitoring`, created by hand. The namespace comes
from `monitoring-config`; create it first if it does not exist yet
(`kubectl create namespace monitoring`; Argo CD adopts it later).

Run the command on a machine with `kubectl` access to the cluster. The
generated password is never printed; keep a copy where the cluster's other
hand-made secrets are kept.

### `grafana-admin`

The local administrator of Grafana, the break-glass login at
`https://grafana.k8s-prod.home.fam-melcher.net/login?disableAutoLogin=true`.
Anonymous access is off, and normal logins go through Keycloak (below).

The password is generated and piped straight into the Secret, so it never
appears in a variable, a file, the shell history or the process list. `create`
rather than `apply`, because `apply` would copy it into the
`last-applied-configuration` annotation.

```sh
openssl rand -hex 24 \
  | jq -R '{apiVersion: "v1", kind: "Secret",
            metadata: {name: "grafana-admin", namespace: "monitoring"},
            stringData: {"admin-user": "admin", "admin-password": .}}' \
  | kubectl create -f -
```

### Keycloak client `grafana`

In the Admin Console, realm `fam-melcher`. Do this before the first login; the
secret is only needed once Grafana starts.

1. Clients, Create client: type OpenID Connect, client ID `grafana`. Client
   authentication on, standard flow only.
2. Valid redirect URI
   `https://grafana.k8s-prod.home.fam-melcher.net/login/generic_oauth`, web
   origin the same host. Advanced, Proof Key for Code Exchange method `S256`.
3. Client roles of `grafana`: `admin`, `editor`, `viewer`.
4. Client scopes, `grafana-dedicated`, Add mapper, By configuration, User Client
   Role: client ID `grafana`, token claim name `resource_access.grafana.roles`,
   multivalued on, add to ID token and userinfo. No other mapper for roles or
   groups.
5. Groups `grafana-admins`, `grafana-editors`, `grafana-viewers`. In each
   group, Role mapping, assign the client role of the same name from `grafana`.
   Put users into the groups. Check that no realm default role, composite role
   or parent group grants a `grafana` client role, otherwise users get Grafana
   access without being in one of the three groups.

### `grafana-oidc`

The secret of the client above, piped from the Keycloak admin API straight
into the Secret (same rules as `grafana-admin`). `<admin token header>` stands
for a pipe that prints `Authorization: Bearer <token>` for a realm admin.

```sh
<admin token header> \
  | curl -sf -H @- "https://keycloak.k8s-prod.home.fam-melcher.net/admin/realms/fam-melcher/clients/<client uuid>/client-secret" \
  | jq '{apiVersion: "v1", kind: "Secret",
         metadata: {name: "grafana-oidc", namespace: "monitoring"},
         stringData: {"client-secret": .value}}' \
  | kubectl create -f -
```

Users without one of the three roles are refused at login; the local admin
still works.

## Checks after a change

- `kubectl -n monitoring get pods`: all Running.
- Grafana at `https://grafana.k8s-prod.home.fam-melcher.net` shows the
  dashboard "Übersicht".
- Prometheus targets: no unexpected `down`. The `kube-apiserver` probe verifies
  the API server certificate against the cluster CA from `kube-root-ca.crt`.

## Coverage

Covered: nodes, workloads, PVCs, endpoints and TLS expiry (phase 1), plus
Argo CD, CloudNativePG (harbor, keycloak and the operator) and the external
Ceph cluster (mgr prometheus module on the monitor host, port 9283).

Ingress-side policies for the metrics ports in argocd, harbor, keycloak and
cnpg-system are not part of this change. They come with the default-deny
enforcement of ADR 0029. Only the Prometheus egress to the Ceph mgr is
allowed explicitly.

Phase 2, not covered yet:

- Component ServiceMonitors and their metrics-port policies: Cilium and
  Hubble, cert-manager, Harbor, kube-vip, MetalLB, Envoy Gateway.
- etcd metrics (needs a k3s flag).
- NodeOp rules.
- CoreDNS.

Until phase 2 lists the metrics ports, Prometheus egress to all pods and
blackbox egress to `world` on 443 are deliberately broad.
