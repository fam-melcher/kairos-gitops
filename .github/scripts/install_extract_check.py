#!/usr/bin/env python3
"""Check the install-extract lists against the NodeOps they name (ADR 0030).

The ISO installer reads `clusters/<c>/node-ops/install-extract.list` and stages
the cloud-config payload of each listed NodeOp. This script checks what the
installer relies on, before a pull request can break it:

1. Every cluster that has a `node-ops/` kustomization has a list.
2. The list carries a `# BOOTSTRAP_SCHEMA_VERSION=<n>` header, exactly once.
3. Every entry is a file in the directory and is in the kustomization's
   `resources:`; an unreferenced draft must never reach a node.
4. No entry is listed twice.

Exit 0 on pass, 1 on a violation, 2 on a usage or parse error.
"""

import argparse
import glob
import os
import re
import sys

import yaml

HEADER = re.compile(r"^#\s*BOOTSTRAP_SCHEMA_VERSION=(\d+)\s*$")


def read_list(path):
    """Return (schema_version or None, [entries])."""
    version = None
    entries = []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            match = HEADER.match(line)
            if match:
                version = int(match.group(1))
            elif line and not line.startswith("#"):
                entries.append(line)
    return version, entries


def check_cluster(node_ops_dir):
    problems = []
    kustomization = os.path.join(node_ops_dir, "kustomization.yaml")
    list_path = os.path.join(node_ops_dir, "install-extract.list")
    if not os.path.isfile(list_path):
        return [f"{list_path}: missing"]
    try:
        with open(kustomization, encoding="utf-8") as handle:
            resources = (yaml.safe_load(handle) or {}).get("resources") or []
    except (OSError, yaml.YAMLError) as err:
        print(f"ERROR: cannot read {kustomization}: {err}")
        sys.exit(2)

    _, entries = read_list(list_path)
    with open(list_path, encoding="utf-8") as handle:
        headers = sum(1 for raw in handle if HEADER.match(raw.strip()))
    if headers != 1:
        problems.append(
            f"{list_path}: needs exactly one '# BOOTSTRAP_SCHEMA_VERSION=<n>' header, found {headers}"
        )
    seen = set()
    for entry in entries:
        if entry in seen:
            problems.append(f"{list_path}: {entry} is listed twice")
        seen.add(entry)
        if not re.match(r"^[a-z0-9][a-z0-9.-]*\.yaml$", entry):
            problems.append(f"{list_path}: bad entry '{entry}', want a lowercase .yaml file name")
            continue
        if not os.path.isfile(os.path.join(node_ops_dir, entry)):
            problems.append(f"{list_path}: {entry} is not a file in {node_ops_dir}")
        if entry not in resources:
            problems.append(f"{list_path}: {entry} is not in {kustomization} resources")
    return problems


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".", help="repository root")
    args = parser.parse_args()

    dirs = sorted(
        os.path.dirname(p)
        for p in glob.glob(os.path.join(args.root, "clusters", "*", "node-ops", "kustomization.yaml"))
    )
    problems = []
    for node_ops_dir in dirs:
        problems.extend(check_cluster(node_ops_dir))
    for problem in problems:
        print(f"FAIL: {problem}")
    print(f"install-extract-check: {len(dirs)} cluster(s) inspected, {len(problems)} problem(s)")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
