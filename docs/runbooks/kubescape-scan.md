# Runbook — Kubescape posture scan

A full posture scan of the prod cluster. Results stay local under `tmp/`,
which git excludes, and each run is compared with the previous one.

## Run the scan

Replace `<date>` with the day of the run, for example `2026-12-20`:

```sh
kubescape scan framework allcontrols,nsa,mitre,cis-v1.12.0 \
  --kube-context k8s-prod --keep-local \
  --exceptions docs/security/kubescape-exceptions.json \
  --format json --output tmp/session-<date>/ks/scan-<date>.json
```

For the readable report, use the same command with `--format html` and an
`.html` output file:

```sh
kubescape scan framework allcontrols,nsa,mitre,cis-v1.12.0 \
  --kube-context k8s-prod --keep-local \
  --exceptions docs/security/kubescape-exceptions.json \
  --format html --output tmp/session-<date>/ks/scan-<date>.html
```

Compare the new JSON with the previous run's JSON under `tmp/`.

Kubescape does not see Cilium policies. It only counts standard
NetworkPolicies.

## Accepted findings

The exception file `docs/security/kubescape-exceptions.json` removes these
resources from the count.

| Control | Resources (namespace `kube-system`) | Reason |
|---------|------------------------------------|--------|
| C-0260 Missing network policy | DaemonSets `cilium`, `cilium-envoy`, `kube-vip`; Deployment `cilium-operator` | They run with `hostNetwork`. NetworkPolicies do not apply to host-network pods, so a policy would hide the finding without protecting anything. They stay outside the Cilium default deny (ADR 0029, ADR 0033). |
| C-0193, C-0202 Pod Security admission | Namespaces `kube-system`, `operator-system` | Exempted in the AdmissionConfiguration, so they carry no label (ADR 0025). |
| C-0193, C-0202 Pod Security admission | Namespaces `kairos-system`, `ceph-csi-operator-system`, `ceph-csi-rbd`, `metallb-system`, `node-exporter` | Labelled `privileged` on purpose: upgrades, the RBD node plugin, the MetalLB speaker and node-exporter need host access (ADR 0025). |
| C-0193, C-0202 Pod Security admission | Namespace `cilium-secrets` | Created by the Cilium chart, holds only Secrets and runs no pods. The cluster default `restricted` applies. |
| C-0012 Applications credentials in configuration files | ConfigMaps `harbor-core` and `harbor-jobservice-env` (namespace `harbor`); ConfigMap `cilium-config` (namespace `kube-system`); Deployment `keycloak-operator` (namespace `keycloak`); Deployment `controller` (namespace `metallb-system`) | The scanner matches names, not values: `REGISTRY_CREDENTIAL_USERNAME` (a user name) and `TOKEN_SERVICE_URL` in the Harbor ConfigMaps, `hubble-tls-key-file` and `policy-secrets-*` settings in `cilium-config`, `KEYCLOAK`-named image and namespace variables in `keycloak-operator`, `METALLB_ML_SECRET_NAME` (a Secret's name) in the MetalLB controller. No credential is stored in them (checked 2026-12-20). |
| C-0262 Anonymous access enabled | ClusterRoleBinding `system:public-info-viewer` | Kubernetes default: version and health URLs only. Guarded by the ValidatingAdmissionPolicies `restrict-anonymous-rbac-bindings` and `restrict-anonymous-rbac-role` (ADR 0034). |
| C-0211 Apply security context | Entry `security-context-c0211`: every workload, one namespace, kind and name each; namespace `kairos-system` as a whole; ARC listener and runner pods by name pattern | Two of its rules (`set-seLinuxOptions`, `set-fsgroupchangepolicy-value`) fail whatever we harden: SELinux is off, and `seLinuxOptions: {}` would pass without doing anything. We do not game it (ADR 0035). |
| C-0013 Non-root containers | Entry `accepted-gaps-c0013`: argocd, metallb, `harbor-pull-test`, Harbor, Keycloak, realm import Job, ARC runner pods; namespace `kairos-system` as a whole | Accepted gaps with a reason each (ADR 0035). Separate from C-0017 so one gap never hides a regression in the other. |
| C-0017 Immutable container filesystem | Entry `accepted-gaps-c0017`: Harbor, Keycloak, realm import Job, ARC runner pods; namespace `kairos-system` as a whole | Accepted gaps with a reason each (ADR 0035). Hardened workloads never go into these two entries. |

C-0013 and C-0017 are the guard for security context. A new or regressed
workload shows up there, because only the listed gaps are excepted.

With exceptions applied, C-0211 failed must be 0. Any failure is a new or
renamed workload.

## Checks the exceptions cannot do

An exception hides a resource from the count, so it cannot notice a second
anonymous binding or a role that grew. After each scan, run these. Both must
print nothing:

```sh
# Any binding to anonymous users other than the accepted one
kubectl get clusterrolebindings,rolebindings -A -o json | jq -r '.items[]
  | select(any(.subjects[]?; .name == "system:anonymous" or .name == "system:unauthenticated"))
  | select(.metadata.name != "system:public-info-viewer")
  | "\(.kind) \(.metadata.namespace // "-")/\(.metadata.name)"'
# The accepted role grows beyond version and health
kubectl get clusterrole system:public-info-viewer -o json | jq -c '.rules
  | select(. != [{"nonResourceURLs":["/healthz","/livez","/readyz","/version","/version/"],"verbs":["get"]}])'
```

Any output is a real finding, whatever the exception file says.

## Rules for the exception file

- Every exception needs a row in the table above, with its reason.
- Use the action `disable`. It counts the resource as passed.
- Do not use `alertOnly`. It only marks the finding and keeps it counted as
  failed.
- Never except a pod-network workload. It gets a real allow-list instead
  (ADR 0033).
