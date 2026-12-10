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
expected_cases=17

fresh() {
  rm -rf "${work}/tree"
  mkdir -p "${work}/tree/clusters/k8s-prod"
  cp -R "${repo}/clusters/k8s-prod/node-ops" "${work}/tree/clusters/k8s-prod/node-ops"
  nodeops="${work}/tree/clusters/k8s-prod/node-ops"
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

fresh;                                                  expect 0 "the repository's own lists pass"
fresh; rm "${nodeops}/install-extract.list";           expect 1 "a cluster without a list fails" "install-extract.list: missing"
fresh; sed -i.bak '/BOOTSTRAP_SCHEMA_VERSION/d' "${nodeops}/install-extract.list"
                                                        expect 1 "a list without the schema header fails" "exactly one"
fresh; echo "# BOOTSTRAP_SCHEMA_VERSION=1" >> "${nodeops}/install-extract.list"
                                                        expect 1 "a list with two schema headers fails" "exactly one"
fresh; echo "not-in-resources.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry that is no file fails" "is not a file"
fresh; cp "${nodeops}/k3s-cilium.yaml" "${nodeops}/draft.yaml"; echo "draft.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry missing from resources fails" "is not in"
fresh; echo "k3s-cilium.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "a duplicate entry fails" "listed twice"
fresh; echo "../k3s-cilium.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry with a path fails" "bad entry"
fresh; cp "${nodeops}/k3s-cilium.yaml" "${nodeops}/k3s_cilium.yaml"; echo "k3s_cilium.yaml" >> "${nodeops}/install-extract.list"
                                                        expect 1 "an entry name with an underscore fails" "bad entry"
fresh; zeros="$(printf '0%.0s' $(seq 1 64))"
sed -i.bak "s/^\\( *\\)[0-9a-f]\\{64\\} \\(\\/etc\\/rancher\\/k3s\\/config.yaml.d\\/97-cilium.yaml\\)\$/\\1${zeros} \\2/" "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "a sha256 that does not match the payload fails" "does not match the payload"
fresh; sed -i.bak '/^ *[0-9a-f]\{64\} \/etc\/rancher\/k3s\/config.yaml.d\/97-cilium.yaml$/d' "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "a payload file without a sha256 fails" "preflight has no sha256"
fresh; sed -i.bak "s/97-k3s-cilium.yaml << 'EOF'/97-k3s-cilium.yaml << EOF/" "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "a heredoc off the convention fails" "needs exactly one"
fresh; sed -i.bak "/97-k3s-cilium.yaml << 'EOF'\$/p" "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "two heredoc start lines fail" "needs exactly one"
fresh; sed 's/^  name: k3s-cilium$/  name: k3s-cilium-copy/' "${nodeops}/k3s-cilium.yaml" > "${nodeops}/k3s-cilium-copy.yaml"
echo "k3s-cilium-copy.yaml" >> "${nodeops}/install-extract.list"; echo "  - k3s-cilium-copy.yaml" >> "${nodeops}/kustomization.yaml"
                                                        expect 1 "two NodeOps writing the same /oem file fail" "also written by"
fresh; sed -i.bak '/^ *#cloud-config$/d' "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "a payload without #cloud-config fails" "does not start with #cloud-config"
fresh; sed -i.bak 's/^\( *\)stages:$/\1stages: [/' "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "a payload that does not parse fails" "not valid cloud-config"
fresh; sed -i.bak 's/^\( *\)initramfs:$/\1- initramfs:/' "${nodeops}/k3s-cilium.yaml"
                                                        expect 1 "a payload whose stages is not a mapping fails" "stages must be a mapping"

if [ "${cases}" -ne "${expected_cases}" ]; then
  echo "selftest FAIL: ran ${cases} case(s), expected ${expected_cases}"
  exit 1
fi
if [ "${failures}" -ne 0 ]; then
  echo "install-extract-check self-test: ${failures} case(s) wrong"
  exit 1
fi
echo "install-extract-check self-test: all ${cases} cases correct"
