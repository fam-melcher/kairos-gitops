# 0023 — Self-hosted GitHub Actions runners in the cluster, with workload identity

- Status: Proposed
- Date: 2026-12-03

## Context

GitHub-hosted runners cannot reach the cluster, and some future workflows need
to: read cluster state, deploy into a namespace, or run builds close to the
data. A runner inside the cluster solves the reach, but brings two risks:

- **Who may run code on it.** A job on a self-hosted runner runs inside the home
  network. For a public repository, a pull request from a fork could otherwise
  run arbitrary code there.
- **What the job may do in the cluster.** A runner pod that carries a
  ServiceAccount token, or a long-lived kubeconfig in a GitHub secret, is a
  standing credential that a compromised job can take with it.

A private test repository already proved a credential-free login: the job's
GitHub OIDC token is exchanged at the cluster's identity provider (RFC 7523,
the token as both client credential and grant) for a short-lived access token
that the apiserver accepts.

No repository uses the runners yet. The platform is built now; consumers are
added one at a time later.

## Decision

### Runners

[Actions Runner Controller](https://redirect.github.com/actions/actions-runner-controller)
(ARC) in its scale-set mode, deployed by Argo CD from the upstream OCI Helm
charts:

- `arc-controller` in `arc-system`: the `gha-runner-scale-set-controller` chart.
- Three runner scale sets in `arc-runners`, one per size, each registered at
  organisation level in its own runner group of the same name, which is also the
  `runs-on` label:

  | Scale set | Requests | Limits | Work dir | Max runners |
  |---|---|---|---|---|
  | `homelab-s` | 250m / 512 MiB | 1 CPU / 2 GiB | 5 GiB | 4 |
  | `homelab-m` | 500m / 1 GiB | 2 CPU / 4 GiB | 20 GiB | 2 |
  | `homelab-l` | 2 CPU / 6 GiB | 4 CPU / 12 GiB | 50 GiB | 1 |

  The nodes are three identical 4-core, 16 GiB machines. The budget assumes one
  node is always down for maintenance: with every runner busy the requests add
  up to 4 CPU and 10 GiB, which still fits on two nodes next to the platform.
  Limits above requests let a runner use idle capacity.

- `minRunners: 0` everywhere. Runners are ephemeral: one pod per job, deleted
  afterwards.
- The controller and the scale sets use the same chart version, which ARC
  requires. Renovate moves them together in one pull request.
- ARC authenticates to GitHub as an organisation-owned GitHub App with only
  *Self-hosted runners: read and write*, installed on private repositories only.
  Its private key is a Secret created by hand in `arc-runners`, out of git, as
  with the Cloudflare token (ADR 0011).

### The runner pod

- No ServiceAccount token (`automountServiceAccountToken: false`). The pod has
  no cluster rights of its own.
- Non-root, no privilege escalation, all capabilities dropped, `RuntimeDefault`
  seccomp; the namespace enforces the `restricted` Pod Security Standard. No
  Docker-in-Docker; image builds, when needed, use a rootless builder.
- The work directory is an `emptyDir` on the node's disk with a `sizeLimit`,
  plus matching `ephemeral-storage` requests and limits. It disappears with the
  pod. Local disk over Ceph: faster, and no RBD image per job.
- The apiserver CA comes from the `kube-root-ca.crt` ConfigMap.
- A NetworkPolicy allows egress to DNS, to the apiserver, to the identity
  provider and to the internet on ports 80 and 443, and denies every other
  private address range: the home network and the Ceph cluster are
  unreachable from a job. The identity provider is named by its gateway's proxy
  pods, not by its LoadBalancer IP, because that address is translated to the
  pods before the policy is evaluated.
- A NetworkPolicy does not guarantee isolation from the node a pod runs on:
  Kubernetes exempts that traffic from pod isolation, and whether it is
  filtered depends on the network plugin. Measured on 2026-12-04 from a
  runner, k3s' policy controller did filter it: SSH, the kubelet and etcd
  were unreachable on every node, the runner's own included, and only the
  apiserver port answered. That is an implementation detail, not a guarantee.
  Until a host-level control (a firewall on the nodes for traffic from the pod
  network) enforces it, a job is treated as able to reach the services of its
  own node, which is one more reason only selected private repositories may
  use the runners.

### Who may run jobs (prevention, enforced by GitHub)

- Each runner group allows **selected repositories only** and has
  *Allow public repositories* **off**. A public repository cannot send jobs to
  these runners at all, whatever its workflow files say.
- Protection inside a workflow (`if:`, `runs-on:`) is not protection: a pull
  request runs the workflow file from the pull request.
- Should a public repository ever need a runner, the group setting is opened
  for it deliberately, and the organisation requires approval before running
  workflows from external contributors' forks. `pull_request_target` never
  checks out pull request code on these runners.

### What a job may do in the cluster (identity)

- One identity-provider client per consumer repository and environment. It
  trusts the GitHub OIDC issuer for exactly one subject,
  `repo:<org>/<repo>:environment:<environment>`, and its tokens carry the
  audience the apiserver requires. No client secret exists.
- The environment's deployment branch rule allows `main` only. A job from any
  other branch or a pull request does not get the environment, so it gets no
  subject the identity provider accepts and no cluster token.
- The environment subject is the same for every branch, so the branch rule is
  not the only check: a claim policy on the client also requires the token's
  `repository`, `ref` (`refs/heads/main`) and `environment` claims to match.
  The cluster user is a user linked to the GitHub subject; the client has no
  service account, which would let the same token bypass the claim policy.
- The issued access token lives five minutes. RBAC for the client's user is a
  RoleBinding in git, scoped to the consumer's namespaces.
- These clients are created through the identity provider's admin API, not
  from this repository: its configuration beyond the initial setup is kept out
  of a public repository on purpose, and the drift this causes is accepted.

### Onboarding a consumer repository

1. Add the repository to the runner group(s) it needs.
2. Create the environment with a `main`-only deployment branch rule.
3. Create the identity-provider client for `repo:<org>/<repo>:environment:<environment>`.
4. Add its namespace and RoleBinding here.
5. Use the shared login action, pinned to a commit.

## Consequences

- Jobs can reach the cluster without any stored credential, and only with the
  rights their RoleBinding gives.
- Root on a node can read everything a job holds while it runs. Short token
  lifetimes and ephemeral pods limit what is worth taking; node access (SSH and
  sudo) is the control that matters and is a separate topic.
- The nodes reserve nothing for the system (`kube-reserved` is unset). Runners
  make a memory burst more likely; reserving resources is a separate change.
- The identity-provider clients are not reproducible from git. Rebuilding the
  identity provider means re-creating them by hand (or, later, from another tool).
- Scheduled workflows on these runners are still created by GitHub's scheduler,
  so self-hosted runners are not expected to change when a scheduled run starts.
  A scheduled test workflow on `homelab-s` checks this.
