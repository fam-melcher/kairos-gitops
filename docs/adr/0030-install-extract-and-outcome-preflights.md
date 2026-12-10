# 0030 — Install-time extraction of NodeOps, outcome preflights, boot-time kube-vip render

- Status: Accepted
- Date: 2026-12-11

## Context

The persistent NodeOps (ADR 0016) are the single source of host configuration.
A node installed from the ISO should end up with exactly that configuration
and then get no NodeOp main Job and no extra reboot. Until now a fresh node
boots without the NodeOp files, and every NodeOp writes its file, drains the
node and reboots it once.

The installer in kairos-configs can stage the same cloud-config before the
first boot, if it can take it from here. Three things are needed for that to
be safe:

- the installer must know which NodeOps it may take, and how;
- a NodeOp must recognise that its work is already done by the staged file;
- the kube-vip manifest, which was rendered once by kairos-configs and then
  edited live, must come from Git like everything else.

## Decision

### The install-extract contract

- `clusters/<c>/node-ops/install-extract.list` is plain text, one NodeOp file
  name per line, `#` for comments. It is not a kustomize resource, so Argo CD
  ignores it and the NodeOp guard (ADR 0013) does not count it.
- A line `# BOOTSTRAP_SCHEMA_VERSION=<n>`, exactly once, is the version of
  this contract. The ISO carries the same number; a mismatch aborts the
  install before the disk is touched. Bump it when the extraction rules
  change.
- Every entry is a lowercase `.yaml` file name (`^[a-z0-9][a-z0-9.-]*\.yaml$`),
  a file in the directory and in the kustomization's `resources:`. An
  unreferenced draft is never extracted.
- `spec.command` holds exactly one line that is
  `cat > /host/oem/<NN>-<name>.yaml << 'EOF'`. The payload runs from the next
  line to the first line that is `EOF`. It must parse as cloud-config with a
  `stages` mapping. The installer writes it to `/oem` under the same name, and
  no two listed NodeOps may write the same file.
- `upgrades/` is never extracted.
- The `install-extract` workflow checks all of this, and that the sha256
  values in each preflight match the files the payload writes
  (`.github/scripts/install_extract_check.py`). It rejects everything the
  installer rejects.
- NodeOps that only cover existing nodes stay out of the list.
  `usr-libexec-ephemeral` is one: the installer owns that mount through
  `install.ephemeral_mounts`, and its preflight accepts both spellings of the
  value (ADR 0019).

### Outcome preflights

A listed NodeOp's preflight no longer asks whether its `/oem` file exists. It
asks whether the outcome is there: for every `files[].path` the payload
writes, the host file has the same sha256 as the content embedded in the
preflight.

- All files present and identical: skip. The preflight writes a one-line
  reason to `/dev/termination-log`; nothing written means run.
- Any file absent: run. The NodeOp writes its `/oem` file.
- Any file present with other content: fail the node (`stopOnFailure`). A
  NodeOp never silently overwrites a file it does not own.

Versioning follows ADR 0016: changed content is a new object (`-v2`, ...). A
successor that writes a path its predecessor wrote must treat the
predecessor's known hashes as "run", not as "different". The pattern is a
second heredoc `PREV` with `<sha256> <path>` lines, checked before the
mismatch exit. The CI check must then learn to ignore `PREV` lines; that
belongs to the change that adds the first such successor. No listed NodeOp
needs it today.

`k3s-secrets-encryption` runs this check first and keeps the proof checks of
ADR 0027 after it. The existing nodes already carry a status for these
NodeOps, so the change does not re-run anything on them. Only the files under
`files[]` count; symlinks made by `commands` are not compared.

### kube-vip-boot-render

The NodeOp `kube-vip-boot-render` writes `/oem/95-kube-vip.yaml`. Its `boot`
stage stages the kube-vip manifest template and renders it with the VIP from
`/etc/kairos-cluster/cluster.env` into a temp file in the k3s manifests
directory. It replaces `kube-vip.yaml` only if `cmp` finds a difference, so
an unchanged manifest keeps its mtime and k3s does not re-apply it on every
boot. The template sets `KUBERNETES_SERVICE_HOST` to loopback and
`KUBERNETES_SERVICE_PORT` to 6443 so kube-vip reaches its own API server.

The NodeOp command also renders once, so running nodes switch without a
reboot. The preflight cannot look for the `/oem` file: Kairos merges every
`/oem/*.yaml` staged at install into `/oem/90_custom.yaml`, so on a freshly
installed node `95-kube-vip.yaml` never exists under that name. It checks the
staged template `/etc/kairos-cluster/kube-vip.yaml.tmpl` against its sha256.
An absent or different template means run: the manifest is regenerated at
every boot, and nodes installed with the old one-shot render carry an old
template. If the template matches, the preflight renders it with the VIP into
a temp file and skips only when that equals the live manifest. A missing live
manifest means run; an empty VIP fails. A `95-kube-vip.yaml` without the
marker line fails the node. The boot stage also refuses an empty VIP, so a
missing value never replaces a working manifest.

This reverses one rationale of kairos-configs ADR 0016, which rendered once
so a live edit of the kube-vip DaemonSet would not be reverted on the next
boot. Git is the source now; a live change is meant to be reverted, and the
change belongs in the template here.

The old one-shot render in kairos-configs stays inert on existing nodes
through its `/oem/.rendered-15-kube-vip` sentinel. Its removal waits until
every cluster with nodes there has this NodeOp.

### k8s-dev

k8s-dev gets the platform apps (Cilium with the Proxmox NIC as device, an
empty `cilium-config`, default deny, baseline, `node-config`) and its own
`node-ops/` with its own list. The list is prod's minus what the cluster does
not run, deliberately: no OIDC NodeOp (no identity provider on dev) and no
`rbd-clean-shutdown` (no Ceph, so the NodeOp is not there either; a NodeOp
that is not listed would run and reboot every node).

## Consequences

- A node installed from the ISO skips every listed NodeOp and is not
  rebooted by them.
- A change to listed host configuration is two edits that must stay equal:
  the payload and the hash in the preflight. The check fails the pull request
  when they differ.
- A new NodeOp object for changed content (ADR 0016) must be added to the
  list in the same change, and the superseded one removed from it.
- An existing node whose file differs from the payload fails that NodeOp
  instead of being rewritten. The operator decides.
- `kube-vip-boot-render` rolls the kube-vip DaemonSet once on the first node
  that changes the live manifest, and moves the VIP while it does.
- The hashes assume the installer and yip write the payload content byte for
  byte, with the trailing newline of a block scalar. The Proxmox dry run
  confirms it.
