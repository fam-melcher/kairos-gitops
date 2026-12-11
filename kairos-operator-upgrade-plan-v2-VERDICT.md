# Final adversarial review — `kairos-operator-upgrade-plan-v2.md`

- Reviewer role: senior platform architect, adversarial read
- Date: 2026-07-26
- Scope: final verdict review. No redesign proposed — no fundamental
  correctness issue was found that required one.
- Prior documents: `kairos-operator-upgrade-plan.md` (revision 1),
  `kairos-operator-upgrade-plan-VERDICT.md` (review of revision 1),
  `kairos-operator-upgrade-plan-v2.md` (revision under review here).

All controller behaviour below was re-verified against `kairos-operator` at
tag `v0.1.1`; ArgoCD behaviour against `argoproj/argo-cd` `v3.4.5`'s own
`manifests/install.yaml` and Application CRD schema.

---

## Verdict

**APPROVE WITH CHANGES**

The architecture is sound. The sequencing decision, the auto-sync policy, and
the operator-behaviour interpretation all hold up under adversarial reading.

But four issues are blocking, and two of them are the exact defect class this
revision was supposed to eliminate: a documented safety property that the
mechanism does not actually provide.

---

## Blocking issues

### 1. Nothing enforces one node per merge — the entire blast-radius claim is unenforced

`concurrency` is a **per-object** field. Two `NodeOpUpgrade` objects reconcile
independently: `manageJobCreation` reads only its own `Spec.Concurrency` and
its own `Status.NodeStatuses`. The predecessor repo's ADR 0004 documented this
exact trap in its "learning note"; v2 repeats it as a footnote about
`concurrency: 1` without connecting it to the per-node design.

Consequence: a single PR adding all three prod manifests creates three
independent NodeOps that drain and reboot all three nodes concurrently. That is
**worse than option A**, which at least serialises. The safety model's
load-bearing invariant — one merge, one node — is enforced by nothing but
reviewer attention.

CI must reject a PR that adds more than one file under
`clusters/*/upgrades/active/`:

```sh
added=$(git diff --name-only --diff-filter=A "origin/${GITHUB_BASE_REF}...HEAD" \
        -- 'clusters/*/upgrades/active/' | wc -l)
[ "$added" -le 1 ] || { echo "FAIL: $added new upgrade manifests; max 1 per PR"; exit 1; }
```

Also add a **cardinality** check, not just a presence check: the current CI
greps for `kubernetes.io/hostname:` but a manifest could carry a selector
matching zero or several nodes.

### 2. `selfHeal: false` does not hold the abort — the claim is stronger than the mechanism

v2 states the abort "holds and the Application sits OutOfSync until a human
lands the archive PR." That is wrong.

ArgoCD's automated sync with `selfHeal: false` skips re-syncing an `OutOfSync`
app only while the **target revision is unchanged**. `targetRevision: HEAD`
tracks the branch, repo-wide. The moment **any** commit lands on `main` — a
README fix, an unrelated app bump — the revision changes, the
"already attempted" guard clears, auto-sync fires, and the deleted
`NodeOpUpgrade` is recreated. Because its child `NodeOp` was cascade-deleted
with it, the controller sees a new object and **the upgrade re-runs** on a node
that is cordoned and possibly half-broken.

`selfHeal: false` is still the right setting — it stops ArgoCD re-arming within
seconds and stops it fighting during the abort window. But it buys a window
bounded by the next commit to the repo, not by human intent. Correct the claim
in §1.2, §4.3 and ADR 0007, and restructure the abort accordingly (see
important correction 4).

Note also that **Application-level suspension is not available** as an
alternative: root has `selfHeal: true` and owns the `kairos-upgrade`
Application object, so patching out its `syncPolicy` is reverted within one
reconcile.

### 3. Sync waves 0/1 reintroduce the failure class ADR 0003 and ADR 0017 exist to eliminate

v2 presents wave gating as a benefit: wave 1 waits for the operator app to be
Healthy, so CRDs exist first. True. Unstated is the cost:

- ArgoCD blocks a wave until its resources report Healthy.
- An `Application`'s built-in health check returns `Progressing` whenever the
  child app is not Synced+Healthy.
- A sync operation has no default timeout.

`apps/argocd` carries no wave annotation, so it sits in wave 0 alongside
`kairos-operator`. ArgoCD self-managing means that app goes `Progressing`
during every ArgoCD upgrade, and `Degraded` if one ever breaks. While it does,
**root's sync operation stalls, and nothing in wave 1 reconciles** — no new
sync can start while one is in progress.

That is precisely ADR 0003's incident: *"that stuck container blocked
argocd-release's entire sync operation from ever completing — every single
resource showed OutOfSync, not because anything actually differed, but because
the sync never reached completion to notice."* This repo has already destroyed
a cluster recovering from that state.

**Narrow fix**, keeping the value and dropping the coupling:

- Keep `sync-wave: "-1"` on the AppProject. ArgoCD has no health check for
  `AppProject`, so it reports Healthy immediately and cannot stall a wave.
- Drop waves `0` and `1`.
- Add `SkipDryRunOnMissingResource=true` to `kairos-upgrade`'s `syncOptions`.

The CRD-before-CR race then resolves by retry rather than by blocking — noisier
on first bootstrap, but it self-corrects and cannot wedge root.

### 4. The rollback runbook depends on a capability that is never verified and has never been exercised

`upgradeRecovery: false` is justified in v2 as keeping the recovery partition
available as an escape hatch, and §6.3's primary recovery for "node boots but
k3s is broken" is booting the passive GRUB entry. Both require out-of-band
console access to a physical prod node, and both are entirely untested.

If the prod boxes have no IPMI/iDRAC/BMC, §6.3 is fiction, and the only real
recovery from a bad boot is physical access to the machine — a different
runbook with different response times, which changes whether a 03:00 page is
actionable at all.

Add prerequisite **P4**, gating the first prod upgrade:

- Confirm out-of-band console access to all three `k8s-prod` nodes and record
  how to reach it in the runbook.
- Practise booting the passive entry on a `k8s-dev` node after the dev round,
  and record the exact GRUB entry name and keystrokes.

An escape hatch nobody has opened is not an escape hatch.

---

## Important corrections

### 1. The CI `force: true` check is inverted and fails on the good path

```sh
grep -q 'force: *true' "$f" && { echo "FAIL..."; exit 1; }
```

Under `set -e`, when `grep` finds nothing (the desired case) the `&&` list's
exit status is 1, it is a top-level command, and the script exits. CI fails on
every clean manifest. Use `if grep -q … ; then … fi`. The adjacent `|| { … }`
check is correct as written.

### 2. The verification gate is a checklist, and a checklist is not evidence

This is the honest answer to the §4 challenge (expanded below).

Ship `scripts/upgrade-gate.sh` that runs the four checks from §6.1 step 9 and
prints a single `PASS`/`FAIL` plus the raw output, and require its output
pasted into the PR body. That converts the human gate from an attestation into
an artifact that survives in git — which is the whole premise of this repo.

### 3. No triage decision tree for 03:00

§6 has commands but no symptom→state→action mapping. The failure shapes need to
be distinguishable in one look, because their recoveries differ completely:

| Symptom | State | Action |
| --- | --- | --- |
| Node `Ready,SchedulingDisabled`, `NodeOpUpgrade` phase `Failed` | Job failed pre-reboot; node never rebooted; still an etcd member; quorum intact | Read job logs, `kubectl uncordon`, stop the round |
| Node `NotReady`, phase `Completed` | Rebooted, did not return | Quorum 2/3 and holding. **Do not open the next PR.** Console → passive GRUB entry |
| Phase `Running`, `nodeStatuses` empty | Selector matched zero nodes (typo'd hostname) | Nothing happened. Safe. Fix selector under a **new** name |
| Node `Ready`, wrong version | Preflight skipped it | Check `/etc/kairos-release`; likely wrong image tag |

### 4. Reframe the emergency stop

Given blocking issue 2, the abort ordering in §6.2 is backwards for a 03:00
incident:

1. `kubectl -n kairos-system delete nodeopupgrade <name>` — immediate, works
   **without ArgoCD**, which matters because the drain may have left ArgoCD's
   own pods rescheduling.
2. `kubectl uncordon <node>` — deletion does **not** uncordon; `handleDeletion`
   only removes a `ClusterRoleBinding` and a finalizer.
3. Land the removal PR **within the same shift**, not "eventually". Until it
   merges, the next commit from anywhere in the repo re-arms the upgrade.

State plainly that step 3 is time-sensitive, and why.

### 5. Verify the `kubernetes.io/hostname` label values before authoring prod manifests

The per-node design rests entirely on that selector, and the chain
hostname → k3s node name → label is inferred, not checked. Add to §9 step 4:

```sh
kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.metadata.labels.kubernetes\.io/hostname}{"\n"}{end}'
```

### 6. Never bump the operator's `targetRevision` during an upgrade round

`kairos-operator` runs `prune: true`. If an upstream restructure of
`config/default` ever drops a CRD from the rendered output, ArgoCD prunes it
and **cascade-deletes every `NodeOp`/`NodeOpUpgrade` in the cluster** —
mid-round that orphans a cordoned node with nothing left to release it. Add to
ADR 0006's consequences and to the PR template.

### 7. Fact correction: `config/default` renders 8 ClusterRoles, not 7

`manager-role`, `metrics-auth-role`, `metrics-reader`, `nodeop-admin`,
`nodeop-editor`, `nodeop-viewer`, `osartifact-editor`, `osartifact-viewer`.
Appears in both the revision-1 verdict and v2 §2.1. Does not change the
whitelist, which is kind-level, but it is stated as a verified fact.

### 8. The etcd snapshot has never been restore-tested

P2 currently only establishes that a snapshot is *taken*. Add a restore
rehearsal on `k8s-dev` to the prerequisites — an untested backup is a belief,
and it is the last layer in §3's table.

---

## Optional improvements

1. **Restate what the dev timing measurement is for.** §1.1 implies it is
   evidence for the prod design, but B is chosen regardless of the numbers. Its
   real value is sizing how long to wait before running the gate between prod
   PRs, and providing input for a future ADR that might adopt A.
2. **Node processing order on dev is not manifest-controlled.**
   `getTargetNodes` sorts masters first; on an all-control-plane cluster the
   comparator is always false, so `sort.SliceStable` preserves API list order.
   One line so the dev round's ordering is not read as significant.
3. **The two image digests now appear in two `version-patch.yaml` files.** A
   `docs/versions.md` recording every pinned digest across both repos would
   also give P3's pairing rule somewhere to live.
4. Add `kubectl -n kairos-system get nodeop -o yaml` and
   `kubectl -n kairos-system get events --sort-by=.lastTimestamp` to the triage
   runbook — `nodeStatuses` per-node messages are where the actual failure
   reason lands.
5. Consider `PruneLast=true` on the operator app as partial mitigation for
   important correction 6.

---

## Is "commit unit == blast radius" the right abstraction?

It is the right **authorization** abstraction, and it is being asked to do the
work of a **safety** abstraction. Those are not the same thing, and the gap is
the missing layer.

**What it genuinely provides:** a merge cannot authorise more than one node's
reboot. That is real, it is structural, and it is why retaining auto-sync is
defensible — a manual sync gate bounds nothing, since one click ships whatever
the directory holds.

**What it does not provide, and what v2 implies it does:**

- It bounds what a *merge* does, not what a *PR* does. Blocking issue 1:
  nothing stops one PR carrying three manifests, and the resulting three
  independent NodeOps are strictly worse than option A.
- It says nothing about whether node *n* recovered. The actual safety mechanism
  is the verification gate in §6.1 step 9, and that gate is a human reading
  four commands — the least reliable component in the system, and the one under
  most pressure precisely when it matters. The manifest granularity makes the
  gate *possible*; it does not make it *happen*.

The missing layer cannot be automated the obvious way — CI has no cluster
credentials and should not have them. The realistic compensating control is
important correction 2: **make the gate produce an artifact.** A script that
emits `PASS`/`FAIL` plus raw output, pasted into the PR, turns "I checked" into
evidence that lives in git history alongside the manifest it authorised. For a
three-node homelab that is proportionate, and it is consistent with this repo's
stated goal that git history *is* the operational record. Right now the record
contains the decision but not the evidence for it.

**Conclusion:** keep the abstraction, correct the claim to *"one merge
authorises one node, provided CI enforces one manifest per PR and the operator
records gate evidence"*, and stop describing it as what makes `commit = deploy`
safe. It is what makes `commit = deploy` **auditable**. Safety comes from the
gate, and the gate needs teeth.

---

## Final confidence

I would **not** authorise the first production upgrade against v2 as written.
I **would** authorise it against v2 plus the four blocking fixes and important
corrections 1–5.

Reasoning: none of the blockers are architectural. Three are documentation or
CI defects where the written guarantee exceeds the mechanism (1, 2, 3), and one
is an unverified operational prerequisite (4). All four are closable in a day.
The underlying design — per-node manifests on prod, per-cluster on dev, git as
the gate — survives adversarial reading, and the operator-behaviour
interpretation in §2.1 is accurate against the v0.1.1 source on every point
re-checked, including the concurrency-slot semantics, the once-only child
creation, the non-uncordoning deletion path, and the empty-target-set status
behaviour.

**Sequence required before the first prod PR:**

1. Blocking 1–3 fixed and merged (CI, abort semantics, wave removal). These
   land before any manifest that can reboot anything exists.
2. **P1** answered — the k3s binary path check. Everything is conditional on it
   and it is one command.
3. Blocking 4 closed — console access confirmed, passive boot practised on a
   dev node.
4. The `k8s-dev` v1.36.1 round completed, with timings recorded and the
   passive-boot rehearsal done afterwards.
5. Important correction 8 — one snapshot restored on dev.

After that the residual risk is a human skipping a gate on a 3-node cluster
with a tested snapshot and a tested rollback path. That is an acceptable
homelab risk and an honest one, which is more than the original plan offered.
