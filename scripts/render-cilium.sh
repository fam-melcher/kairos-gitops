#!/bin/bash
# Renders the Cilium manifests from exactly the chart repository, version and
# values the Argo CD application uses. Needs kustomize, yq (mikefarah) and helm.
# Usage: scripts/render-cilium.sh [cluster] > cilium.yaml
set -euo pipefail
cluster="${1:-k8s-prod}"
root="$(cd "$(dirname "$0")/.." && pwd)"
app="$(kustomize build "$root/clusters/$cluster/apps/cilium" | yq -e 'select(.kind == "Application")')"
values="$(mktemp)"
trap 'rm -f "$values"' EXIT
printf '%s\n' "$app" | yq -e '.spec.source.helm.values' > "$values"
helm template cilium cilium \
  --repo "$(printf '%s\n' "$app" | yq -e '.spec.source.repoURL')" \
  --version "$(printf '%s\n' "$app" | yq -e '.spec.source.targetRevision')" \
  --namespace kube-system -f "$values"
