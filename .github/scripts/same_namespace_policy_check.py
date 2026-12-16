#!/usr/bin/env python3
"""Every namespace under default deny carries `allow-same-namespace` (ADR 0033).

Default deny (ADR 0029) drops traffic between the pods of one namespace unless
a policy allows it. ADR 0033 makes that allow a fixed rule: each namespace
holds a NetworkPolicy named `allow-same-namespace` with one fixed content. This
check finds, per cluster, the namespaces Argo CD deploys into and fails when
one of them lacks the policy or carries a different content, so a forgotten
policy is a red pull request instead of an outage once enforcement is on.

Per cluster `clusters/<name>/`:

1. Walk the closure Argo CD walks (the same walk as nodeop_reachable.py) and
   collect the namespaces it deploys into: every Application's destination
   namespace, every rendered Namespace object, and the namespace of every
   rendered namespaced object.
2. Read the exclusions from the rendered `default-deny` policy itself, so this
   check and the policy cannot drift. A cluster without `default-deny` has no
   default deny and is skipped.
3. Every remaining namespace, minus the few Kubernetes namespaces that hold no
   workloads, must hold exactly one rendered NetworkPolicy
   `allow-same-namespace` whose spec equals the one in ADR 0033.

Exit 0 on pass, 1 on a violation, 2 on a usage or parse error.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nodeop_reachable as nr  # noqa: E402

POLICY_NAME = "allow-same-namespace"
CANONICAL_SPEC = {
    "podSelector": {},
    "ingress": [{"from": [{"podSelector": {}}]}],
    "egress": [{"to": [{"podSelector": {}}]}],
    "policyTypes": ["Ingress", "Egress"],
}
# Kubernetes' own namespaces that never run pods; cluster-baseline only edits
# their default ServiceAccount (ADR 0025).
NO_WORKLOADS = {"default", "kube-node-lease", "kube-public"}


def walk(tree, cluster, kustomize):
    """Yield (where, document) for everything Argo CD applies for one cluster."""
    queue = [(f"clusters/{cluster}", True)]
    seen = set()
    while queue:
        relative, recurse = queue.pop(0)
        if (relative, recurse) in seen:
            continue
        seen.add((relative, recurse))
        for where, document in nr.render(tree, relative, recurse, kustomize, cluster):
            yield where, document
            if document.get("kind") != "Application" or not str(
                    document.get("apiVersion", "")).startswith(nr.APP_GROUP):
                continue
            for source in nr.sources_of(document):
                if not nr.is_self(source.get("repoURL", "")):
                    continue
                if source.get("ref") and "path" not in source:
                    continue
                path = str(source.get("path", ".")).strip() or "."
                directory = source.get("directory")
                child_recurse = bool(isinstance(directory, dict) and directory.get("recurse"))
                queue.append((os.path.normpath(path), child_recurse))


def excluded_by_default_deny(document):
    """The namespaces a default-deny policy leaves out, from its NotIn clause."""
    selector = (document.get("spec") or {}).get("endpointSelector") or {}
    for expression in selector.get("matchExpressions") or []:
        if (expression.get("key") in ("io.kubernetes.pod.namespace",
                                      "k8s:io.kubernetes.pod.namespace")
                and expression.get("operator") == "NotIn"):
            return set(expression.get("values") or [])
    return set()


def check_cluster(tree, cluster, kustomize):
    problems = []
    namespaces = set()
    deny = None
    policies = {}
    for where, document in walk(tree, cluster, kustomize):
        kind = document.get("kind")
        metadata = document.get("metadata") or {}
        if kind == "Application":
            destination = ((document.get("spec") or {}).get("destination") or {}).get("namespace")
            if destination:
                namespaces.add(destination)
            continue
        if kind == "Namespace":
            namespaces.add(metadata.get("name"))
        elif metadata.get("namespace"):
            namespaces.add(metadata["namespace"])
        if kind == "CiliumClusterwideNetworkPolicy" and metadata.get("name") == "default-deny":
            deny = document
        if kind == "NetworkPolicy" and metadata.get("name") == POLICY_NAME:
            policies.setdefault(metadata.get("namespace"), []).append((where, document))

    if deny is None:
        print(f"{cluster}: no default-deny policy, nothing to check")
        return problems
    exempt = excluded_by_default_deny(deny) | NO_WORKLOADS
    required = sorted(n for n in namespaces if n and n not in exempt)
    for namespace in required:
        found = policies.get(namespace, [])
        if not found:
            problems.append(f"{cluster}: namespace {namespace} has no NetworkPolicy {POLICY_NAME}")
            continue
        if len(found) > 1:
            problems.append(f"{cluster}: namespace {namespace} has {POLICY_NAME} "
                            f"{len(found)} times ({', '.join(w for w, _ in found)})")
        for where, document in found:
            if document.get("spec") != CANONICAL_SPEC:
                problems.append(f"{cluster}: {where}: {POLICY_NAME} in {namespace} differs "
                                f"from the content fixed in ADR 0033")
    for namespace in sorted(set(policies) & exempt):
        problems.append(f"{cluster}: namespace {namespace} is excluded from default deny "
                        f"but has {POLICY_NAME}; a NetworkPolicy would isolate its pods")
    print(f"{cluster}: {len(required)} namespace(s) under default deny, "
          f"{len(problems)} problem(s)")
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".", help="repository checkout to check")
    parser.add_argument("--kustomize", default="kustomize", help="kustomize binary")
    args = parser.parse_args()

    clusters_dir = os.path.join(args.root, "clusters")
    if not os.path.isdir(clusters_dir):
        print(f"ERROR: {clusters_dir} is not a directory", file=sys.stderr)
        return 2
    clusters = sorted(c for c in os.listdir(clusters_dir)
                      if os.path.isdir(os.path.join(clusters_dir, c)))
    problems = []
    for cluster in clusters:
        problems += check_cluster(args.root, cluster, args.kustomize)
    for problem in problems:
        print(f"FAIL: {problem}")
    print(f"same-namespace-policy-check: {len(clusters)} cluster(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
