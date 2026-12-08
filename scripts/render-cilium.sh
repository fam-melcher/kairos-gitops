#!/bin/sh
# Renders the Cilium manifests from exactly the chart version and values the
# Argo CD application uses. Needs kustomize, yq (mikefarah), helm, and the
# repo `cilium` (https://helm.cilium.io). Usage: scripts/render-cilium.sh [cluster] > cilium.yaml
set -eu
cluster="${1:-k8s-prod}"
root="$(cd "$(dirname "$0")/.." && pwd)"
app="$(kustomize build "$root/clusters/$cluster/apps/cilium" | yq 'select(.kind == "Application")')"
values="$(mktemp)"
trap 'rm -f "$values"' EXIT
printf '%s\n' "$app" | yq '.spec.source.helm.values' > "$values"
helm template cilium cilium/cilium \
  --version "$(printf '%s\n' "$app" | yq '.spec.source.targetRevision')" \
  --namespace kube-system -f "$values"
