#!/usr/bin/env python3
"""Tests for kairos_upgrade.py. Offline: every upstream response is a fixture.

Run: python3 .github/scripts/kairos_upgrade_test.py

The manifests below are strings, not .yaml files, on purpose: nodeop-guard reads
every changed YAML file in a pull request, and a fixture NodeOpUpgrade on disk
would count as a node operation.
"""

import dataclasses
import http.client
import io
import os
import re
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

import kairos_release_notes as notes
import kairos_upgrade as ku

CURRENT_TAG = "v0.5.1-standard-amd64-generic-v4.3.0-k3s-v1.35.8-k3s1"
# One k3s minor up: v4.4.0 also ships v1.35.9 and v1.37.1 for this line.
TARGET_TAG = "v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.36.5-k3s1"
SAME_MINOR_TAG = "v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.35.9-k3s1"
TWO_MINORS_TAG = "v0.6.3-standard-amd64-generic-v4.4.0-k3s-v1.37.1-k3s1"
TARGET_DIGEST = "sha256:a30af62216bfd184f9053dfdb03d68b9dc8afde167e38360acfab7dc462d6577"

MANIFEST = f"""\
# Upgrade round: Kairos v4.1.2 -> v4.3.0, k3s v1.35.5 -> v1.35.8 (same minor).
#
# Checked before opening this pull request:
#   - etcd snapshot taken and copied off-node
apiVersion: operator.kairos.io/v1alpha1
kind: NodeOpUpgrade
metadata:
  name: hadron-prod-v0-5-1-k3s-v1-35-8
  namespace: kairos-system
spec:
  image: quay.io/kairos/hadron:{CURRENT_TAG}
  nodeSelector:
    matchLabels:
      kairos.io/managed: "true"
  # One node at a time (ADR 0014).
  concurrency: 1
  stopOnFailure: true
"""

KUSTOMIZATION = """\
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

resources:
  - namespace.yaml
  # One NodeOpUpgrade is listed here while a round is running.
  - hadron-prod-v0-5-1-k3s-v1-35-8.yaml
"""

NAMESPACE = """\
apiVersion: v1
kind: Namespace
metadata:
  name: kairos-system
"""


def release(tag, assets=(), draft=False, prerelease=False, body="", repo="kairos-io/kairos"):
    return {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "assets": [{"name": name} for name in assets],
        "body": body,
    }


def hadron_body(changes, components):
    rows = "\n".join(f"| {name} | {version} |" for name, version in components.items())
    return (
        "## What's Changed\n" + changes + "\n\n## \U0001f4e6 Shipped components\n\n"
        "# Hadron components\n\n### Kernel And Boot\n\n| Component | Version |\n|---|---|\n" + rows + "\n"
    )


HADRON_RELEASES = [
    release("v0.6.4", body=hadron_body("* fix: newer than Kairos ships by @a in https://github.com/kairos-io/hadron/pull/770", {}), repo="kairos-io/hadron"),
    release(
        "v0.6.3",
        body=hadron_body(
            "* Update updatecli/updatecli-action action to v3.10.0 by @renovate[bot] in https://github.com/kairos-io/hadron/pull/765\n"
            "* fix(musl): patch the regcomp overflows by @ci-robbot in https://github.com/kairos-io/hadron/pull/766",
            {"linux": "6.18.4", "systemd": "262.1", "openssl": "3.6.5"},
        ),
        repo="kairos-io/hadron",
    ),
    release("v0.6.0-rc1", prerelease=True, repo="kairos-io/hadron"),
    release(
        "v0.5.1",
        body=hadron_body("* feat: x by @b in https://github.com/kairos-io/hadron/pull/700", {"linux": "6.12.9", "systemd": "262.1", "grub": "2.12"}),
        repo="kairos-io/hadron",
    ),
]


def k3s_body(version, kubernetes, warning=""):
    admonition = f"> [!WARNING]\n> {warning}\n\n" if warning else ""
    return (
        f"<!-- {version} -->\n\n{admonition}This release updates Kubernetes to {kubernetes}.\n\n"
        "## Embedded Component Versions\n| Component | Version |\n|---|---|\n"
        f"| Kubernetes | [{kubernetes}](https://example/{kubernetes}) |\n| Traefik | [v3.7.8](https://example) |\n\n## Helpful Links\n"
    )


K3S_RELEASES = {
    "v1.35.8+k3s1": k3s_body("v1.35.8+k3s1", "v1.35.8"),
    "v1.35.9+k3s1": k3s_body("v1.35.9+k3s1", "v1.35.9"),
    "v1.36.0+k3s1": k3s_body("v1.36.0+k3s1", "v1.36.0"),
    "v1.36.4+k3s1": k3s_body("v1.36.4+k3s1", "v1.36.4", "This release upgrades Traefik chart to v40.x."),
    "v1.36.5+k3s1": k3s_body("v1.36.5+k3s1", "v1.36.5", "This release upgrades Traefik chart to v40.x."),
    "v1.37.1+k3s1": k3s_body("v1.37.1+k3s1", "v1.37.1"),
}
K3S_TAGS = list(K3S_RELEASES) + ["v1.36.0-rc1+k3s1", "v1.36.6+k3s1"]


# Release note bodies, trimmed from the real ones.
V440_BODY = """\
# Breaking changes

 - immucore now fails the boot when the persistent state binds cannot be mounted.

# Important changes

 - CIS Level 1 hardening is on by default in kairos-init images.

## Kairos changes
- fix(immucore): do not wait a second before the first mount attempt by @ci-robbot in [#4457](https://github.com/kairos-io/kairos/pull/4457)
"""


# Asset names as Kairos v4.4.0 publishes them (trimmed).
V440_ASSETS = [
    "checksums.txt",
    "kairos-hadron-v0.6.3-core-amd64-generic-v4.4.0.iso",
    "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.35.9+k3s1.iso",
    "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.35.9+k3s1.iso.sha256",
    "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.36.5+k3s1.iso",
    "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.37.1+k3s1.iso",
    "kairos-hadron-v0.6.3-standard-arm64-generic-v4.4.0-k3sv1.35.9+k3s1.iso",
    "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k0sv1.35.8+k0s.0.iso",
    "kairos-v4.4.0-linux-amd64.tar.gz",
]

RELEASES = [
    release("v4.5.0-rc1", ["kairos-hadron-v0.7.0-standard-amd64-generic-v4.5.0-rc1-k3sv1.35.10+k3s1.iso"], prerelease=True),
    release("v4.6.0", draft=True),
    release("nightly"),
    release("v4.4.0", V440_ASSETS, body=V440_BODY),
    release("v4.3.1"),  # a later backport on an older line
    release("v4.3.0"),
]


def quay_tag(name, digest="sha256:" + "0" * 64):
    return {"name": name, "manifest_digest": digest, "last_modified": "Mon, 26 Oct 2026 14:37:20 -0000"}


QUAY_TAGS = [
    quay_tag(SAME_MINOR_TAG),
    quay_tag(TARGET_TAG, TARGET_DIGEST),
    quay_tag(TARGET_TAG + "-img"),
    quay_tag(TWO_MINORS_TAG),
]


class Upstream:
    """A fetch() double: GitHub releases, tags and release notes, plus paged
    Quay tag listings."""

    def __init__(self, releases=None, quay_pages=None, error=None):
        self.releases = RELEASES if releases is None else releases
        self.quay_pages = [QUAY_TAGS] if quay_pages is None else quay_pages
        self.error = error
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if self.error and self.error[0] in url:
            raise self.error[1]
        if url.startswith(f"{ku.GITHUB_API}/repos/kairos-io/kairos/releases"):
            return self.releases
        if url.startswith(f"{ku.GITHUB_API}/repos/kairos-io/hadron/releases"):
            return HADRON_RELEASES
        if url.startswith(f"{ku.GITHUB_API}/repos/k3s-io/k3s/git/matching-refs/tags/"):
            prefix = url.rsplit("/", 1)[1]
            return [{"ref": f"refs/tags/{tag}"} for tag in K3S_TAGS if tag.startswith(prefix)]
        if url.startswith(f"{ku.GITHUB_API}/repos/k3s-io/k3s/releases/tags/"):
            tag = urllib.parse.unquote(url.rsplit("/", 1)[1])
            if tag not in K3S_RELEASES:
                raise ku.ApiError(f"{url}: HTTP 404 Not Found", status=404)
            return {"tag_name": tag, "body": K3S_RELEASES[tag]}
        if url.startswith(ku.QUAY_API):
            # Quay lists everything it holds that matches specificTag exactly.
            wanted = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["specificTag"][0]
            tags = [tag for page in self.quay_pages for tag in page]
            return {"tags": [tag for tag in tags if tag.get("name") == wanted], "has_additional": False}
        raise AssertionError(f"unexpected URL {url}")


class RepoCase(unittest.TestCase):
    """A throwaway repository with clusters/k8s-prod/upgrades/."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.upgrades = os.path.join(self.root, "clusters", "k8s-prod", "upgrades")
        os.makedirs(self.upgrades)
        self.write("namespace.yaml", NAMESPACE)
        self.write("kustomization.yaml", KUSTOMIZATION)
        self.write("hadron-prod-v0-5-1-k3s-v1-35-8.yaml", MANIFEST)

    def write(self, name, text):
        with open(os.path.join(self.upgrades, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def read(self, name):
        with open(os.path.join(self.upgrades, name), encoding="utf-8") as handle:
            return handle.read()

    def files(self):
        return sorted(os.listdir(self.upgrades))

    def main(self, *extra, upstream=None):
        out, err = io.StringIO(), io.StringIO()
        code = ku.main(
            ["--cluster", "k8s-prod", "--root", self.root, *extra],
            fetch=upstream or Upstream(),
            out=out,
            err=err,
        )
        return code, out.getvalue(), err.getvalue()


class ReleaseSelection(unittest.TestCase):
    def test_highest_stable_semver_wins(self):
        # Skips the pre-release, the draft, the non-semver tag, and the backport
        # that /releases/latest would have returned.
        self.assertEqual(ku.latest_stable_release(Upstream())["tag_name"], "v4.4.0")

    def test_no_stable_release(self):
        upstream = Upstream(releases=[release("v5.0.0-rc1", prerelease=True), release("v5.0.0", draft=True)])
        with self.assertRaises(ku.UpstreamError):
            ku.latest_stable_release(upstream)

    def test_non_list_payload(self):
        with self.assertRaises(ku.ApiError):
            ku.latest_stable_release(lambda url: {"message": "Not Found"})


class HadronMapping(unittest.TestCase):
    current = ku.Image.parse(f"quay.io/kairos/hadron:{CURRENT_TAG}")

    def test_build_from_release_assets(self):
        build = ku.build_for(release("v4.4.0", V440_ASSETS), self.current)
        # Hadron v0.6.3 comes from the asset, not from the Kairos version and
        # not from the newest Hadron tag; k3s moves up one minor, not to v1.37.
        self.assertEqual((build.hadron, build.k3s, build.build), ("v0.6.3", "v1.36.5", "k3s1"))

    def test_hold_keeps_the_minor(self):
        build = ku.build_for(release("v4.4.0", V440_ASSETS), self.current, hold_minor=True)
        self.assertEqual((build.k3s, build.build), ("v1.35.9", "k3s1"))

    def test_on_the_newest_minor_takes_its_newest_patch(self):
        newest = ku.Image.parse(f"quay.io/kairos/hadron:{TWO_MINORS_TAG.replace('v1.37.1', 'v1.37.0')}")
        build = ku.build_for(release("v4.4.0", V440_ASSETS), newest)
        self.assertEqual(build.k3s, "v1.37.1")

    def test_newest_patch_and_build_on_the_minor(self):
        assets = [
            "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.35.9+k3s1.iso",
            "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.35.9+k3s2.iso",
            "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.35.10+k3s1.iso",
        ]
        build = ku.build_for(release("v4.4.0", assets), self.current)
        self.assertEqual((build.k3s, build.build), ("v1.35.10", "k3s1"))

    def test_next_minor_only_when_the_current_is_gone(self):
        assets = ["kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.36.5+k3s1.iso"]
        self.assertEqual(ku.build_for(release("v4.4.0", assets), self.current).k3s, "v1.36.5")
        with self.assertRaisesRegex(ku.UpstreamError, "nothing on v1.35"):
            ku.build_for(release("v4.4.0", assets), self.current, hold_minor=True)

    def test_never_skips_a_minor(self):
        assets = ["kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.37.1+k3s1.iso"]
        with self.assertRaisesRegex(ku.UpstreamError, "one minor at a time"):
            ku.build_for(release("v4.4.0", assets), self.current)

    def test_no_asset_for_this_line(self):
        assets = [
            "kairos-hadron-v0.6.3-standard-arm64-generic-v4.4.0-k3sv1.35.9+k3s1.iso",
            "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k0sv1.35.8+k0s.0.iso",
        ]
        with self.assertRaisesRegex(ku.UpstreamError, "publishes no"):
            ku.build_for(release("v4.4.0", assets), self.current)

    def test_two_hadron_releases_is_ambiguous(self):
        assets = [
            "kairos-hadron-v0.6.3-standard-amd64-generic-v4.4.0-k3sv1.35.9+k3s1.iso",
            "kairos-hadron-v0.6.4-standard-amd64-generic-v4.4.0-k3sv1.35.9+k3s1.iso",
        ]
        with self.assertRaisesRegex(ku.UpstreamError, "expected one"):
            ku.build_for(release("v4.4.0", assets), self.current)


class QuayVerification(unittest.TestCase):
    current = HadronMapping.current
    build = ku.Build("v0.6.3", "v1.36.5", "k3s1", "asset.iso")

    def test_exact_tag_is_verified(self):
        upstream = Upstream()
        verified = ku.verify_on_quay(upstream, self.current, "v4.4.0", self.build)
        self.assertEqual(verified.image.tag, TARGET_TAG)
        self.assertEqual(verified.digest, TARGET_DIGEST)
        self.assertEqual(verified.pushed, "2026-10-26")
        self.assertIn("onlyActiveTags=true", upstream.urls[0])

    def test_asks_quay_for_the_exact_tag(self):
        upstream = Upstream()
        ku.verify_on_quay(upstream, self.current, "v4.4.0", self.build)
        self.assertEqual(len(upstream.urls), 1)
        self.assertIn(f"specificTag={TARGET_TAG}", upstream.urls[0])

    def test_absent_tag_is_unavailable(self):
        # Neighbours, and the same name with an -img suffix, are not the image.
        upstream = Upstream(quay_pages=[[QUAY_TAGS[0], QUAY_TAGS[2]]])
        with self.assertRaises(ku.ImageUnavailable):
            ku.verify_on_quay(upstream, self.current, "v4.4.0", self.build)

    def test_missing_repository_is_unavailable(self):
        upstream = Upstream(error=("quay.io", ku.ApiError("HTTP 404", status=404)))
        with self.assertRaises(ku.ImageUnavailable):
            ku.verify_on_quay(upstream, self.current, "v4.4.0", self.build)

    def test_server_error_is_an_api_error(self):
        upstream = Upstream(error=("quay.io", ku.ApiError("HTTP 502", status=502)))
        with self.assertRaises(ku.ApiError):
            ku.verify_on_quay(upstream, self.current, "v4.4.0", self.build)

    def test_tag_without_digest(self):
        upstream = Upstream(quay_pages=[[{"name": TARGET_TAG}]])
        with self.assertRaises(ku.ApiError):
            ku.verify_on_quay(upstream, self.current, "v4.4.0", self.build)

    def test_malformed_payload(self):
        with self.assertRaises(ku.ApiError):
            ku.verify_on_quay(lambda url: {"error": "nope"}, self.current, "v4.4.0", self.build)


class FetchJson(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_cut_off_body_is_retried(self):
        good = mock.MagicMock()
        good.__enter__.return_value.read.return_value = b"[1]"
        bad = mock.MagicMock()
        bad.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"", 26236035)
        with mock.patch("urllib.request.urlopen", side_effect=[bad, good]) as urlopen:
            self.assertEqual(ku.fetch_json("https://quay.io/x"), [1])
        self.assertEqual(urlopen.call_count, 2)
        self.sleep.assert_called_once_with(ku.RETRY_DELAYS[0])

    def test_cut_off_body_gives_up_as_api_error(self):
        bad = mock.MagicMock()
        bad.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"", 10)
        with mock.patch("urllib.request.urlopen", return_value=bad) as urlopen:
            with self.assertRaisesRegex(ku.ApiError, "IncompleteRead"):
                ku.fetch_json("https://quay.io/x")
        self.assertEqual(urlopen.call_count, len(ku.RETRY_DELAYS) + 1)

    def test_client_error_is_not_retried(self):
        error = urllib.error.HTTPError("https://quay.io/x", 404, "Not Found", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error) as urlopen:
            with self.assertRaises(ku.ApiError):
                ku.fetch_json("https://quay.io/x")
        self.assertEqual(urlopen.call_count, 1)
        self.sleep.assert_not_called()

    def test_http_error(self):
        error = urllib.error.HTTPError("https://quay.io/x", 503, "Service Unavailable", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(ku.ApiError) as raised:
                ku.fetch_json("https://quay.io/x")
        self.assertEqual(raised.exception.status, 503)

    def test_github_rate_limit_hint(self):
        error = urllib.error.HTTPError(ku.GITHUB_API, 403, "Forbidden", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(ku.ApiError, "GITHUB_TOKEN"):
                ku.fetch_json(f"{ku.GITHUB_API}/repos/x")

    def test_unauthenticated_github_timeout_hint(self):
        error = urllib.error.HTTPError(ku.GITHUB_API, 504, "Gateway Timeout", {}, None)
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("urllib.request.urlopen", side_effect=error):
                with self.assertRaisesRegex(ku.ApiError, "try GITHUB_TOKEN") as raised:
                    ku.fetch_json(f"{ku.GITHUB_API}/repos/x")
        self.assertEqual(raised.exception.status, 504)

    def test_network_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")):
            with self.assertRaises(ku.ApiError) as raised:
                ku.fetch_json("https://quay.io/x")
        self.assertIsNone(raised.exception.status)

    def test_not_json(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"<html>"
        with mock.patch("urllib.request.urlopen", return_value=response):
            with self.assertRaises(ku.ApiError):
                ku.fetch_json("https://quay.io/x")

    def test_token_is_optional_and_github_only(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"[]"
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t"}):
            with mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
                ku.fetch_json("https://quay.io/x")
                ku.fetch_json(f"{ku.GITHUB_API}/repos/x")
        quay_request, github_request = (call.args[0] for call in urlopen.call_args_list)
        self.assertIsNone(quay_request.get_header("Authorization"))
        self.assertEqual(github_request.get_header("Authorization"), "Bearer t")


class ReadRound(RepoCase):
    def test_reads_the_listed_round(self):
        round_ = ku.read_round(self.upgrades)
        self.assertEqual(round_.name, "hadron-prod-v0-5-1-k3s-v1-35-8")
        self.assertEqual(round_.image.tag, CURRENT_TAG)

    def test_no_round_listed(self):
        self.write("kustomization.yaml", "resources:\n  - namespace.yaml\n")
        with self.assertRaisesRegex(ku.NoRoundListed, "lists no NodeOpUpgrade"):
            ku.read_round(self.upgrades)

    def test_two_rounds_listed(self):
        self.write("hadron-prod-v0-4-1-k3s-v1-35-5.yaml", MANIFEST.replace("v0-5-1", "v0-4-1"))
        self.write("kustomization.yaml", KUSTOMIZATION + "  - hadron-prod-v0-4-1-k3s-v1-35-5.yaml\n")
        with self.assertRaisesRegex(ku.RepoStateError, "2 NodeOpUpgrades"):
            ku.read_round(self.upgrades)

    def test_refusals(self):
        cases = {
            "multi-document": MANIFEST + "---\nkind: NodeOpUpgrade\n",
            "second image": MANIFEST + "  # spare\n  image: quay.io/kairos/hadron:x\n",
            "unparseable image": MANIFEST.replace(CURRENT_TAG, "latest"),
            "other registry": MANIFEST.replace("quay.io/kairos", "ghcr.io/kairos"),
            "name disagrees with image": MANIFEST.replace("name: hadron-prod-v0-5-1", "name: hadron-prod-v0-5-2"),
            "k0s line": MANIFEST.replace("k3s-v1.35.8-k3s1", "k0s-v1.35.8-k0s.0"),
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.write("hadron-prod-v0-5-1-k3s-v1-35-8.yaml", text)
                with self.assertRaises(ku.RepoStateError):
                    ku.read_round(self.upgrades)

    def test_reads_a_new_scheme_name(self):
        name = "hadron-v0-5-1-amd64-kairos-v4-3-0-k3s-v1-35-8-k3s1"
        self.write(f"{name}.yaml", MANIFEST.replace("hadron-prod-v0-5-1-k3s-v1-35-8", name))
        self.write("kustomization.yaml", KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8", name))
        round_ = ku.read_round(self.upgrades)
        self.assertEqual((round_.name, round_.image.round_name), (name, name))

    def test_new_scheme_name_must_match_its_image(self):
        name = "hadron-v0-5-1-amd64-kairos-v4-3-1-k3s-v1-35-8-k3s1"
        self.write(f"{name}.yaml", MANIFEST.replace("hadron-prod-v0-5-1-k3s-v1-35-8", name))
        self.write("kustomization.yaml", KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8", name))
        with self.assertRaisesRegex(ku.RepoStateError, "neither"):
            ku.read_round(self.upgrades)

    def test_file_name_must_match(self):
        os.rename(
            os.path.join(self.upgrades, "hadron-prod-v0-5-1-k3s-v1-35-8.yaml"),
            os.path.join(self.upgrades, "round.yaml"),
        )
        self.write("kustomization.yaml", KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8.yaml", "round.yaml"))
        with self.assertRaisesRegex(ku.RepoStateError, "file name"):
            ku.read_round(self.upgrades)


class Generation(RepoCase):
    def verified(self, tag=TARGET_TAG):
        return ku.Verified(ku.Image.parse(f"quay.io/kairos/hadron:{tag}"), TARGET_DIGEST, "2026-10-26")

    def test_change_touches_only_name_image_header_and_entry(self):
        change = ku.plan_change(ku.read_round(self.upgrades), self.verified(), "https://example/v4.4.0")
        self.assertTrue(change.new_path.endswith("hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-36-5-k3s1.yaml"))

        body = lambda text: text[text.index("apiVersion:"):]
        expected = body(MANIFEST).replace(
            "hadron-prod-v0-5-1-k3s-v1-35-8", "hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-36-5-k3s1"
        ).replace(CURRENT_TAG, TARGET_TAG).replace(
            '      kairos.io/managed: "true"\n', '      kairos.io/managed: "true"\n      kubernetes.io/arch: amd64\n'
        )
        self.assertEqual(body(change.new_manifest), expected)
        self.assertIn(
            "# Upgrade round: Kairos v4.3.0 -> v4.4.0, k3s v1.35.8 -> v1.36.5 (Kubernetes v1.35 -> v1.36).",
            change.new_manifest,
        )
        self.assertIn("checked against Kubernetes v1.36 API removals", change.new_manifest)
        self.assertIn(TARGET_DIGEST, change.new_manifest)
        self.assertNotIn("Checked before opening", change.new_manifest)  # the old round's claims

        self.assertEqual(
            change.new_kustomization,
            KUSTOMIZATION.replace("hadron-prod-v0-5-1-k3s-v1-35-8.yaml", "hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-36-5-k3s1.yaml"),
        )

    def test_unlisted_round_is_added_not_replaced(self):
        round_ = dataclasses.replace(
            ku.read_round(self.upgrades), listed=False, kustomization="resources:\n  - namespace.yaml\n"
        )
        change = ku.plan_change(round_, self.verified(), "https://example/v4.4.0")
        self.assertIsNone(change.old_path)
        self.assertEqual(change.old_manifest, "")
        self.assertEqual(
            change.new_kustomization,
            "resources:\n  - namespace.yaml\n  - hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-36-5-k3s1.yaml\n",
        )

    def test_header_wording(self):
        change = ku.plan_change(ku.read_round(self.upgrades), self.verified(), "u")
        self.assertIn("# Hadron v0.6.3 is the build Kairos v4.4.0 ships", change.new_manifest)
        self.assertIn("the previous round has finished; merging this prunes its object", change.new_manifest)

    def test_added_round_header_does_not_claim_a_prune(self):
        round_ = dataclasses.replace(ku.read_round(self.upgrades), listed=False)
        change = ku.plan_change(round_, self.verified(), "u")
        self.assertIn("no round is running (this adds the round file; nothing is pruned)", change.new_manifest)
        self.assertNotIn("merging this prunes", change.new_manifest)

    def test_same_minor_header(self):
        change = ku.plan_change(ku.read_round(self.upgrades), self.verified(SAME_MINOR_TAG), "u")
        self.assertIn("k3s v1.35.8 -> v1.35.9 (same minor).", change.new_manifest)
        self.assertNotIn("API removals", change.new_manifest)

    def test_deterministic(self):
        plan = lambda: ku.plan_change(ku.read_round(self.upgrades), self.verified(), "u")
        self.assertEqual(plan(), plan())

    def test_up_to_date_is_no_change(self):
        self.assertIsNone(ku.plan_change(ku.read_round(self.upgrades), self.verified(CURRENT_TAG), "u"))

    def test_refuses_to_go_backwards(self):
        older = "v0.4.1-standard-amd64-generic-v4.1.2-k3s-v1.35.5-k3s1"
        with self.assertRaisesRegex(ku.RepoStateError, "not older"):
            ku.plan_change(ku.read_round(self.upgrades), self.verified(older), "u")

    def test_kairos_only_bump_gets_a_new_name(self):
        # Kairos v4.8.0 shipped the same Hadron and k3s as v4.7.0.
        same_versions = "v0.5.1-standard-amd64-generic-v4.3.1-k3s-v1.35.8-k3s1"
        change = ku.plan_change(ku.read_round(self.upgrades), self.verified(same_versions), "u")
        self.assertTrue(change.new_path.endswith("hadron-v0-5-1-amd64-kairos-v4-3-1-k3s-v1-35-8-k3s1.yaml"))

    def test_refuses_a_reused_name(self):
        newer = "v0.5.1-standard-amd64-generic-v4.3.1-k3s-v1.35.8-k3s1"
        with mock.patch.object(ku.Image, "round_name", ku.read_round(self.upgrades).name):
            with self.assertRaisesRegex(ku.RepoStateError, "reuse the name"):
                ku.plan_change(ku.read_round(self.upgrades), self.verified(newer), "u")

    def test_other_flavours_are_refused(self):
        for label, tag in {
            "core": "v0.6.3-core-amd64-generic-v4.4.0-k3s-v1.36.5-k3s1",
            "rpi": "v0.6.3-standard-arm64-rpi4-v4.4.0-k3s-v1.36.5-k3s1",
        }.items():
            with self.subTest(label):
                with self.assertRaisesRegex(ku.RepoStateError, "standard-<arch>-generic images only"):
                    ku.plan_change(ku.read_round(self.upgrades), self.verified(tag), "u")

    def test_arch_label_is_added_after_the_last_label(self):
        lines = MANIFEST.splitlines()
        out = ku.set_arch_selector(lines, "arm64")
        i = out.index('      kairos.io/managed: "true"')
        self.assertEqual(out[i + 1], "      kubernetes.io/arch: arm64")
        self.assertEqual(out[i + 2], "  # One node at a time (ADR 0014).")

    def test_arch_label_is_kept_when_it_matches(self):
        lines = MANIFEST.replace('"true"\n', '"true"\n      kubernetes.io/arch: amd64\n').splitlines()
        self.assertEqual(ku.set_arch_selector(lines, "amd64"), lines)

    def test_arch_label_mismatch_is_refused(self):
        lines = MANIFEST.replace('"true"\n', '"true"\n      kubernetes.io/arch: amd64\n').splitlines()
        with self.assertRaisesRegex(ku.RepoStateError, "kubernetes.io/arch"):
            ku.set_arch_selector(lines, "arm64")

    def test_arch_label_after_blank_or_comment_is_refused(self):
        for gap in ("", "      # pinned by hand"):
            with self.subTest(gap=gap):
                lines = MANIFEST.replace(
                    '"true"\n', f'"true"\n{gap}\n      kubernetes.io/arch: arm64\n'
                ).splitlines()
                with self.assertRaisesRegex(ku.RepoStateError, "not a plain label map"):
                    ku.set_arch_selector(lines, "amd64")

    def test_comment_after_the_label_map_is_not_part_of_it(self):
        lines = MANIFEST.replace('"true"\n', '"true"\n\n  # spec comment\n').splitlines()
        out = ku.set_arch_selector(lines, "amd64")
        i = out.index('      kairos.io/managed: "true"')
        self.assertEqual(out[i + 1], "      kubernetes.io/arch: amd64")

    def test_unusual_node_selector_is_refused(self):
        lines = MANIFEST.replace("    matchLabels:", "    matchExpressions:").splitlines()
        with self.assertRaisesRegex(ku.RepoStateError, "nodeSelector"):
            ku.set_arch_selector(lines, "amd64")

    def test_arm64_round(self):
        tag = TARGET_TAG.replace("amd64", "arm64")
        change = ku.plan_change(ku.read_round(self.upgrades), self.verified(tag), "u")
        self.assertTrue(change.new_path.endswith("hadron-v0-6-3-arm64-kairos-v4-4-0-k3s-v1-36-5-k3s1.yaml"))
        self.assertIn("      kubernetes.io/arch: arm64\n", change.new_manifest)


    def test_refuses_to_overwrite_an_existing_file(self):
        self.write("hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-36-5-k3s1.yaml", "leftover\n")
        with self.assertRaisesRegex(ku.RepoStateError, "already exists"):
            ku.plan_change(ku.read_round(self.upgrades), self.verified(), "u")


class CommandLine(RepoCase):
    def test_dry_run_writes_nothing(self):
        code, out, err = self.main()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("update available", out)
        self.assertIn(f"+  image: quay.io/kairos/hadron:{TARGET_TAG}", out)
        self.assertIn("dry run", out)
        self.assertIn("k3s v1.37 also shipped", out)
        self.assertIn("**Breaking changes**", out)
        self.assertEqual(self.read("kustomization.yaml"), KUSTOMIZATION)
        self.assertEqual(self.files(), ["hadron-prod-v0-5-1-k3s-v1-35-8.yaml", "kustomization.yaml", "namespace.yaml"])

    def test_apply_steps_one_minor_per_round_then_is_a_no_op(self):
        code, _, _ = self.main("--apply")
        self.assertEqual(code, 0)
        self.assertEqual(self.files(), ["hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-36-5-k3s1.yaml", "kustomization.yaml", "namespace.yaml"])

        code, out, _ = self.main("--apply")
        self.assertEqual(code, 0)
        self.assertIn("Kubernetes minor upgrade, v1.36 -> v1.37", out)
        self.assertIn("# Kairos v4.4.0 (unchanged), Hadron v0.6.3 (unchanged), k3s v1.36.5 -> v1.37.1", out)
        self.assertIn("# Upgrade round: Kairos v4.4.0 (unchanged), k3s v1.36.5 -> v1.37.1", out)
        self.assertEqual(self.files(), ["hadron-v0-6-3-amd64-kairos-v4-4-0-k3s-v1-37-1-k3s1.yaml", "kustomization.yaml", "namespace.yaml"])
        snapshot = {name: self.read(name) for name in self.files()}

        code, out, _ = self.main("--apply")
        self.assertEqual(code, 0)
        self.assertIn("up to date", out)
        self.assertEqual({name: self.read(name) for name in self.files()}, snapshot)

    def test_exit_codes(self):
        cases = {
            ku.EXIT_UPSTREAM: Upstream(releases=[release("v4.4.0", [])]),
            ku.EXIT_UNAVAILABLE: Upstream(quay_pages=[[]]),
            ku.EXIT_API: Upstream(error=("api.github.com", ku.ApiError("HTTP 504", status=504))),
        }
        for expected, upstream in cases.items():
            with self.subTest(expected):
                code, _, err = self.main("--apply", upstream=upstream)
                self.assertEqual(code, expected)
                self.assertTrue(err.startswith("error: "))
                self.assertEqual(self.read("kustomization.yaml"), KUSTOMIZATION)

    def test_hold_k3s_minor(self):
        code, out, _ = self.main("--hold-k3s-minor")
        self.assertEqual(code, 0)
        self.assertIn(f"+  image: quay.io/kairos/hadron:{SAME_MINOR_TAG}", out)
        self.assertIn("k3s v1.36, v1.37 also shipped", out)

    def test_notes_file(self):
        path = os.path.join(self.root, "notes.md")
        code, _, _ = self.main("--notes", path)
        self.assertEqual(code, 0)
        with open(path, encoding="utf-8") as handle:
            self.assertTrue(handle.read().startswith("# Kairos v4.3.0 -> v4.4.0"))

    def test_unreadable_notes_do_not_block_the_round(self):
        upstream = Upstream(error=("k3s-io", ku.ApiError("HTTP 504", status=504)))
        code, out, _ = self.main(upstream=upstream)
        self.assertEqual(code, 0)
        self.assertIn("Release notes not read: HTTP 504", out)
        self.assertIn("update available", out)

    def test_repository_problem(self):
        self.write("kustomization.yaml", "resources:\n  - namespace.yaml\n")
        code, _, err = self.main()
        self.assertEqual(code, ku.EXIT_REPO)
        self.assertTrue(err.startswith("error: "))

    def test_unknown_cluster(self):
        out, err = io.StringIO(), io.StringIO()
        code = ku.main(["--cluster", "k8s-nope", "--root", self.root], fetch=Upstream(), out=out, err=err)
        self.assertEqual(code, ku.EXIT_REPO)


class ReleaseNotes(unittest.TestCase):
    current = HadronMapping.current
    target = ku.Image.parse(f"quay.io/kairos/hadron:{TARGET_TAG}")

    def summary(self):
        kairos = ku.stable_releases(Upstream())
        return notes.release_notes(Upstream(), kairos, self.current, self.target, ku.ApiError)

    def test_kairos_breaking_and_important_sections(self):
        security = "## Security fixes\n\n- CVE-2026-1 in openssh\n\n# Changes since previous version (v4.4.0)\n## Kairos changes\n- x\n"
        releases = [
            release("v4.3.0"),
            release("v4.3.1", body=security),
            release("v4.4.0", body=V440_BODY),
            release("v4.5.0"),
        ]
        text = "\n".join(notes.kairos_notes(releases, "v4.3.0", "v4.4.0"))
        self.assertIn("immucore now fails the boot", text)
        self.assertIn("CIS Level 1 hardening", text)
        self.assertNotIn("do not wait a second", text)  # plain changelog lines stay out
        self.assertIn("**Security fixes**\n\n- CVE-2026-1 in openssh\n\n", text)
        self.assertNotIn("Changes since previous version", text)
        self.assertNotIn("v4.5.0", text)

    def test_hadron_changes_and_components(self):
        text = "\n".join(notes.hadron_notes(Upstream(), "v0.5.1", "v0.6.3"))
        self.assertIn("- fix(musl): patch the regcomp overflows (#766)", text)
        self.assertIn("- and 1 dependency-bot updates", text)
        self.assertNotIn("newer than Kairos ships", text)  # v0.6.4 is past the target
        self.assertIn("- linux: 6.12.9 -> 6.18.4", text)
        self.assertIn("- grub: removed (was 2.12)", text)
        self.assertIn("- openssl: added, 3.6.5", text)
        self.assertNotIn("systemd", text)

    def test_hadron_release_without_whats_changed(self):
        body = (
            "Intro.\n\n## Highlights\n\n### Password quality in PAM (#653)\n\ncracklib is built in.\n\n"
            "### sshd hardening (#654)\n\nNo more stig drop-ins.\n\n**Heads-up:** bring your own sshd drop-ins.\n\n"
            "## Fixes\n\n- **Kernel (#677):** single stage chain\n\n## Known issue\n\nGRUB fonts are not copied on install.\n\n"
            "## CI and infra\n\narm64 ISO pipeline fixes.\n"
        )
        fetch = lambda url: [release("v0.6.0", body=body, repo="kairos-io/hadron")]
        text = "\n".join(notes.hadron_notes(fetch, "v0.5.3", "v0.6.0"))
        self.assertIn("cracklib is built in.", text)
        self.assertIn("### sshd hardening (#654)", text)
        self.assertIn("**Heads-up:** bring your own", text)
        self.assertIn("GRUB fonts are not copied on install.", text)
        self.assertNotIn("arm64 ISO pipeline", text)
        self.assertNotIn("single stage chain", text)
        self.assertNotIn("no changes other than dependency bots", text)

    def test_hadron_release_with_nothing_to_read_points_at_the_release(self):
        fetch = lambda url: [release("v0.6.0", body="Just a sentence.", repo="kairos-io/hadron")]
        text = "\n".join(notes.hadron_notes(fetch, "v0.5.3", "v0.6.0"))
        self.assertIn("- no change list in the release notes; see ", text)
        self.assertNotIn("no changes other than dependency bots", text)

    def test_section_block_keeps_sub_headings(self):
        body = "## A\n\n### B\n\nx\n\n## C\n\ny\n"
        self.assertEqual(notes.section_block(body, re.compile("^A$")), [("A", "### B\n\nx")])
        self.assertEqual(notes.sections(body, re.compile("^A$")), [])

    def test_component_renames_are_one_line(self):
        old = {"kernel": "7.1.3", "jsonc": "0.19", "grub": "2.12", "linux": "x"}
        new = {"linux": "7.3", "json-c": "0.19", "grub": "2.12"}
        self.assertEqual(
            notes.component_diff({k: v for k, v in old.items() if k != "linux"}, new),
            ["- jsonc -> json-c: 0.19", "- kernel -> linux: 7.1.3 -> 7.3"],
        )
        # a rename is not applied when both names exist on one side
        both = notes.component_diff({"kernel": "1", "linux": "2"}, {"linux": "3"})
        self.assertIn("- kernel: removed (was 1)", both)

    def test_k3s_notices_components_and_minor_pointer(self):
        text = "\n".join(notes.k3s_notes(Upstream(), "v1.35.8+k3s1", "v1.36.5+k3s1"))
        self.assertIn("Kubernetes minor upgrade, v1.35 -> v1.36", text)
        self.assertIn("CHANGELOG-1.36.md", text)
        self.assertIn("- v1.36.4+k3s1, v1.36.5+k3s1: This release upgrades Traefik chart to v40.x.", text)
        self.assertIn("- Kubernetes: v1.35.8 -> v1.36.5", text)
        self.assertNotIn("Traefik: ", text)  # unchanged component

    def test_k3s_tag_without_release_page(self):
        text = "\n".join(notes.k3s_notes(Upstream(), "v1.36.5+k3s1", "v1.36.6+k3s1", ku.ApiError))
        self.assertIn("- no release page for v1.36.6+k3s1", text)
        self.assertIn("- not compared: a release page is missing", text)

    def test_k3s_same_minor(self):
        text = "\n".join(notes.k3s_notes(Upstream(), "v1.35.8+k3s1", "v1.35.9+k3s1"))
        self.assertNotIn("minor upgrade", text)
        self.assertIn("- no warning or important notices", text)

    def test_summary_is_deterministic(self):
        self.assertEqual(self.summary(), self.summary())

    def test_table_rows_skip_header_and_links(self):
        rows = notes.table_rows("| Component | Version |\n|---|---|\n| Etcd | [v3.6.14-k3s1](https://x) |\n")
        self.assertEqual(rows, {"Etcd": "v3.6.14-k3s1"})


if __name__ == "__main__":
    unittest.main()
