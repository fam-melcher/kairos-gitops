"""What changes between the current upgrade round and the proposed one.

Built for kairos_upgrade.py. Everything here is extracted from upstream release
notes by fixed rules, never written by a model:

- Kairos: the breaking, important, security, upgrade and deprecation sections of every
  stable release after the current one, up to the target.
- Hadron: the non-bot changes of every release in that range, and the shipped
  component versions of the target against the current release.
- k3s: the warning and important notices of every stable release in that
  range, the embedded component versions of the target against the current
  release, and a pointer to the Kubernetes changelog when the minor changes.

The notes are advice for the reviewer. A note that cannot be fetched is named
as missing; it never decides whether the round is proposed.
"""

import re
import urllib.parse

GITHUB_API = "https://api.github.com"
HADRON_REPO = "kairos-io/hadron"
K3S_REPO = "k3s-io/k3s"
KUBERNETES_CHANGELOG = "https://github.com/kubernetes/kubernetes/blob/master/CHANGELOG/CHANGELOG-{minor}.md"

VERSION = re.compile(r"v\d+\.\d+\.\d+")
K3S_TAG = re.compile(r"(?P<version>v\d+\.\d+\.\d+)\+(?P<build>k3s\d+)")
KAIROS_SECTION = re.compile(r"breaking|important|security|upgrade|deprecat", re.IGNORECASE)
# What makes a Kairos release need a human: everything above except security.
KAIROS_BLOCKING = re.compile(r"breaking|important|upgrade|deprecat", re.IGNORECASE)
# What a Hadron release needs a human to read, beyond its change list.
HADRON_SECTION = re.compile(r"highlight|breaking|known issue|heads-up|important|upgrade|deprecat", re.IGNORECASE)
# Upstream renames of Hadron components; extend when Hadron renames more.
HADRON_RENAMES = {
    "kernel": "linux",
    "jsonc": "json-c",
    "xzutils": "xz",
    "iconv": "libiconv",
    "seccomp": "libseccomp",
    "fts": "musl-fts",
    "open-scsi": "openscsi",
    "openvm-tools": "open-vm-tools",
    "qemu-agent": "qemu",
    "pkgconfig": "pkgconf",
    "libnetfilter-conntrack": "libnetfilter_conntrack",
    "libnetfilter-cthelper": "libnetfilter_cthelper",
    "libnetfilter-cttimeout": "libnetfilter_cttimeout",
    "libnetfilter-queue": "libnetfilter_queue",
}
BOT_AUTHOR = re.compile(r" by @(renovate|dependabot|github-actions)\[bot\]")
PULL_REQUEST = re.compile(r"^[*-] (?P<title>.+?) by @\S+ in https://github\.com/\S+/pull/(?P<number>\d+)\s*$")
ADMONITION = re.compile(r"^>\s*\[!(WARNING|IMPORTANT|CAUTION)\]\s*$", re.IGNORECASE)
LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")


def version_key(version):
    return tuple(int(part) for part in version[1:].split("."))


def minor_of(version):
    return ".".join(version.split(".")[:2])


# --- markdown ---------------------------------------------------------------


def sections(body, wanted):
    """(heading, text) for each heading matching `wanted`, up to the next
    heading of any level: Kairos puts `## Kairos changes` straight under
    `# Important changes`, and it is not part of it."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    found = []
    for index, line in enumerate(lines):
        heading = re.fullmatch(r"(#{1,6})\s+(.+?)\s*#*\s*", line)
        if not heading or not wanted.search(heading.group(2)):
            continue
        end = next(
            (later for later in range(index + 1, len(lines)) if re.match(r"#{1,6}\s", lines[later])),
            len(lines),
        )
        text = "\n".join(lines[index + 1 : end]).strip()
        if text:
            found.append((heading.group(2), text))
    return found


def section_block(body, wanted):
    """(heading, text) for each heading matching `wanted`, up to the next
    heading of the same or a higher level, so `###` sub-sections stay inside."""
    lines = (body or "").replace("\r\n", "\n").split("\n")
    found = []
    for index, line in enumerate(lines):
        heading = re.fullmatch(r"(#{1,6})\s+(.+?)\s*#*\s*", line)
        if not heading or not wanted.search(heading.group(2)):
            continue
        level = len(heading.group(1))
        end = next(
            (
                later
                for later in range(index + 1, len(lines))
                if re.match(rf"#{{1,{level}}}\s", lines[later])
            ),
            len(lines),
        )
        text = "\n".join(lines[index + 1 : end]).strip()
        if text:
            found.append((heading.group(2), text))
    return found


def blocking_sections(body):
    """Headings of a Kairos release's breaking, important, upgrade or
    deprecation sections."""
    return [heading for heading, _ in sections(body, KAIROS_BLOCKING)]


def table_rows(text):
    """{first cell: second cell} for every two-or-more-column table row,
    header and separator rows left out, markdown links reduced to their text."""
    rows = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("|") or re.fullmatch(r"[-:\s|]+", line):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        name, value = LINK.sub(r"\1", cells[0]), LINK.sub(r"\1", cells[1])
        if (name.lower(), value.lower()) not in (("component", "version"), ("name", "version")):
            rows[name] = value
    return rows


def component_diff(old, new):
    lines = []
    renamed = {
        name: HADRON_RENAMES[name]
        for name in old
        if name in HADRON_RENAMES and name not in new and HADRON_RENAMES[name] in new and HADRON_RENAMES[name] not in old
    }
    for name in sorted(set(old) | set(new), key=str.lower):
        if name in renamed:
            label, after = f"{name} -> {renamed[name]}", new[renamed[name]]
            lines.append(f"- {label}: {old[name]} -> {after}" if old[name] != after else f"- {label}: {after}")
        elif name in renamed.values():
            continue
        elif name not in new:
            lines.append(f"- {name}: removed (was {old[name]})")
        elif name not in old:
            lines.append(f"- {name}: added, {new[name]}")
        elif old[name] != new[name]:
            lines.append(f"- {name}: {old[name]} -> {new[name]}")
    return lines


def admonitions(body):
    """The text of each `> [!WARNING]`-style block, joined into one line."""
    found = []
    block = None
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        if ADMONITION.match(line):
            block = []
            found.append(block)
        elif block is not None and line.startswith(">"):
            text = line[1:].strip()
            if text:
                block.append(text)
        else:
            block = None
    return [" ".join(lines) for lines in found if lines]


def pull_requests(text):
    """Non-bot bullet changes, shortened to `title (#number)`, and how many
    bot changes were left out."""
    kept, bots = [], 0
    for line in text.splitlines():
        if not re.match(r"[*-] ", line):
            continue
        if BOT_AUTHOR.search(line):
            bots += 1
            continue
        match = PULL_REQUEST.match(line)
        kept.append(f"- {match['title']} (#{match['number']})" if match else f"- {line[2:].strip()}")
    return kept, bots


# --- per project ------------------------------------------------------------


def kairos_notes(releases, current, target):
    """`releases` is the stable Kairos list kairos_upgrade.py already read."""
    if current == target:
        return []
    lines = [f"## Kairos {current} -> {target}", ""]
    in_range = sorted(
        (r for r in releases if version_key(current) < version_key(r["tag_name"]) <= version_key(target)),
        key=lambda r: version_key(r["tag_name"]),
    )
    known = {r["tag_name"] for r in releases}
    if current not in known and not any(version_key(r["tag_name"]) <= version_key(current) for r in releases):
        lines += [f"Releases between {current} and the oldest one listed were not read.", ""]
    for release in in_range:
        tag = release["tag_name"]
        url = release.get("html_url") or f"https://github.com/kairos-io/kairos/releases/tag/{tag}"
        found = sections(release.get("body"), KAIROS_SECTION)
        if not found:
            lines += [f"### {tag}", "", f"No breaking or important section. Full notes: {url}", ""]
            continue
        lines += [f"### {tag}", ""]
        for heading, text in found:
            lines += [f"**{heading}**", "", text, ""]
        lines += [f"Full notes: {url}", ""]
    return lines


def hadron_notes(fetch, current, target):
    if current == target:
        return []
    lines = [f"## Hadron {current} -> {target}", ""]
    releases = fetch(f"{GITHUB_API}/repos/{HADRON_REPO}/releases?per_page=100")
    stable = {
        r["tag_name"]: r
        for r in releases
        if isinstance(r, dict)
        and not r.get("draft")
        and not r.get("prerelease")
        and VERSION.fullmatch(str(r.get("tag_name", "")))
    }
    for tag in sorted(stable, key=version_key):
        if not version_key(current) < version_key(tag) <= version_key(target):
            continue
        body = stable[tag].get("body")
        changed = sections(body, re.compile(r"what'?s changed", re.IGNORECASE))
        lines += [f"### {tag}", ""]
        bots = 0
        if changed:
            kept, bots = pull_requests(changed[0][1])
            lines += kept or ["- no changes other than dependency bots"]
        noted = section_block(body, HADRON_SECTION)
        if not changed and not noted:
            url = stable[tag].get("html_url") or f"https://github.com/{HADRON_REPO}/releases/tag/{tag}"
            lines.append(f"- no change list in the release notes; see {url}")
        if bots:
            lines.append(f"- and {bots} dependency-bot updates")
        lines.append("")
        for heading, text in noted:
            lines += [f"**{heading}**", "", text, ""]
    if current in stable and target in stable:
        old = component_table(stable[current].get("body"))
        new = component_table(stable[target].get("body"))
        diff = component_diff(old, new)
        lines += [f"### Shipped components, {current} -> {target}", ""]
        lines += diff or ["- no component version changed"]
        lines.append("")
    else:
        lines += ["Component versions not compared: a release was not in the newest 100.", ""]
    return lines


def component_table(body):
    """Every table after the `Shipped components` heading: the tables sit
    under their own category headings, one level up and down from it."""
    match = re.search(r"^#{1,6}\s.*shipped components.*$", body or "", re.IGNORECASE | re.MULTILINE)
    return table_rows(body[match.end() :]) if match else {}


def k3s_tags(fetch, minor):
    """Stable k3s tags on one minor, as ((version), build number, tag)."""
    refs = fetch(f"{GITHUB_API}/repos/{K3S_REPO}/git/matching-refs/tags/{minor}.")
    tags = []
    for ref in refs if isinstance(refs, list) else []:
        name = str(ref.get("ref", "")).removeprefix("refs/tags/")
        match = K3S_TAG.fullmatch(name)
        if match:
            tags.append((version_key(match["version"]), int(match["build"][3:]), name))
    return sorted(tags)


def k3s_body(fetch, tag, api_error):
    """A k3s release's notes, or None while the tag has no release page yet."""
    try:
        release = fetch(f"{GITHUB_API}/repos/{K3S_REPO}/releases/tags/{urllib.parse.quote(tag, safe='')}")
    except api_error as error:
        if getattr(error, "status", None) == 404:
            return None
        raise
    return release.get("body")


def k3s_notes(fetch, current, target, api_error=Exception):
    """`current` and `target` are full k3s tags, e.g. v1.35.8+k3s1.

    Notices come from the target minor's releases up to the target only: a
    later patch on the old minor carries fixes the new minor already has."""
    if current == target:
        return []
    old, new = K3S_TAG.fullmatch(current), K3S_TAG.fullmatch(target)
    old_key = (version_key(old["version"]), int(old["build"][3:]))
    new_key = (version_key(new["version"]), int(new["build"][3:]))
    old_minor, new_minor = minor_of(old["version"]), minor_of(new["version"])
    lines = [f"## k3s {current} -> {target}", ""]
    if old_minor != new_minor:
        lines += [
            f"**Kubernetes minor upgrade, {old_minor} -> {new_minor}.** Read the urgent upgrade "
            f"notes and API removals: {KUBERNETES_CHANGELOG.format(minor=new_minor[1:])}",
            "",
        ]
    notices, unpublished = {}, []  # text -> tags; k3s repeats a notice on every patch
    for _, _, tag in (t for t in k3s_tags(fetch, new_minor) if old_key < t[:2] <= new_key):
        body = k3s_body(fetch, tag, api_error)
        if body is None:
            unpublished.append(tag)
        for text in admonitions(body):
            notices.setdefault(text, []).append(tag)
    lines += [f"- {', '.join(tags)}: {text}" for text, tags in notices.items()] or [
        "- no warning or important notices"
    ]
    if unpublished:
        lines.append(f"- no release page for {', '.join(unpublished)}")
    lines.append("")
    old_body, new_body = k3s_body(fetch, current, api_error), k3s_body(fetch, target, api_error)
    lines += [f"### Embedded components, {current} -> {target}", ""]
    if old_body is None or new_body is None:
        lines.append("- not compared: a release page is missing")
    else:
        lines += component_diff(k3s_components(old_body), k3s_components(new_body)) or [
            "- no component version changed"
        ]
    lines += ["", f"Full notes: https://github.com/{K3S_REPO}/releases/tag/{urllib.parse.quote(target)}", ""]
    return lines


def k3s_components(body):
    found = sections(body, re.compile(r"embedded component versions", re.IGNORECASE))
    return table_rows(found[0][1]) if found else {}


# --- all of it --------------------------------------------------------------


def release_notes(fetch, kairos_releases, current, target, api_error):
    """Markdown for the reviewer. `current` and `target` are kairos_upgrade
    Images; `api_error` is the exception type a failed fetch raises."""
    def step(name, old, new):
        return f"{name} {old} -> {new}" if old != new else f"{name} {new} (unchanged)"

    title = ", ".join(
        [
            step("Kairos", current.kairos, target.kairos),
            step(target.flavor.capitalize(), current.hadron, target.hadron),
            step("k3s", current.k3s, target.k3s),
        ]
    )
    lines = [f"# {title}", ""]
    parts = (
        ("Kairos", lambda: kairos_notes(kairos_releases, current.kairos, target.kairos)),
        ("Hadron", lambda: hadron_notes(fetch, current.hadron, target.hadron)),
        (
            "k3s",
            lambda: k3s_notes(fetch, f"{current.k3s}+{current.build}", f"{target.k3s}+{target.build}", api_error),
        ),
    )
    for name, part in parts:
        try:
            lines += part()
        except (api_error, KeyError, TypeError, AttributeError) as error:
            lines += [f"## {name}", "", f"Release notes not read: {error}", ""]
    return "\n".join(lines).rstrip() + "\n"
