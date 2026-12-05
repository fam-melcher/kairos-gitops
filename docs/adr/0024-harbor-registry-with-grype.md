# 0024 — Harbor as the container registry, scanning with Grype

- Status: Proposed
- Date: 2026-12-04

## Context

The self-hosted runners (ADR 0023) can build images, but the cluster has no
registry of its own to push them to. Wanted are a registry the cluster owns and
a vulnerability scan of what it stores, repeated as new vulnerabilities become
known, not only once at push time.

Harbor provides projects, robot accounts, OIDC login and a scan integration
through a plugin interface: Harbor talks to a scanner adapter, and the adapter
produces the report. Grype's vulnerability database is preferred over Trivy's,
which is Harbor's default. Harbor has no official Grype adapter, and Grype has
no server mode, so an adapter has to start it per scan. A community adapter
exists; a local proof of concept showed it works, but it is young and has a
single author.

## Decision

### Harbor is a platform service

Harbor is deployed like the other platform applications, from the upstream Helm
chart, with a `harbor-config` application for what belongs next to it here
(ADR 0007). TLS ends at the gateway; Harbor itself runs without TLS behind one
`HTTPRoute`, with a request timeout long enough for large layer uploads.

The platform components themselves never pull through Harbor: Argo CD, the
gateway, the identity provider, CloudNativePG, ceph-csi, ARC and Harbor itself.
A registry the cluster needs in order to start the registry is a loop only a
manual rescue breaks.

### Scanner: Grype only, through our own fork of the adapter

Trivy is disabled; Grype is the only scanner and the system default. The
community adapter is forked to `fam-melcher/harbor-scanner-grype`, pinned to a
reviewed commit, built and signed by us. The fork carries four changes:
the first three because the upstream behaviour is not enough for a pod that
runs for months, the fourth because the default inventory misses binaries:

1. **The adapter keeps the vulnerability database current itself**, on a fixed
   interval. Upstream loads it once at startup.
2. **Parallel scans are limited**, and a database update runs only while no
   scan runs. Grype's update deletes the old database before the new one is in
   place, so a scan during the update would find none.
3. **Harbor sees the real age of the database**, not the age at startup.
4. **Binaries that belong to OS packages are scanned as well.** Grype skips a
   binary whose file an OS package owns and judges only the package. A Go
   program shipped by the distribution then hides the Go version it was built
   with, and vulnerabilities in it go unreported until the distribution
   rebuilds it. With this option the adapter first catalogs the image with
   Syft, including those binaries, and lets Grype match that inventory. It is
   switched on here.

Beyond these, the fork corrects how findings are reported to Harbor (fix
versions, CVSS, and a fix state in `status`, because Harbor only refreshes a
stored finding when its severity or status changes) and lets Harbor generate
SBOMs through Syft. `FORK.md` in the fork lists each change.

Grype's own age check stays on: a scan against a database that is too old
fails. A failed scan is better than a clean-looking report from stale data.

The adapter runs as a single replica (its job store is in memory), without
cluster rights, and a NetworkPolicy allows it to talk only to Harbor and to the
internet for the database.

### Rescanning

Harbor's Scan-all job rescans every image daily, with whatever scanner a project
uses, so images that were clean at push time are checked against new
vulnerabilities. Scanning in CI is out of scope.

### Pull prevention and SBOMs

Every project scans and generates an SBOM on push, and refuses pulls of an
image with a critical finding. Tests showed Grype's findings on Alpine-based
images to be real, not noise: a package upgrade removed almost all of them.
Critical is the threshold to start with; it lets High through, which includes
well-known vulnerabilities rated 8.x. Rules finer than a threshold, such as
blocking only when a fix exists or after a grace period, are not something
Harbor offers and would need their own tooling. The configuration job applies
these settings to every project, so a new project gets them on the next sync.
The default project `library` is private.

### Storage

Registry data lives on a ceph-csi-rbd ReadWriteOnce volume with one registry
replica. Because the volume cannot be attached to two nodes, Deployments update
with `Recreate`, accepting a short gap. The volume is expanded by hand; nothing
grows by itself. No S3 and no NFS: they would allow more replicas at the cost of
another service to run, and one replica is enough here. Garbage collection runs
weekly. The database is a CloudNativePG cluster; Redis is the chart's own and
holds nothing that cannot be rebuilt.

Harbor's requests are sized so that, with the runners busy, everything still
fits on two of the three nodes (ADR 0023). The jobservice runs few workers, and
together with the adapter's scan limit that bounds the memory scans can take.

### Login and configuration

People log in through the identity provider; a dedicated group grants Harbor
administration. The client lives outside this repository (ADR 0023). The local
`admin` account remains as a fallback when the identity provider is down.

Harbor keeps its settings in its database, so an idempotent Argo CD job applies
them through Harbor's API: scanner registration, the Scan-all and garbage
collection schedules, and OIDC. The settings are in git; only secrets are not.
They are created by hand, as with ADR 0011 and 0023, including the keys the
chart would otherwise regenerate on every render. The runbook
(`docs/runbooks/harbor.md`) lists them.

## Not yet

- Monitoring and alerts: volume fill, failed scans, database age.
- Nodes pulling from Harbor (container runtime trust and credentials).
- Webhooks and notifications.

## Consequences

- The cluster has its own registry with a daily rescan against the preferred
  vulnerability database.
- The adapter is ours to maintain: rebased on upstream, checked on every Harbor
  upgrade. Forking, pinning and building it ourselves reduce the risk of a young
  project; they do not remove it.
- A scan that fails because the database is too old shows up as failed, not as
  clean. Nothing alerts on it yet.
- The registry is one replica on one volume: moving it to another node
  interrupts pushes and pulls for that time. Neither the volume nor the database
  is backed up yet.
- The identity-provider client is not reproducible from git.
