#!/usr/bin/env bash
# Prove same_namespace_policy_check.py still detects, before trusting it on a
# pull request. Each case copies the real clusters/ and base/ into a temp tree,
# breaks one thing and asserts the exit code the check must return. The trees
# live only inside the mktemp directory the trap deletes.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
check="${here}/same_namespace_policy_check.py"
repo="$(cd "${here}/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

failures=0
cases=0
# Every case below must run. A case deleted or commented out would otherwise
# lower the bar in silence, which is the failure mode this script exists for.
expected_cases=12

fresh() {
  rm -rf "${work}/tree"
  mkdir -p "${work}/tree"
  cp -R "${repo}/clusters" "${repo}/base" "${work}/tree/"
  allow="${work}/tree/clusters/k8s-prod/apps/cluster-network-allow/resources"
  deny="${work}/tree/clusters/k8s-prod/apps/cluster-network-policy/resources/default-deny.yaml"
}

expect() {
  # $1 = expected exit code, $2 = description, $3 = optional substring the
  # output must contain, so a case cannot pass for a different reason
  local got=0
  python3 "${check}" --root "${work}/tree" >"${work}/out" 2>&1 || got=$?
  cases=$((cases + 1))
  if [ "${got}" -ne "$1" ]; then
    echo "selftest FAIL: $2 (want exit $1, got ${got})"
    sed 's/^/    /' "${work}/out"
    failures=$((failures + 1))
  elif [ -n "${3:-}" ] && ! grep -qF -- "$3" "${work}/out"; then
    echo "selftest FAIL: $2 (output lacks '$3')"
    sed 's/^/    /' "${work}/out"
    failures=$((failures + 1))
  else
    echo "selftest ok: $2"
  fi
}

# Removes the allow-same-namespace document from one namespace's file.
drop_same_namespace() {
  python3 - "$1" <<'PY'
import sys
path = sys.argv[1]
docs = open(path).read().split("\n---\n")
kept = [d for d in docs if "name: allow-same-namespace" not in d]
open(path, "w").write("\n---\n".join(kept))
PY
}

fresh;                                                  expect 0 "the repository's own policies pass"
fresh; drop_same_namespace "${allow}/harbor.yaml"
                                                        expect 1 "a namespace without the policy fails" "namespace harbor has no NetworkPolicy"
fresh; python3 - "${allow}/keycloak.yaml" <<'PY'
import sys
path = sys.argv[1]
text = open(path).read()
head, sep, rest = text.partition("\n---\n")
head = head.replace("        - podSelector: {}", "        - namespaceSelector: {}", 1)
open(path, "w").write(head + sep + rest)
PY
                                                        expect 1 "a policy with other content fails" "differs from the content fixed in ADR 0033"
# A second copy from another application: Argo CD would apply both.
fresh; harbor_config="${work}/tree/clusters/k8s-prod/apps/harbor-config/resources"
       sed -n '/^# Pods may talk/,/^---$/p' "${allow}/harbor.yaml" | sed '$d' > "${harbor_config}/allow-copy.yaml"
       echo "  - allow-copy.yaml" >> "${harbor_config}/kustomization.yaml"
                                                        expect 1 "a duplicate policy fails" "allow-same-namespace 2 times"
fresh; sed -n '/^# Pods may talk/,/^---$/p' "${allow}/argocd.yaml" | sed '$d' | sed 's/namespace: argocd/namespace: kube-system/' > "${allow}/selftest-excluded-ns.yaml"
       echo "  - selftest-excluded-ns.yaml" >> "${allow}/kustomization.yaml"
                                                        expect 1 "a policy in an excluded namespace fails" "namespace kube-system is excluded"
fresh; cat > "${work}/tree/clusters/k8s-prod/apps/cluster-network-allow/resources/../../../new-ns.yaml" <<'EOF'
apiVersion: v1
kind: Namespace
metadata:
  name: product-new
EOF
       echo "  - new-ns.yaml" >> "${work}/tree/clusters/k8s-prod/kustomization.yaml"
                                                        expect 1 "a new namespace without the policy fails" "namespace product-new has no NetworkPolicy"
fresh; cat > "${work}/tree/clusters/k8s-prod/helm-only.yaml" <<'EOF'
apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: helm-only
  namespace: argocd
spec:
  project: cluster-network-allow
  source:
    repoURL: https://charts.example.invalid
    chart: helm-only
    targetRevision: 1.0.0
  destination:
    server: https://kubernetes.default.svc
    namespace: product-helm-only
EOF
       echo "  - helm-only.yaml" >> "${work}/tree/clusters/k8s-prod/kustomization.yaml"
                                                        expect 1 "a namespace known only from an Application destination fails" "namespace product-helm-only has no NetworkPolicy"
fresh; sed -i.bak 's/          - operator-system/          - operator-system\n          - monitoring/' "${deny}"
                                                        expect 1 "the exclusions come from default-deny itself" "namespace monitoring is excluded"
fresh; rm "${deny}"; sed -i.bak '/default-deny.yaml/d' "$(dirname "${deny}")/kustomization.yaml"
       python3 - "$(dirname "${deny}")/kustomization.yaml" <<'PY'
import sys
path = sys.argv[1]
text = open(path).read().replace("resources:\n", "resources: []\n")
open(path, "w").write(text)
PY
                                                        expect 1 "a cluster without default-deny fails" "k8s-prod: no default-deny policy found; ADR 0029 expects one per cluster"
project="${work}/tree/base/cluster-network-allow/appproject.yaml"
fresh; sed -i.bak 's/      namespace: argocd$/      namespace: "*"/' "${project}"; sed -i.bak '/^    namespace: argocd$/d' "${work}/tree/base/cluster-network-allow/application.yaml"
                                                        expect 1 "an Application without a destination namespace in a wildcard project fails" "allows namespaced destinations"
fresh; sed -i.bak 's/^  project: cluster-network-allow$/  project: no-such-project/' "${work}/tree/base/cluster-network-allow/application.yaml"; sed -i.bak '/^    namespace: argocd$/d' "${work}/tree/base/cluster-network-allow/application.yaml"
                                                        expect 1 "an Application in an unknown project fails" "is not rendered in this cluster"
fresh; rm "${work}/tree/clusters/k8s-prod/apps/cluster-network-allow/resources/default.yaml"; sed -i.bak '/default.yaml/d' "${allow}/kustomization.yaml"
                                                        expect 1 "the default namespace needs the policy" "namespace default has no NetworkPolicy"

echo "same-namespace-policy-check self-test: ${cases} case(s) run, ${failures} wrong"
if [ "${cases}" -ne "${expected_cases}" ]; then
  echo "expected ${expected_cases} case(s), ran ${cases}"
  exit 1
fi
[ "${failures}" -eq 0 ]
