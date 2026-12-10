#!/usr/bin/env bash
# Prove install_extract_check.py still detects, before trusting it on a pull
# request. Each case copies the real prod node-ops into a temp tree, breaks one
# thing and asserts the exit code the check must return. The trees live only
# inside the mktemp directory the trap deletes.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
check="${here}/install_extract_check.py"
repo="$(cd "${here}/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

failures=0
cases=0
# Every case below must run. A case deleted or commented out would otherwise
# lower the bar in silence, which is the failure mode this script exists for.
expected_cases=7

fresh() {
  rm -rf "${work}/tree"
  mkdir -p "${work}/tree/clusters/k8s-prod"
  cp -R "${repo}/clusters/k8s-prod/node-ops" "${work}/tree/clusters/k8s-prod/node-ops"
  nodeops="${work}/tree/clusters/k8s-prod/node-ops"
}

expect() {
  # $1 = expected exit code, $2 = description
  local got=0
  python3 "${check}" --root "${work}/tree" >"${work}/out" 2>&1 || got=$?
  cases=$((cases + 1))
  if [ "${got}" -eq "$1" ]; then
    echo "selftest ok: $2"
  else
    echo "selftest FAIL: $2 (want exit $1, got ${got})"
    sed 's/^/    /' "${work}/out"
    failures=$((failures + 1))
  fi
}

fresh;                                                  expect 0 "the repository's own lists pass"
fresh; rm "${nodeops}/install-extract.list";           expect 1 "a cluster without a list fails"
fresh; sed -i.bak '/BOOTSTRAP_SCHEMA_VERSION/d' "${nodeops}/install-extract.list"
                                                        expect 1 "a list without the schema header fails"
fresh; echo "not-in-resources.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry that is no file fails"
fresh; cp "${nodeops}/k3s-cilium.yaml" "${nodeops}/draft.yaml"; echo "draft.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry missing from resources fails"
fresh; echo "k3s-cilium.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "a duplicate entry fails"
fresh; echo "../k3s-cilium.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry with a path fails"

if [ "${cases}" -ne "${expected_cases}" ]; then
  echo "selftest FAIL: ran ${cases} case(s), expected ${expected_cases}"
  exit 1
fi
if [ "${failures}" -ne 0 ]; then
  echo "install-extract-check self-test: ${failures} case(s) wrong"
  exit 1
fi
echo "install-extract-check self-test: all ${cases} cases correct"
