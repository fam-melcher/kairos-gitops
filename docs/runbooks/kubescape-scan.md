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

## Rules for the exception file

- Every exception needs a row in the table above, with its reason.
- Use the action `disable`. It counts the resource as passed.
- Do not use `alertOnly`. It only marks the finding and keeps it counted as
  failed.
- Never except a pod-network workload. It gets a real allow-list instead
  (ADR 0033).
