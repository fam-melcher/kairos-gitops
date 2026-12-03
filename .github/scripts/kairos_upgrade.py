#!/usr/bin/env python3
"""Propose the next Kairos OS upgrade round for one cluster (ADR 0014).

Reads the one NodeOpUpgrade listed in clusters/<cluster>/upgrades/, finds the
newest stable Kairos release, takes the Hadron build that release ships for the
same variant, architecture and model, confirms that exact tag on Quay, and
shows the change that bumps the round to it, with the upstream release notes
in between (kairos_release_notes.py). Nothing is written without --apply.
Nothing here commits, pushes or talks to a cluster.

The new round is named after the image, hadron-<hadron>-<arch>-kairos-<kairos>-
k3s-<k3s>-<build> with dots as dashes (Image.round_name), and its nodeSelector
is pinned to the image's architecture. Names of the older form
<stem>-vX-Y-Z-k3s-vX-Y-Z are still read, never written.

Kairos, Hadron and k3s move together because one image carries all three. The
k3s build is the newest one within one minor of the current: Kubernetes
supports upgrading a minor at a time only, so a cluster two minors behind
reaches the newest one round by round. --hold-k3s-minor keeps the current
minor, for when the next one is not ready for the cluster's workloads.

How a Kairos release maps to a Hadron image:

- The Kairos release is the starting point. Its ISO assets are named by the
  Kairos SDK (sdk/versioneer/versioneer.go, BootableName):
      kairos-<flavor>-<flavorRelease>-<variant>-<arch>-<model>-<kairos>-k3s<k3s>.iso
  so the asset list is the release's own record of which Hadron release
  (flavorRelease) and which k3s builds it shipped. That Hadron release is not
  the Kairos version and not the newest Hadron tag: Kairos v4.4.0 ships Hadron
  v0.6.3 while Hadron v0.6.4 already exists.
- The image tag is not derived from the ISO name. The two spell the k3s part
  differently (`k3sv1.35.9+k3s1` against `k3s-v1.35.9-k3s1`), and for k0s they
  do not even agree on the build suffix. The image is the active Quay tag whose
  parsed components equal the asset's, and only a tag Quay returns is written.
"""

import argparse
import dataclasses
import difflib
import email.utils
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import kairos_release_notes

GITHUB_API = "https://api.github.com"
KAIROS_REPO = "kairos-io/kairos"
QUAY_API = "https://quay.io/api/v1"
TIMEOUT_SECONDS = 30
# Waits before the second and third attempt of a transient network failure.
RETRY_DELAYS = (3, 10)
PAGE_SIZE = 100

EXIT_REPO = 3
EXIT_UPSTREAM = 4
EXIT_UNAVAILABLE = 5
EXIT_API = 6

VERSION = r"v\d+\.\d+\.\d+"
IMAGE = re.compile(
    rf"(?P<registry>quay\.io)/(?P<repository>[a-z0-9_.-]+/[a-z0-9_.-]+):"
    rf"(?P<hadron>{VERSION})-(?P<variant>[a-z0-9]+)-(?P<arch>[a-z0-9]+)-(?P<model>[a-z0-9]+)"
    rf"-(?P<kairos>{VERSION})-k3s-(?P<k3s>{VERSION})-(?P<build>k3s\d+)"
)
# Round names before the Kairos version was part of them: <stem>-vX-Y-Z-k3s-vX-Y-Z.
OLD_ROUND_NAME = re.compile(
    r"(?P<stem>[a-z0-9]+(?:-[a-z0-9]+)*?)-(?P<hadron>v\d+-\d+-\d+)-k3s-(?P<k3s>v\d+-\d+-\d+)"
)


class Failure(Exception):
    exit_code = 1


class RepoStateError(Failure):
    """The repository holds something this tool will not edit on its own."""

    exit_code = EXIT_REPO


class UpstreamError(Failure):
    """Upstream answered, but its metadata does not identify one build."""

    exit_code = EXIT_UPSTREAM


class NoRoundListed(RepoStateError):
    """The upgrades directory lists no NodeOpUpgrade (ADR 0018 bootstrap)."""


class ImageUnavailable(Failure):
    """Quay answered, and the image is not there."""

    exit_code = EXIT_UNAVAILABLE


class ApiError(Failure):
    """GitHub or Quay could not be asked: network, HTTP or payload failure."""

    exit_code = EXIT_API

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def version_key(version):
    return tuple(int(part) for part in version[1:].split("."))


def minor_of(version):
    return ".".join(version.split(".")[:2])


def dashed(version):
    return version.replace(".", "-")


# --- network ----------------------------------------------------------------


def fetch_json(url):
    """GET a public JSON API. GITHUB_TOKEN is used when set, never required.

    A transient failure (network, a cut-off body, HTTP 5xx) is retried after
    each of RETRY_DELAYS; anything else, or the last attempt, raises ApiError.
    """
    for delay in (*RETRY_DELAYS, None):
        try:
            return _fetch_json_once(url)
        except ApiError as error:
            if delay is None or (error.status is not None and error.status < 500):
                raise
            print(f"warning: {error}; retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)


def _fetch_json_once(url):
    headers = {"Accept": "application/json", "User-Agent": "kairos-gitops/kairos_upgrade"}
    if url.startswith(GITHUB_API):
        headers["Accept"] = "application/vnd.github+json"
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        error.close()  # it holds the response body and, live, the connection
        hint = ""
        if url.startswith(GITHUB_API) and "Authorization" not in headers:
            if error.code in (403, 429):
                hint = " (unauthenticated GitHub API rate limit? set GITHUB_TOKEN)"
            elif error.code >= 500:
                hint = " (GitHub sometimes times out unauthenticated requests only; try GITHUB_TOKEN)"
        raise ApiError(f"{url}: HTTP {error.code} {error.reason}{hint}", status=error.code) from error
    except (urllib.error.URLError, OSError) as error:
        raise ApiError(f"{url}: {getattr(error, 'reason', error)}") from error
    except http.client.HTTPException as error:
        # IncompleteRead and friends: the connection dropped mid-body.
        raise ApiError(f"{url}: {type(error).__name__}: {error}") from error
    try:
        return json.loads(body)
    except ValueError as error:
        raise ApiError(f"{url}: response is not JSON") from error


# --- the round this repository holds ----------------------------------------


@dataclasses.dataclass(frozen=True)
class Image:
    registry: str
    repository: str
    hadron: str
    variant: str
    arch: str
    model: str
    kairos: str
    k3s: str
    build: str

    @classmethod
    def parse(cls, reference):
        match = IMAGE.fullmatch(reference)
        if not match:
            return None
        return cls(**match.groupdict())

    @property
    def flavor(self):
        return self.repository.rsplit("/", 1)[1]

    @property
    def tag(self):
        return (
            f"{self.hadron}-{self.variant}-{self.arch}-{self.model}"
            f"-{self.kairos}-k3s-{self.k3s}-{self.build}"
        )

    @property
    def round_name(self):
        """hadron-<hadron>-<arch>-kairos-<kairos>-k3s-<k3s>-<build>, dots as dashes."""
        if (self.variant, self.model) != ("standard", "generic"):
            raise RepoStateError(
                "the round name scheme covers standard-<arch>-generic images only; "
                f"{self.reference} is {self.variant}-{self.arch}-{self.model}"
            )
        return (
            f"hadron-{dashed(self.hadron)}-{self.arch}-kairos-{dashed(self.kairos)}"
            f"-k3s-{dashed(self.k3s)}-{self.build}"
        )

    @property
    def reference(self):
        return f"{self.registry}/{self.repository}:{self.tag}"

    def sort_key(self):
        return (version_key(self.kairos), version_key(self.k3s), int(self.build[3:]))


@dataclasses.dataclass(frozen=True)
class Round:
    upgrades_dir: str
    kustomization: str
    entry: str
    manifest: str
    name: str
    image: Image
    name_line: int
    image_line: int
    # False when the round came from git history because the directory lists
    # none: the change then adds the file instead of replacing one.
    listed: bool = True
    source: str = "kustomization"


def resource_entries(text):
    """The `resources:` list of a kustomization, or refuse anything unusual."""
    entries = []
    inside = False
    for line in text.splitlines():
        if re.fullmatch(r"resources:\s*", line):
            inside = True
            continue
        if not inside or not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.fullmatch(r"\s+-\s+(\S+)\s*", line)
        if item:
            entries.append(item.group(1))
        elif line[0].isspace():
            raise RepoStateError(f"kustomization.yaml: cannot read resources line {line!r}")
        else:
            inside = False
    return entries


def scalar_fields(text):
    """(section, key, value, line index) for every two-space-indented scalar."""
    fields = []
    section = None
    for index, line in enumerate(text.splitlines()):
        top = re.fullmatch(r"([A-Za-z][\w-]*):.*", line)
        if top:
            section = top.group(1)
            continue
        field = re.fullmatch(r"  ([A-Za-z][\w-]*):[ \t]+([^#\s]+)[ \t]*", line)
        if field:
            fields.append((section, field.group(1), field.group(2), index))
    return fields


def parse_round(upgrades_dir, kustomization, read_entry, where_kustomization):
    """The one NodeOpUpgrade a kustomization lists. `read_entry(entry)` returns
    a listed file's text, or None when it does not exist."""
    rounds = []
    for entry in resource_entries(kustomization):
        text = read_entry(entry)
        if text is not None and re.search(r"^kind:\s*NodeOpUpgrade\s*$", text, re.MULTILINE):
            rounds.append((entry, text))
    if not rounds:
        raise NoRoundListed(f"{where_kustomization} lists no NodeOpUpgrade")
    if len(rounds) > 1:
        names = ", ".join(entry for entry, _ in rounds)
        raise RepoStateError(f"{where_kustomization} lists {len(rounds)} NodeOpUpgrades ({names}); expected one")
    entry, manifest = rounds[0]
    where = os.path.join(upgrades_dir, entry)

    if re.search(r"^(---|\.\.\.)", manifest, re.MULTILINE):
        raise RepoStateError(f"{where}: more than one YAML document; edit it by hand")
    if not re.search(r"^apiVersion:\s*operator\.kairos\.io/v1alpha1\s*$", manifest, re.MULTILINE):
        raise RepoStateError(f"{where}: apiVersion is not operator.kairos.io/v1alpha1")
    if len(re.findall(r"^\s*image:", manifest, re.MULTILINE)) != 1:
        raise RepoStateError(f"{where}: expected exactly one image field")

    fields = scalar_fields(manifest)
    names = [f for f in fields if f[:2] == ("metadata", "name")]
    images = [f for f in fields if f[:2] == ("spec", "image")]
    if len(names) != 1 or len(images) != 1:
        raise RepoStateError(f"{where}: expected one plain metadata.name and one plain spec.image")
    name, name_line = names[0][2], names[0][3]
    reference, image_line = images[0][2], images[0][3]

    image = Image.parse(reference)
    if image is None:
        raise RepoStateError(
            f"{where}: spec.image {reference!r} is not a quay.io "
            "<hadron>-<variant>-<arch>-<model>-<kairos>-k3s-<k3s>-k3sN tag"
        )
    old_name = OLD_ROUND_NAME.fullmatch(name)
    if old_name is not None:
        if (old_name["hadron"], old_name["k3s"]) != (dashed(image.hadron), dashed(image.k3s)):
            raise RepoStateError(
                f"{where}: metadata.name {name!r} does not carry the versions in spec.image "
                f"(Hadron {image.hadron}, k3s {image.k3s})"
            )
    elif name != image.round_name:
        raise RepoStateError(
            f"{where}: metadata.name {name!r} is neither "
            "hadron-<hadron>-<arch>-kairos-<kairos>-k3s-<k3s>-k3sN matching spec.image "
            "nor the older <stem>-vX-Y-Z-k3s-vX-Y-Z"
        )
    if os.path.basename(entry) != f"{name}.yaml":
        raise RepoStateError(f"{where}: file name does not match metadata.name {name!r}")

    return Round(
        upgrades_dir=upgrades_dir,
        kustomization=kustomization,
        entry=entry,
        manifest=manifest,
        name=name,
        image=image,
        name_line=name_line,
        image_line=image_line,
    )


def read_kustomization(upgrades_dir):
    path = os.path.join(upgrades_dir, "kustomization.yaml")
    try:
        with open(path, encoding="utf-8") as handle:
            return path, handle.read()
    except OSError as error:
        raise RepoStateError(f"{path}: {error.strerror}") from error


def read_round(upgrades_dir):
    """The round the working tree lists."""
    path, kustomization = read_kustomization(upgrades_dir)

    def read_entry(entry):
        candidate = os.path.join(upgrades_dir, entry)
        if not os.path.isfile(candidate):
            return None
        with open(candidate, encoding="utf-8") as handle:
            return handle.read()

    return parse_round(upgrades_dir, kustomization, read_entry, path)


class Git:
    """Read-only access to this checkout's history."""

    def __init__(self, root):
        self.root = root

    def _run(self, *args, check=True):
        try:
            result = subprocess.run(
                ["git", "-C", self.root, *args], capture_output=True, text=True, check=False
            )
        except OSError as error:
            raise RepoStateError(f"git: {error}") from error
        if check and result.returncode != 0:
            raise RepoStateError(f"git {' '.join(args)}: {result.stderr.strip()}")
        return result

    def commits(self, path):
        """(sha, ISO committer date) of every commit touching `path`, newest first."""
        output = self._run("log", "--format=%H %cI", "--", path).stdout
        return [tuple(line.split(" ", 1)) for line in output.splitlines() if line.strip()]

    def show(self, sha, path):
        """A file's text at `sha`, or None when it does not exist there."""
        result = self._run("show", f"{sha}:{path}", check=False)
        return result.stdout if result.returncode == 0 else None


def rounds_in_history(git, root, upgrades_dir):
    """(Round, sha, date) for every commit touching the directory that lists a
    readable round, newest first. Unreadable states are skipped."""
    rel = os.path.relpath(upgrades_dir, root)
    found = []
    for sha, date in git.commits(rel):
        kustomization = git.show(sha, f"{rel}/kustomization.yaml")
        if kustomization is None:
            continue
        try:
            round_ = parse_round(
                upgrades_dir,
                kustomization,
                lambda entry: git.show(sha, f"{rel}/{os.path.normpath(entry)}"),
                f"{rel}/kustomization.yaml at {sha[:12]}",
            )
        except RepoStateError:
            continue
        found.append((round_, sha, date))
    return found


def current_round(root, upgrades_dir, git):
    """The listed round or, when the directory lists none, the newest one in
    git history (ADR 0018). Between rounds the directory is empty only once:
    after the switch to a persistent round, the next round re-adds the file."""
    try:
        return read_round(upgrades_dir)
    except NoRoundListed:
        pass
    history = rounds_in_history(git, root, upgrades_dir)
    if not history:
        raise RepoStateError(
            f"{upgrades_dir} lists no NodeOpUpgrade and its git history has none either, "
            "so nothing says what the nodes run"
        )
    _, kustomization = read_kustomization(upgrades_dir)
    round_, sha, _ = history[0]
    return dataclasses.replace(round_, kustomization=kustomization, listed=False, source=f"git {sha[:12]}")


# --- upstream: release, Hadron build, Quay ----------------------------------


def stable_releases(fetch):
    """The vX.Y.Z Kairos releases that are neither drafts nor pre-releases,
    oldest first.

    Not /releases/latest: that is the most recently created release, which a
    backport on an older line would become. Only the newest page is read —
    GitHub lists releases newest first, and the full history is dozens of pages
    of release candidates.
    """
    releases = fetch(f"{GITHUB_API}/repos/{KAIROS_REPO}/releases?per_page={PAGE_SIZE}")
    if not isinstance(releases, list):
        raise ApiError("GitHub releases: expected a list")
    stable = [
        release
        for release in releases
        if not release.get("draft")
        and not release.get("prerelease")
        and re.fullmatch(VERSION, str(release.get("tag_name", "")))
    ]
    if not stable:
        raise UpstreamError(f"{KAIROS_REPO} has no stable vX.Y.Z release")
    return sorted(stable, key=lambda release: version_key(release["tag_name"]))


def latest_stable_release(fetch):
    return stable_releases(fetch)[-1]


@dataclasses.dataclass(frozen=True)
class Build:
    hadron: str
    k3s: str
    build: str
    asset: str


def asset_builds(release, current):
    """Every Hadron build a Kairos release ships for the current image's
    flavor, variant, architecture and model."""
    kairos = release["tag_name"]
    asset_name = re.compile(
        rf"kairos-{re.escape(current.flavor)}-(?P<hadron>{VERSION})"
        rf"-{re.escape(current.variant)}-{re.escape(current.arch)}-{re.escape(current.model)}"
        rf"-{re.escape(kairos)}-k3s(?P<k3s>{VERSION})\+(?P<build>k3s\d+)\.iso"
    )
    builds = []
    for asset in release.get("assets") or []:
        match = asset_name.fullmatch(str(asset.get("name", "")))
        if match:
            builds.append(Build(match["hadron"], match["k3s"], match["build"], asset["name"]))
    return builds


def next_minor(minor):
    major, number = minor.split(".")
    return f"{major}.{int(number) + 1}"


def build_for(release, current, hold_minor=False):
    """The Hadron build a Kairos release ships for the current image's line:
    the newest k3s build on the current minor or, unless held, the next one."""
    kairos = release["tag_name"]
    builds = asset_builds(release, current)
    line = f"{current.flavor} {current.variant} {current.arch} {current.model} k3s"
    if not builds:
        raise UpstreamError(
            f"Kairos {kairos} publishes no {line} ISO, so it does not say which "
            f"{current.flavor} release it ships for this line"
        )
    hadrons = sorted({build.hadron for build in builds}, key=version_key)
    if len(hadrons) > 1:
        raise UpstreamError(
            f"Kairos {kairos} publishes {line} ISOs for {current.flavor} {', '.join(hadrons)}; "
            "expected one"
        )
    minor = minor_of(current.k3s)
    allowed = {minor} if hold_minor else {minor, next_minor(minor)}
    candidates = [build for build in builds if minor_of(build.k3s) in allowed]
    if not candidates:
        shipped = ", ".join(shipped_minors(builds))
        reachable = " or ".join(sorted(allowed, key=lambda m: version_key(m + ".0")))
        raise UpstreamError(
            f"Kairos {kairos} ships k3s {shipped} for {line}, nothing on {reachable}. "
            "Kubernetes upgrades one minor at a time, so no single round gets there."
        )
    return max(candidates, key=lambda b: (version_key(b.k3s), int(b.build[3:])))


def shipped_minors(builds):
    return sorted({minor_of(b.k3s) for b in builds}, key=lambda m: version_key(m + ".0"))


@dataclasses.dataclass(frozen=True)
class Verified:
    image: Image
    digest: str
    pushed: str


def verify_on_quay(fetch, current, kairos, build):
    """The active Quay tag for this build, or ImageUnavailable.

    Asks for the exact tag (specificTag). Quay ignores filterTag on this
    repository and lists every tag, over a thousand of them."""
    wanted = f"{build.hadron}-{current.variant}-{current.arch}-{current.model}-{kairos}-k3s-{build.k3s}-{build.build}"
    query = urllib.parse.urlencode({"onlyActiveTags": "true", "specificTag": wanted})
    url = f"{QUAY_API}/repository/{current.repository}/tag/?{query}"
    try:
        data = fetch(url)
    except ApiError as error:
        if error.status == 404:
            raise ImageUnavailable(f"quay.io/{current.repository} does not exist") from error
        raise
    tags = data.get("tags") if isinstance(data, dict) else None
    if not isinstance(tags, list):
        raise ApiError(f"{url}: expected a tags list")
    matches = [tag for tag in tags if isinstance(tag, dict) and tag.get("name") == wanted]

    reference = f"{current.registry}/{current.repository}:{wanted}"
    if not matches:
        raise ImageUnavailable(f"{reference} is not an active tag on Quay")
    digest = matches[0].get("manifest_digest")
    if not digest:
        raise ApiError(f"{reference}: Quay returned the tag without a manifest digest")
    pushed = ""
    try:
        pushed = email.utils.parsedate_to_datetime(matches[0]["last_modified"]).date().isoformat()
    except (KeyError, TypeError, ValueError):
        pass
    image = Image.parse(reference)
    if image is None:
        raise UpstreamError(f"{reference} does not parse back as an image this tool can write")
    return Verified(image=image, digest=digest, pushed=pushed)


# --- the change -------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Change:
    old_path: str
    new_path: str
    kustomization_path: str
    old_manifest: str
    new_manifest: str
    old_kustomization: str
    new_kustomization: str


def header(current, verified, release_url, replacing=True):
    target = verified.image
    pushed = f", pushed {verified.pushed}" if verified.pushed else ""
    old_minor, new_minor = minor_of(current.k3s), minor_of(target.k3s)
    kairos = (
        f"Kairos {current.kairos} -> {target.kairos}"
        if current.kairos != target.kairos
        else f"Kairos {target.kairos} (unchanged)"
    )
    minor_change = old_minor != new_minor
    k3s = f"k3s {current.k3s} -> {target.k3s}" + (
        f" (Kubernetes {old_minor} -> {new_minor})." if minor_change else " (same minor)."
    )
    minor_check = (
        [f"#   - workloads checked against Kubernetes {new_minor} API removals"] if minor_change else []
    )
    return "\n".join(
        [
            f"# Upgrade round: {kairos}, {k3s}",
            f"# {target.flavor.capitalize()} {target.hadron} is the build Kairos {target.kairos} ships: {release_url}",
            "#",
            "# Verified by .github/scripts/kairos_upgrade.py:",
            f"#   - quay.io tag exists{pushed},",
            f"#     digest {verified.digest}",
            f"#   - the newest k3s build on the {new_minor} line in that release",
            "#",
            "# Still to do before merging (docs/runbooks/node-upgrade.md):",
            "#   - the previous round has finished; merging this prunes its object"
            if replacing
            else "#   - no round is running (this adds the round file; nothing is pruned)",
            "#   - image pre-pulled on every node",
            "#   - etcd snapshot taken and copied off-node",
            "#   - all nodes Ready, etcd reporting healthy members",
            "#   - paired kairos-configs pull request bumping scripts/build-iso.sh",
        ]
        + minor_check
    )


def replace_value(line, old, new):
    if line.count(old) != 1:
        raise RepoStateError(f"cannot replace {old!r} in line {line!r}")
    return line.replace(old, new)


def set_arch_selector(lines, arch):
    """`lines` with kubernetes.io/arch: <arch> under spec.nodeSelector.matchLabels.

    Inserts the label after the last existing one; keeps a matching one; refuses
    a different arch or any nodeSelector that is not the plain matchLabels form.
    """
    starts = [i for i, line in enumerate(lines) if line == "  nodeSelector:"]
    if len(starts) != 1 or len(lines) < starts[0] + 3 or lines[starts[0] + 1] != "    matchLabels:":
        raise RepoStateError("spec.nodeSelector is not a plain matchLabels map; edit it by hand")
    first = starts[0] + 2

    def filler(line):
        return not line.strip() or line.lstrip().startswith("#")

    # The map ends at the first real line indented less than its labels; blank
    # and comment lines do not end it, so a label after one is not missed.
    boundary = first
    while boundary < len(lines) and (filler(lines[boundary]) or lines[boundary].startswith("      ")):
        boundary += 1
    end = boundary
    while end > first and filler(lines[end - 1]):
        end -= 1
    labels = lines[first:end]
    if not labels or not all(re.fullmatch(r"      [\w./-]+:[ \t]+\S.*", line) for line in labels):
        raise RepoStateError("spec.nodeSelector.matchLabels is not a plain label map; edit it by hand")
    for line in labels:
        key, value = line.strip().split(":", 1)
        if key == "kubernetes.io/arch":
            if value.strip().strip("\"'") != arch:
                raise RepoStateError(
                    f"spec.nodeSelector pins kubernetes.io/arch to {value.strip()}, "
                    f"but the target image is {arch}; edit it by hand"
                )
            return lines
    return lines[:end] + [f"      kubernetes.io/arch: {arch}"] + lines[end:]


def plan_change(round_, verified, release_url):
    """The edit that moves the round to `verified`, or None when already there."""
    current, target = round_.image, verified.image
    if target.reference == current.reference:
        return None
    if target.sort_key() <= current.sort_key():
        raise RepoStateError(
            f"{round_.entry} targets {current.reference}, which is not older than the "
            f"latest verified {target.reference}; refusing to move it"
        )
    new_name = target.round_name
    if new_name == round_.name:
        raise RepoStateError(
            f"the new round would reuse the name {new_name!r}. A reused name is a spec "
            "update, not a new round (ADR 0014); choose the name by hand."
        )
    new_entry = os.path.join(os.path.dirname(round_.entry), f"{new_name}.yaml")
    new_path = os.path.join(round_.upgrades_dir, new_entry)
    if os.path.exists(new_path):
        raise RepoStateError(f"{new_path} already exists")

    lines = round_.manifest.splitlines()
    lines[round_.name_line] = replace_value(lines[round_.name_line], round_.name, new_name)
    lines[round_.image_line] = replace_value(lines[round_.image_line], current.reference, target.reference)
    lines = set_arch_selector(lines, target.arch)
    body_start = next(i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#"))
    new_manifest = header(current, verified, release_url, round_.listed) + "\n" + "\n".join(lines[body_start:]) + "\n"

    if round_.listed:
        new_kustomization = replace_entry(round_.kustomization, round_.entry, new_entry)
    else:
        new_kustomization = append_entry(round_.kustomization, new_entry)

    return Change(
        old_path=os.path.join(round_.upgrades_dir, round_.entry) if round_.listed else None,
        new_path=new_path,
        kustomization_path=os.path.join(round_.upgrades_dir, "kustomization.yaml"),
        old_manifest=round_.manifest if round_.listed else "",
        new_manifest=new_manifest,
        old_kustomization=round_.kustomization,
        new_kustomization=new_kustomization,
    )


def replace_entry(kustomization, old_entry, new_entry):
    entry_lines = [
        i
        for i, line in enumerate(kustomization.splitlines())
        if re.fullmatch(rf"\s+-\s+{re.escape(old_entry)}\s*", line)
    ]
    if len(entry_lines) != 1:
        raise RepoStateError(f"kustomization.yaml lists {old_entry} {len(entry_lines)} times")
    lines = kustomization.splitlines()
    lines[entry_lines[0]] = replace_value(lines[entry_lines[0]], old_entry, new_entry)
    return "\n".join(lines) + ("\n" if kustomization.endswith("\n") else "")


def append_entry(kustomization, entry):
    """Add `entry` as the last item of `resources:`, which must be the file's
    last key so that appending is all it takes."""
    lines = kustomization.rstrip("\n").splitlines()
    starts = [i for i, line in enumerate(lines) if re.fullmatch(r"resources:\s*", line)]
    if len(starts) != 1:
        raise RepoStateError("kustomization.yaml: expected one resources: list")
    if any(re.match(r"[A-Za-z]", line) for line in lines[starts[0] + 1 :]):
        raise RepoStateError("kustomization.yaml: resources: is not the last key; add the round by hand")
    return "\n".join(lines + [f"  - {entry}"]) + "\n"


def render_diff(change, root):
    def rel(path):
        return os.path.relpath(path, root)

    parts = []
    for old, new, old_path, new_path in (
        (change.old_manifest, change.new_manifest, change.old_path, change.new_path),
        (change.old_kustomization, change.new_kustomization, change.kustomization_path, change.kustomization_path),
    ):
        parts.extend(
            difflib.unified_diff(
                old.splitlines(keepends=True),
                new.splitlines(keepends=True),
                fromfile=f"a/{rel(old_path)}" if old_path else "/dev/null",
                tofile=f"b/{rel(new_path)}",
            )
        )
    return "".join(parts)


def apply_change(change):
    with open(change.new_path, "x", encoding="utf-8") as handle:
        handle.write(change.new_manifest)
    with open(change.kustomization_path, "w", encoding="utf-8") as handle:
        handle.write(change.new_kustomization)
    if change.old_path:
        os.remove(change.old_path)


# --- command line -----------------------------------------------------------


def run(args, fetch, out):
    upgrades_dir = os.path.join(args.root, "clusters", args.cluster, "upgrades")
    if not os.path.isdir(upgrades_dir):
        raise RepoStateError(f"{upgrades_dir} does not exist")

    round_ = current_round(args.root, upgrades_dir, Git(args.root))
    rel_manifest = os.path.relpath(os.path.join(upgrades_dir, round_.entry), args.root)
    print(f"current:  {round_.image.reference}", file=out)
    where = "" if round_.listed else f", not listed; last round in {round_.source}"
    print(f"          ({rel_manifest}{where})", file=out)

    releases = stable_releases(fetch)
    release = releases[-1]
    release_url = release.get("html_url") or f"https://github.com/{KAIROS_REPO}/releases/tag/{release['tag_name']}"
    print(f"kairos:   {release['tag_name']}, latest stable release ({release_url})", file=out)

    build = build_for(release, round_.image, hold_minor=args.hold_k3s_minor)
    print(f"hadron:   {build.hadron}, k3s {build.k3s}+{build.build} (from asset {build.asset})", file=out)
    later = [m for m in shipped_minors(asset_builds(release, round_.image)) if version_key(m + ".0") > version_key(minor_of(build.k3s) + ".0")]
    if later:
        print(f"          k3s {', '.join(later)} also shipped; a later round, one minor at a time", file=out)

    verified = verify_on_quay(fetch, round_.image, release["tag_name"], build)
    pushed = f", pushed {verified.pushed}" if verified.pushed else ""
    print(f"quay:     {verified.image.reference}", file=out)
    print(f"          active tag, {verified.digest}{pushed}", file=out)

    change = plan_change(round_, verified, release_url)
    if change is None:
        print("result:   up to date, nothing to change", file=out)
        return 0

    print("result:   update available\n", file=out)
    notes = kairos_release_notes.release_notes(fetch, releases, round_.image, verified.image, ApiError)
    print(notes, file=out)
    if args.notes:
        with open(args.notes, "w", encoding="utf-8") as handle:
            handle.write(notes)
        print(f"notes:    written to {args.notes}\n", file=out)
    print(render_diff(change, args.root), file=out)
    action = "rename:  " if change.old_path else "add:     "
    print(f"{action} {rel_manifest if change.old_path else ''}{' -> ' if change.old_path else ''}{os.path.relpath(change.new_path, args.root)}", file=out)
    if not args.apply:
        print("dry run:  nothing written; re-run with --apply to write this change", file=out)
        return 0
    apply_change(change)
    print("applied:  files written; review, then open the pull request by hand", file=out)
    return 0


def main(argv=None, fetch=fetch_json, out=sys.stdout, err=sys.stderr):
    parser = argparse.ArgumentParser(
        description="Propose the next Kairos OS upgrade round (NodeOpUpgrade) for one cluster."
    )
    parser.add_argument("--cluster", required=True, help="cluster directory under clusters/, e.g. k8s-prod")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the change to the working tree (default: dry run, print it only)",
    )
    parser.add_argument(
        "--hold-k3s-minor",
        action="store_true",
        help="stay on the current k3s minor instead of moving up to the next one",
    )
    parser.add_argument(
        "--notes",
        metavar="FILE",
        help="also write the release notes summary to FILE as Markdown, e.g. for the pull request",
    )
    parser.add_argument(
        "--root",
        default=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        help="repository root (default: the checkout this script lives in)",
    )
    args = parser.parse_args(argv)
    try:
        return run(args, fetch, out)
    except Failure as failure:
        print(f"error: {failure}", file=err)
        return failure.exit_code


if __name__ == "__main__":
    sys.exit(main())
