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
5. Entry names are lowercase `.yaml` file names, as the installer demands.
6. Each listed NodeOp's command holds exactly one line of the heredoc
   convention `cat > /host/oem/<NN>-<name>.yaml << 'EOF'`, no two NodeOps
   write the same /oem file, the payload parses as cloud-config with a
   `stages` mapping, and the sha256 values in the preflight match the content
   of the payload's `files[]`.

Exit 0 on pass, 1 on a violation, 2 on a usage or parse error.
"""

import argparse
import glob
import hashlib
import os
import re
import sys

import yaml

HEADER = re.compile(r"^#\s*BOOTSTRAP_SCHEMA_VERSION=(\d+)\s*$")
HEREDOC = re.compile(r"^cat > /host/oem/(\d{2}-[a-z0-9-]+\.yaml) << 'EOF'$")
SUM_LINE = re.compile(r"^([0-9a-f]{64}) (/\S+)$")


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


def extract_payload(script):
    """Return (target file, payload text) of the one heredoc start line.

    The target is None when the script has no or several such lines; the
    payload is None when the closing EOF line is missing.
    """
    lines = script.split("\n")
    starts = [index for index, line in enumerate(lines) if HEREDOC.match(line)]
    if len(starts) != 1:
        return None, None
    target = HEREDOC.match(lines[starts[0]]).group(1)
    for end in range(starts[0] + 1, len(lines)):
        if lines[end] == "EOF":
            return target, "\n".join(lines[starts[0] + 1:end]) + "\n"
    return target, None


def check_nodeop(path, targets):
    problems = []
    try:
        with open(path, encoding="utf-8") as handle:
            docs = [d for d in yaml.safe_load_all(handle) if d]
    except (OSError, yaml.YAMLError) as err:
        return [f"{path}: cannot parse: {err}"]
    if len(docs) != 1 or docs[0].get("kind") != "NodeOp":
        return [f"{path}: must hold exactly one NodeOp"]
    doc = docs[0]
    spec = doc.get("spec", {})
    command = spec.get("command")
    if not (isinstance(command, list) and len(command) == 3 and command[:2] == ["sh", "-c"]):
        return [f"{path}: spec.command must be [sh, -c, <script>]"]
    target, payload = extract_payload(command[2])
    if target is None:
        return [f"{path}: needs exactly one \"cat > /host/oem/<NN>-<name>.yaml << 'EOF'\" line in spec.command"]
    if payload is None:
        return [f"{path}: the heredoc has no closing EOF line"]
    if target in targets:
        problems.append(f"{path}: /host/oem/{target} is also written by {targets[target]}")
    targets.setdefault(target, path)
    if not payload.startswith("#cloud-config\n"):
        problems.append(f"{path}: payload does not start with #cloud-config")
    try:
        config = yaml.safe_load(payload)
        if not isinstance(config["stages"], dict):
            return problems + [f"{path}: payload stages must be a mapping"]
        written = {}
        for stage in config["stages"].values():
            for item in stage:
                for entry in item.get("files") or []:
                    written[entry["path"]] = hashlib.sha256(entry["content"].encode()).hexdigest()
    except (yaml.YAMLError, AttributeError, KeyError, TypeError) as err:
        return problems + [f"{path}: payload is not valid cloud-config: {err}"]
    preflight = (spec.get("preflight") or {}).get("command") or []
    embedded = {}
    for line in (preflight[2] if len(preflight) == 3 else "").split("\n"):
        match = SUM_LINE.match(line)
        if match:
            embedded[match.group(2)] = match.group(1)
    for file_path, digest in sorted(written.items()):
        if file_path not in embedded:
            problems.append(f"{path}: preflight has no sha256 for {file_path}")
        elif embedded[file_path] != digest:
            problems.append(f"{path}: preflight sha256 for {file_path} does not match the payload")
    for file_path in sorted(set(embedded) - set(written)):
        problems.append(f"{path}: preflight sha256 for {file_path}, which the payload does not write")
    return problems


def check_cluster(node_ops_dir):
    problems = []
    targets = {}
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
        elif os.path.isfile(os.path.join(node_ops_dir, entry)):
            problems.extend(check_nodeop(os.path.join(node_ops_dir, entry), targets))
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
