"""Tests of scripts/check_release.py against an in-memory GitHub."""

import hashlib
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import check_release as check  # noqa: E402

STEM = "Diffgrove_1.0.0-10_aarch64"
DMG, ARCHIVE, APPIMAGE = b"dmg", b"archive", b"appimage"
REPOSITORY = "https://api.github.com/repos/diffgrove/diffgrove/releases/latest"
DOWNLOAD = "https://github.com/diffgrove/diffgrove/releases/latest/download/"


def artifact(platform, kind, name, data, signature=None, arch="arm64"):
    return {"platform": platform, "arch": arch, "kind": kind, "path": "releases/x/" + name,
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "signature": signature}


MAC = {"version": "1.0.0+10", "artifacts": [
    artifact("macos", "installer", STEM + ".dmg", DMG),
    artifact("macos", "updater", STEM + ".app.tar.gz", ARCHIVE, "bWFj"),
    artifact("linux", "remote_helper", "remote-helper-linux-arm64.tar.gz", b"helper"),
]}
LINUX = {"version": "1.0.0+10", "part": "linux-arm64", "artifacts": [
    artifact("linux", "updater", STEM + ".update.AppImage", APPIMAGE, "dXBkYXRl"),
    artifact("linux", "installer", STEM + ".AppImage", APPIMAGE, "bGludXg="),
]}


X86 = "Diffgrove_1.0.0-10_x86_64.AppImage"
LINUX_X86 = {"version": "1.0.0+10", "part": "linux-x86_64", "artifacts": [
    artifact("linux", "installer", X86, b"x86 appimage", "eDg2", arch="x86_64"),
]}


def github_with_both():
    github = GitHub()
    github.files[X86] = b"x86 appimage"
    github.files[X86 + ".sig"] = b"eDg2"
    github.row["body"] = f"<!-- release 1.0.0+10 -->\n**Linux beta, ARM64:** {STEM}.AppImage\n" \
                         f"**Linux beta, x86-64:** {X86}"
    github.api_offers = ["x86_64"]
    return github


class GitHub:
    """What anybody gets from the releases of the repository."""

    def __init__(self, linux=True):
        self.files = {
            STEM + ".dmg": DMG,
            STEM + ".app.tar.gz": ARCHIVE,
            "latest.json": json.dumps({
                "version": "1.0.0+10",
                "platforms": {"darwin-aarch64": {"signature": "bWFj"}},
            }).encode(),
        }
        if linux:
            self.files[STEM + ".AppImage"] = APPIMAGE
            self.files[STEM + ".AppImage.sig"] = b"bGludXg="
        self.row = {"tag_name": "v1.0.0", "draft": False, "prerelease": False,
                    "body": "<!-- release 1.0.0+10 -->\ntext"
                    + ("\n**Linux beta:**" if linux else "")}
        self.extra = []
        self.api_offers = []  # architectures of Linux the release API offers beside ARM64

    def __call__(self, url):
        if url.startswith("https://api.diffgrove.dev/v1/releases/"):
            return json.dumps({"artifacts": [
                artifact("linux", "installer", "x", b"x", arch=arch) for arch in self.api_offers
            ]}).encode()
        if url == REPOSITORY:
            names = list(self.files) + self.extra
            return json.dumps(dict(self.row, assets=[{"name": n} for n in names])).encode()
        if not url.startswith(DOWNLOAD) or url[len(DOWNLOAD):] not in self.files:
            raise OSError("404 " + url)
        return self.files[url[len(DOWNLOAD):]]


def failures(github, *releases):
    return [line for passed, line in check.check(github, "diffgrove/diffgrove", releases)
            if not passed]


class CheckTest(unittest.TestCase):
    def test_a_mac_release_alone_passes(self):
        self.assertEqual(failures(GitHub(linux=False), MAC), [])

    def test_a_release_with_linux_passes(self):
        self.assertEqual(failures(GitHub(), MAC, LINUX), [])

    def test_a_release_with_both_linux_builds_passes(self):
        self.assertEqual(failures(github_with_both(), MAC, LINUX, LINUX_X86), [])

    def test_missing_x86_files_or_text_fail(self):
        behind = GitHub()
        behind.api_offers = ["x86_64"]
        self.assertTrue(failures(behind, MAC, LINUX, LINUX_X86))
        github = github_with_both()
        github.row["body"] = "<!-- release 1.0.0+10 -->\n**Linux beta:**"

        self.assertTrue(failures(github, MAC, LINUX, LINUX_X86))

    def test_missing_x86_files_fail_even_while_the_api_does_not_offer_them(self):
        self.assertTrue(failures(GitHub(), MAC, LINUX, LINUX_X86))

    def test_x86_files_are_checked_whatever_the_api_says(self):
        github = github_with_both()
        github.api_offers = []

        self.assertEqual(failures(github, MAC, LINUX, LINUX_X86), [])
        github.files[X86] = b"other"
        self.assertTrue(failures(github, MAC, LINUX, LINUX_X86))

    def test_x86_offered_by_the_api_without_its_release_file_fails(self):
        github = GitHub()
        github.api_offers = ["x86_64"]

        found = failures(github, MAC, LINUX)

        self.assertTrue(any("give its release.json" in line for line in found), found)

    def test_missing_linux_files_fail(self):
        found = failures(GitHub(linux=False), MAC, LINUX)

        self.assertTrue(any("exactly these files" in line for line in found), found)
        self.assertTrue(any(STEM + ".AppImage" in line for line in found), found)

    def test_linux_files_left_after_a_withdrawal_fail(self):
        found = failures(GitHub(), MAC)

        self.assertTrue(any("exactly these files" in line for line in found), found)

    def test_a_wrong_file_or_signature_fails(self):
        for name in (STEM + ".dmg", STEM + ".app.tar.gz", STEM + ".AppImage",
                     STEM + ".AppImage.sig"):
            with self.subTest(name=name):
                github = GitHub()
                github.files[name] = b"other"

                self.assertTrue(failures(github, MAC, LINUX))

    def test_a_manifest_of_another_version_or_signature_fails(self):
        for field, manifest in (
            ("version", {"version": "0.9.0+9",
                         "platforms": {"darwin-aarch64": {"signature": "bWFj"}}}),
            ("signature", {"version": "1.0.0+10",
                           "platforms": {"darwin-aarch64": {"signature": "eA=="}}}),
        ):
            with self.subTest(field=field):
                github = GitHub()
                github.files["latest.json"] = json.dumps(manifest).encode()

                self.assertTrue(failures(github, MAC, LINUX))

    def test_a_draft_or_another_release_as_latest_fails(self):
        for change in ({"draft": True}, {"prerelease": True},
                       {"body": "<!-- release 0.9.0+9 -->\n**Linux beta:**"}):
            with self.subTest(change=change):
                github = GitHub()
                github.row.update(change)

                self.assertTrue(failures(github, MAC, LINUX))

    def test_a_text_that_disagrees_about_linux_fails(self):
        github = GitHub()
        github.row["body"] = "<!-- release 1.0.0+10 -->\ntext"

        self.assertTrue(failures(github, MAC, LINUX))

    def test_release_files_of_two_versions_are_refused(self):
        with self.assertRaisesRegex(ValueError, "two versions"):
            check.check(GitHub(), "diffgrove/diffgrove", (MAC, dict(LINUX, version="1.0.1+11")))

    def test_a_linux_release_file_alone_is_refused(self):
        with self.assertRaisesRegex(ValueError, "no .dmg"):
            check.check(GitHub(), "diffgrove/diffgrove", (LINUX,))


if __name__ == "__main__":
    unittest.main()
