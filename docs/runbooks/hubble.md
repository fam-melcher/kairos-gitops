# Runbook — Hubble UI

The Hubble UI is published through the Gateway by the `cilium-config` app
(ADR 0028). Envoy Gateway handles the login: OIDC against the Keycloak client
`hubble-ui`, then an authorization rule that allows only members of the group
`/k8s-admins`. Everyone else gets a 403.

## Outside git

- The Keycloak client `hubble-ui`: confidential, standard flow, PKCE S256, redirect URI
  `<UI URL>/oauth2/callback`, and a group-membership mapper `groups` (full
  path, in the ID token).
- The Secret `hubble-ui-oidc` in `kube-system`, key `client-secret`, created by
  hand from the client's secret:

```sh
kubectl -n kube-system create secret generic hubble-ui-oidc \
  --from-literal=client-secret='<client secret>'
```

## Rotate the client secret

Regenerate the secret in Keycloak, then replace the Secret:

```sh
kubectl -n kube-system create secret generic hubble-ui-oidc \
  --from-literal=client-secret='<new client secret>' \
  --dry-run=client -o yaml | kubectl apply -f -
```

Envoy Gateway picks the change up on its own. Existing sessions end.
