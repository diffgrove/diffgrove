"""Tests of scripts/sync_releases.py against an in-memory release API and an in-memory GitHub."""

import base64
import copy
import hashlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sync_releases as sync  # noqa: E402


def payload(version):
    return ("dmg of " + version).encode()


def archive(version):
    return ("archive of " + version).encode()


def signature(version):
    return base64.b64encode(("signature of " + version).encode()).decode()


def release(version, released_at, notes="- Something changed."):
    xyz, build = version.split("+")
    stem = f"Diffgrove_{xyz}-{build}_aarch64"
    name = stem + ".dmg"
    data = payload(version)
    update = archive(version)
    return {
        "version": version,
        "channel": "stable",
        "released_at": released_at,
        "notes_md": notes,
        "artifacts": [
            {
                "platform": "macos",
                "arch": "arm64",
                "kind": "updater",
                "url": f"https://diffgrove.dev/releases/{xyz}-{build}/{stem}.app.tar.gz",
                "sha256": hashlib.sha256(update).hexdigest(),
                "size": len(update),
                "signature": signature(version),
                "min_os": "26.0",
            },
            {
                "platform": "macos",
                "arch": "arm64",
                "kind": "installer",
                "url": f"https://diffgrove.dev/releases/{xyz}-{build}/{name}",
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
                "min_os": "26.0",
            },
        ],
    }


def appimage(version):
    return ("appimage of " + version).encode()


def with_linux(item, folder=None, arch="arm64"):
    """The same release with the files of one Linux build, joined to it later (the default folder of
    its architecture) or published with it (folder "")."""
    item = copy.deepcopy(item)
    version = item["version"]
    xyz, build = version.split("+")
    folder = f"-linux-{arch}" if folder is None else folder
    stem = f"Diffgrove_{xyz}-{build}_{'aarch64' if arch == 'arm64' else arch}"
    data = appimage(version) if arch == "arm64" else appimage(f"{version} {arch}")
    for kind, ending in (("installer", ".AppImage"), ("updater", ".update.AppImage")):
        item["artifacts"].append({
            "platform": "linux",
            "arch": arch,
            "kind": kind,
            "url": f"https://diffgrove.dev/releases/{xyz}-{build}{folder}/{stem}{ending}",
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "signature": signature(f"{kind} of {version}"),
            "min_os": "2.38",
        })
    return item


def linux_files(version, file_arch="aarch64"):
    xyz, build = version.split("+")
    name = f"Diffgrove_{xyz}-{build}_{file_arch}.AppImage"
    return [name, name + ".sig"]


def installer_only(item):
    """The same release as it was before it had an updater archive."""
    item = copy.deepcopy(item)
    item["artifacts"] = [a for a in item["artifacts"] if a["kind"] == "installer"]
    return item


OPEN_SOURCE_LINE = ("Diffgrove includes open source software. Licenses and source code of those parts: "
                    "https://diffgrove.dev/open-source")

R100 = release("1.0.0+10", "2026-11-25T06:00:10Z")
R110 = release("1.1.0+20", "2026-11-30T21:13:01Z")
R120 = release("1.2.0+30", "2026-12-01T14:34:58Z")


def order(item):
    xyz, build = item["version"].split("+")
    return tuple(int(part) for part in xyz.split(".")) + (int(build),)


class FakeApi:
    """The public release API: highest version first, paginated."""

    def __init__(self, *releases, page=100):
        self.releases = [copy.deepcopy(r) for r in releases]
        self.page = page
        self.hidden_from_list = set()
        self.list_without_linux = False
        self.list_status = 200
        self.manifest_status = 200
        self.manifest = None  # set to answer something else than the releases say
        self.manifest_calls = 0

    def live_manifest(self, rows):
        """What the server's `latest.json` answers: the newest release with a Mac updater archive."""
        for row in rows:
            for artifact in row["artifacts"]:
                if (artifact["platform"], artifact["kind"]) == ("macos", "updater"):
                    return 200, {
                        "version": row["version"],
                        "pub_date": row["released_at"],
                        "notes": row["notes_md"],
                        "platforms": {"darwin-aarch64": {
                            "url": artifact["url"], "signature": artifact["signature"],
                        }},
                        "min_os": {"darwin-aarch64": artifact["min_os"]},
                    }
        return 204, {}

    def get_json(self, path):
        rows = sorted(self.releases, key=order, reverse=True)
        if path == "/v1/updates/stable/latest.json":
            self.manifest_calls += 1
            if self.manifest_status != 200:
                return self.manifest_status, {}
            if self.manifest is not None:
                return 200, self.manifest
            return self.live_manifest(rows)
        if path.startswith("/v1/releases/latest"):
            if "platform=macos" in path:
                rows = [r for r in rows if any(a["platform"] == "macos" for a in r["artifacts"])]
            return (200, rows[0]) if rows else (404, {})
        if path.startswith("/v1/releases?"):
            if self.list_status != 200:
                return self.list_status, {}
            rows = [r for r in rows if r["version"] not in self.hidden_from_list]
            start = 0
            if "after=" in path:
                start = int(path.split("after=")[1].split("&")[0])
            chunk = rows[start:start + self.page]
            if self.list_without_linux:
                chunk = [dict(r, artifacts=[a for a in r["artifacts"] if a["platform"] != "linux"])
                         for r in chunk]
            following = str(start + self.page) if start + self.page < len(rows) else None
            return 200, {"items": chunk, "next": following}
        version = path.rsplit("/", 1)[1].replace("%2B", "+")
        for row in rows:
            if row["version"] == version:
                return 200, row
        return 404, {}


class FakeGitHub:
    def __init__(self):
        self.releases = []
        self.tags = {}
        self.latest = None
        self.writes = []
        self.counter = 0
        self.interrupt = None  # name of a file whose upload fails

    def _find(self, release_id):
        return next(r for r in self.releases if r["id"] == release_id)

    def list_releases(self):
        return copy.deepcopy(self.releases)

    def tag_message(self, tag):
        return self.tags.get(tag, {}).get("message")

    def create_tag(self, tag, message, date):
        assert tag not in self.tags
        self.writes.append(("tag", tag))
        self.tags[tag] = {"message": message, "date": date}

    def create_draft(self, tag, name, body):
        self.counter += 1
        row = {"id": self.counter, "tag_name": tag, "name": name, "body": body, "draft": True, "assets": []}
        self.writes.append(("create", tag))
        self.releases.append(row)
        return copy.deepcopy(row)

    def update_release(self, release_id, **fields):
        row = self._find(release_id)
        make_latest = fields.pop("make_latest", None)
        row.update(fields)
        self.writes.append(("update", row["tag_name"], sorted(fields)))
        if make_latest:
            assert not row["draft"]
            self.latest = release_id
        if row["draft"] and self.latest == release_id:
            self.latest = None

    def upload_asset(self, release_id, path, name):
        row = self._find(release_id)
        if name == self.interrupt:
            raise sync.SyncError("network")
        if any(a["name"] == name for a in row["assets"]):
            raise sync.SyncError("already_exists")
        data = Path(path).read_bytes()
        self.counter += 1
        asset = {
            "id": self.counter,
            "name": name,
            "size": len(data),
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "state": "uploaded",
            "data": data,
        }
        self.writes.append(("upload", row["tag_name"], name))
        row["assets"].append(asset)
        return copy.deepcopy(asset)

    def delete_asset(self, asset_id):
        for row in self.releases:
            row["assets"] = [a for a in row["assets"] if a["id"] != asset_id]
        self.writes.append(("delete_asset", asset_id))

    def latest_release_id(self):
        return self.latest

    def by_tag(self, tag):
        return next(r for r in self.releases if r["tag_name"] == tag)

    def published(self):
        return sorted(r["tag_name"] for r in self.releases if not r["draft"])

    def asset(self, tag, ending):
        return next(a for a in self.by_tag(tag)["assets"] if a["name"].endswith(ending))

    def names(self, tag):
        return [a["name"] for a in self.by_tag(tag)["assets"]]

    def uploads(self):
        return [(w[1], w[2]) for w in self.writes if w[0] == "upload"]


class Downloads:
    def __init__(self):
        self.urls = []
        self.broken = set()
        self.broken_archives = {}  # version -> what comes instead of the archive
        self.broken_appimage = False

    def __call__(self, url, target, limit):
        self.urls.append(url)
        name = url.rsplit("/", 1)[1]
        stem, ending = name.split("_aarch64." if "_aarch64." in name else "_x86_64.")
        version = stem.removeprefix("Diffgrove_").replace("-", "+")
        data = {"dmg": payload, "app.tar.gz": archive, "AppImage": appimage}[ending](
            f"{version} x86_64" if "_x86_64." in name else version)
        if version.removesuffix(" x86_64") in self.broken:
            data = b"x" * len(data)
        if ending == "app.tar.gz":
            data = self.broken_archives.get(version, data)
        if ending == "AppImage" and self.broken_appimage:
            data = b"x" * len(data)
        Path(target).write_bytes(data[:limit])


class SyncTestCase(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.downloads = Downloads()

    def run_sync(self, api, **options):
        return sync.sync(api, self.github, self.downloads, log=lambda line: None, **options)


class SyncTest(SyncTestCase):
    def test_first_run_publishes_every_release_oldest_first_with_latest_on_the_newest(self):
        self.run_sync(FakeApi(R100, R110, R120))

        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0", "v1.2.0"])
        self.assertEqual(
            [w[1] for w in self.github.writes if w[0] == "create"], ["v1.0.0", "v1.1.0", "v1.2.0"]
        )
        self.assertEqual(self.github.latest, self.github.by_tag("v1.2.0")["id"])
        self.assertEqual(self.github.tags["v1.0.0"]["date"], "2026-11-25T06:00:10Z")
        asset = self.github.by_tag("v1.2.0")["assets"][0]
        self.assertEqual(asset["name"], "Diffgrove_1.2.0-30_aarch64.dmg")

    def test_body_carries_the_release_date_and_the_hash(self):
        self.run_sync(FakeApi(R100))

        body = self.github.by_tag("v1.0.0")["body"]
        self.assertIn("25 November 2026", body)
        self.assertIn(R100["artifacts"][1]["sha256"], body)
        self.assertEqual(self.github.by_tag("v1.0.0")["name"], "Diffgrove 1.0.0")

    def test_asset_is_uploaded_before_the_release_is_published(self):
        self.run_sync(FakeApi(R100))

        kinds = [w[0] for w in self.github.writes]
        self.assertEqual(kinds, ["tag", "create", "upload", "upload", "upload", "update"])

    def test_second_run_writes_nothing(self):
        api = FakeApi(R100, R110, R120)
        self.run_sync(api)
        self.github.writes.clear()
        self.downloads.urls.clear()

        self.run_sync(api)

        self.assertEqual(self.github.writes, [])
        self.assertEqual(self.downloads.urls, [])

    def test_withdrawn_release_is_hidden_and_latest_moves_back(self):
        self.run_sync(FakeApi(R100, R110, R120))
        self.github.writes.clear()

        self.run_sync(FakeApi(R100, R110))

        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0"])
        self.assertTrue(self.github.by_tag("v1.2.0")["draft"])
        self.assertEqual(self.github.latest, self.github.by_tag("v1.1.0")["id"])
        self.assertNotIn("upload", [w[0] for w in self.github.writes])

    def test_restored_release_is_published_again_without_a_second_upload(self):
        self.run_sync(FakeApi(R100, R110, R120))
        self.run_sync(FakeApi(R100, R110))
        self.github.writes.clear()

        self.run_sync(FakeApi(R100, R110, R120))

        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0", "v1.2.0"])
        self.assertEqual(self.github.latest, self.github.by_tag("v1.2.0")["id"])
        self.assertEqual([w[0] for w in self.github.writes], ["update"])

    def test_empty_list_changes_nothing(self):
        self.run_sync(FakeApi(R100))
        self.github.writes.clear()

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi())

        self.assertEqual(self.github.writes, [])

    def test_version_missing_from_the_list_but_still_served_is_not_hidden(self):
        api = FakeApi(R100, R110, R120)
        self.run_sync(api)
        self.github.writes.clear()
        api.hidden_from_list = {"1.0.0+10"}

        with self.assertRaises(sync.SyncError):
            self.run_sync(api)

        self.assertEqual(self.github.writes, [])

    def test_hiding_many_at_once_needs_an_explicit_switch(self):
        many = [release(f"1.{n}.0+{n}", f"2026-12-0{n}T10:00:00Z") for n in range(1, 6)]
        self.run_sync(FakeApi(*many))
        self.github.writes.clear()

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(many[0], many[1]))
        self.assertEqual(self.github.writes, [])

        self.run_sync(FakeApi(many[0], many[1]), allow_bulk_hide=True)
        self.assertEqual(self.github.published(), ["v1.1.0", "v1.2.0"])

    def test_wrong_download_publishes_nothing(self):
        self.downloads.broken = {"1.1.0+20"}

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100, R110, R120))

        self.assertEqual(self.github.writes, [])

    def test_wrong_download_does_not_block_a_withdrawal(self):
        self.run_sync(FakeApi(R100, R110))
        self.downloads.broken = {"1.2.0+30"}

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100, R120))

        self.assertEqual(self.github.published(), ["v1.0.0"])

    def test_every_page_of_the_list_is_read(self):
        api = FakeApi(R100, R110, R120, page=1)

        self.run_sync(api)

        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0", "v1.2.0"])

    def test_mentions_and_issue_numbers_in_notes_do_not_link(self):
        notes = "### New\n- Thanks @someone, see #12. Write to support@diffgrove.dev."

        self.run_sync(FakeApi(release("1.0.0+10", "2026-11-25T06:00:10Z", notes)))

        body = self.github.by_tag("v1.0.0")["body"]
        self.assertNotIn("@someone", body)
        self.assertNotIn("#12", body)
        self.assertIn("### New", body)
        self.assertIn("support@diffgrove.dev", body)

    def test_changed_notes_are_updated_and_nothing_else(self):
        self.run_sync(FakeApi(installer_only(R100)))
        self.github.writes.clear()

        corrected = release("1.0.0+10", "2026-11-25T06:00:10Z", "- Corrected.")
        self.run_sync(FakeApi(installer_only(corrected)))

        self.assertEqual(self.github.writes, [("update", "v1.0.0", ["body", "name"])])

    def test_notes_edited_on_github_are_repaired_without_an_upload(self):
        self.run_sync(FakeApi(R100))
        self.github.releases[0]["body"] += "\nedited by hand"
        self.github.writes.clear()

        self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.writes, [("update", "v1.0.0", ["body", "name"])])

    def test_notes_changed_on_the_server_stop_the_run_at_the_published_manifest(self):
        self.run_sync(FakeApi(R100))
        self.github.writes.clear()

        with self.assertRaisesRegex(sync.SyncError, "differs from the API: latest.json"):
            self.run_sync(FakeApi(release("1.0.0+10", "2026-11-25T06:00:10Z", "- Corrected.")))

        self.assertEqual(self.github.writes, [])

    def test_unexpected_download_address_is_refused(self):
        bad = copy.deepcopy(R100)
        bad["artifacts"][1]["url"] = "https://example.com/Diffgrove_1.0.0-10_aarch64.dmg"

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(bad))

        self.assertEqual(self.github.writes, [])

    def test_second_build_of_a_version_gets_its_own_tag(self):
        self.run_sync(FakeApi(R100, R110))
        rebuilt = release("1.1.0+21", "2026-12-02T10:00:00Z")

        self.run_sync(FakeApi(R100, rebuilt))

        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0+21"])
        self.assertEqual(self.github.by_tag("v1.1.0")["assets"][0]["name"], "Diffgrove_1.1.0-20_aarch64.dmg")

    def test_release_made_by_hand_is_left_alone(self):
        row = self.github.create_draft("notes", "Hand made", "text")
        self.github.update_release(row["id"], draft=False)
        self.github.writes.clear()

        self.run_sync(FakeApi(R100))

        self.assertFalse(self.github.by_tag("notes")["draft"])
        self.assertNotIn("notes", [w[1] for w in self.github.writes if len(w) > 1])

    def test_interrupted_run_is_resumed_without_a_duplicate(self):
        upload = self.github.upload_asset
        self.github.upload_asset = lambda *args: (_ for _ in ()).throw(sync.SyncError("network"))
        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100))
        self.github.upload_asset = upload

        self.run_sync(FakeApi(R100))

        self.assertEqual(len(self.github.releases), 1)
        self.assertEqual(self.github.published(), ["v1.0.0"])

    def test_published_file_that_differs_from_the_api_stops_the_run(self):
        self.run_sync(FakeApi(R100))
        self.github.releases[0]["assets"][0]["digest"] = "sha256:" + "f" * 64
        self.github.writes.clear()

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.writes, [])

    def test_damaged_file_does_not_block_a_withdrawal(self):
        self.run_sync(FakeApi(R100, R110))
        self.github.by_tag("v1.0.0")["assets"][0]["digest"] = "sha256:" + "f" * 64

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.published(), ["v1.0.0"])

    def test_an_error_from_the_list_changes_nothing(self):
        api = FakeApi(R100, R110)
        self.run_sync(api)
        self.github.writes.clear()

        for status in (404, 429, 500, 503):
            api.list_status = status
            with self.assertRaises(sync.SyncError):
                self.run_sync(api)

        self.assertEqual(self.github.writes, [])

    def test_release_for_linux_only_is_skipped(self):
        linux = release("2.0.0+40", "2026-12-03T10:00:00Z")
        linux["artifacts"] = [{"platform": "linux", "arch": "x86_64", "kind": "installer"}]

        self.run_sync(FakeApi(R100, linux))

        self.assertEqual(self.github.published(), ["v1.0.0"])
        self.assertEqual(self.github.latest, self.github.by_tag("v1.0.0")["id"])

    def test_dry_run_verifies_downloads_and_writes_nothing(self):
        self.run_sync(FakeApi(R100, R110), dry_run=True)

        self.assertEqual(self.github.writes, [])
        self.assertEqual(len(self.downloads.urls), 4)

    # The updater archive and latest.json.

    def test_a_release_gets_the_installer_the_archive_and_then_the_manifest(self):
        self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.names("v1.0.0"), [
            "Diffgrove_1.0.0-10_aarch64.dmg",
            "Diffgrove_1.0.0-10_aarch64.app.tar.gz",
            "latest.json",
        ])
        self.assertEqual(
            self.github.asset("v1.0.0", ".app.tar.gz")["data"], archive("1.0.0+10"))

    def test_manifest_is_the_server_manifest_in_fixed_bytes(self):
        notes = "- \u2318Z undoes. Thanks @someone, see #12."

        self.run_sync(FakeApi(release("1.0.0+10", "2026-11-25T06:00:10Z", notes)))

        self.assertEqual(
            self.github.asset("v1.0.0", "latest.json")["data"],
            ('{"version":"1.0.0+10","pub_date":"2026-11-25T06:00:10Z",'
             '"notes":"- \u2318Z undoes. Thanks @someone, see #12.",'
             '"platforms":{"darwin-aarch64":{'
             '"url":"https://diffgrove.dev/releases/1.0.0-10/Diffgrove_1.0.0-10_aarch64.app.tar.gz",'
             '"signature":"c2lnbmF0dXJlIG9mIDEuMC4wKzEw"}},'
             '"min_os":{"darwin-aarch64":"26.0"}}').encode("utf-8"),
        )

    def test_release_without_an_archive_gets_only_the_installer(self):
        self.run_sync(FakeApi(installer_only(R100)))

        self.assertEqual(self.github.names("v1.0.0"), ["Diffgrove_1.0.0-10_aarch64.dmg"])
        self.assertEqual(self.github.published(), ["v1.0.0"])

    def test_published_releases_with_only_the_installer_are_completed(self):
        self.run_sync(FakeApi(installer_only(R100), installer_only(R110)))
        self.github.writes.clear()
        self.downloads.urls.clear()

        self.run_sync(FakeApi(R100, R110))

        self.assertEqual(self.github.uploads(), [
            ("v1.0.0", "Diffgrove_1.0.0-10_aarch64.app.tar.gz"),
            ("v1.0.0", "latest.json"),
            ("v1.1.0", "Diffgrove_1.1.0-20_aarch64.app.tar.gz"),
            ("v1.1.0", "latest.json"),
        ])
        self.assertEqual([w[0] for w in self.github.writes], ["upload"] * 4)
        self.assertEqual([url.rsplit(".", 2)[1:] for url in self.downloads.urls],
                         [["tar", "gz"], ["tar", "gz"]])
        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0"])
        self.assertEqual(self.github.latest, self.github.by_tag("v1.1.0")["id"])

    def test_second_run_does_not_ask_for_the_live_manifest(self):
        api = FakeApi(R100, R110)
        self.run_sync(api)
        api.manifest_calls = 0

        self.run_sync(api)

        self.assertEqual(api.manifest_calls, 0)

    def test_two_archives_are_refused(self):
        bad = copy.deepcopy(R100)
        bad["artifacts"].append(copy.deepcopy(bad["artifacts"][0]))

        with self.assertRaisesRegex(sync.SyncError, "more than one updater"):
            self.run_sync(FakeApi(bad))

        self.assertEqual(self.github.writes, [])

    def test_unexpected_archive_metadata_is_refused(self):
        good = R100["artifacts"][0]["url"]
        for field, value in (
            ("url", "https://example.com/Diffgrove_1.0.0-10_aarch64.app.tar.gz"),
            ("url", good.replace("_aarch64", "_x64")),
            ("url", good + "?x=1"),
            ("size", 0),
            ("size", "17"),
            ("size", sync.MAX_SIZE + 1),
            ("sha256", "A" * 64),
            ("signature", None),
            ("signature", ""),
            ("signature", "not base64!"),
            ("signature", "abc=\n"),
            ("signature", "a" * 2049),
            ("min_os", "26.x"),
        ):
            with self.subTest(field=field, value=value):
                bad = copy.deepcopy(R100)
                bad["artifacts"][0][field] = value

                with self.assertRaises(sync.SyncError):
                    self.run_sync(FakeApi(bad))

                self.assertEqual(self.github.writes, [])

    def test_archive_with_the_wrong_hash_or_size_publishes_nothing(self):
        for message, data in (
            ("SHA-256", b"x" * len(archive("1.1.0+20"))),
            ("size", archive("1.1.0+20") + b"x"),
            ("size", archive("1.1.0+20")[:-1]),
        ):
            with self.subTest(data=data):
                self.downloads.broken_archives = {"1.1.0+20": data}

                with self.assertRaisesRegex(sync.SyncError, "app.tar.gz: the " + message):
                    self.run_sync(FakeApi(R100, R110))

                self.assertEqual(self.github.writes, [])

    def test_live_manifest_that_disagrees_publishes_nothing_but_still_hides(self):
        other = FakeApi(R100).get_json("/v1/updates/stable/latest.json")[1]
        for status, manifest in ((200, other), (204, None), (500, None)):
            with self.subTest(status=status):
                self.github = FakeGitHub()
                self.run_sync(FakeApi(R100, R110))
                self.github.writes.clear()
                api = FakeApi(R100, R120)
                api.manifest_status, api.manifest = status, manifest

                with self.assertRaisesRegex(sync.SyncError, "update manifest"):
                    self.run_sync(api)

                self.assertEqual(self.github.writes, [("update", "v1.1.0", ["draft"])])
                self.assertEqual(self.github.published(), ["v1.0.0"])

    def test_live_manifest_that_differs_in_one_field_stops_the_completion(self):
        for field in ("version", "pub_date", "notes", "platforms", "min_os"):
            with self.subTest(field=field):
                self.github = FakeGitHub()
                self.run_sync(FakeApi(installer_only(R100), installer_only(R110)))
                self.github.writes.clear()
                api = FakeApi(R100, R110)
                api.manifest = FakeApi(R100, R110).get_json("/v1/updates/stable/latest.json")[1]
                api.manifest[field] = "other"

                with self.assertRaisesRegex(sync.SyncError, "update manifest"):
                    self.run_sync(api)

                self.assertEqual(self.github.writes, [])

    def test_newest_archive_is_compared_even_below_a_release_without_one(self):
        api = FakeApi(R100, installer_only(R110))

        self.run_sync(api)

        self.assertEqual(api.manifest_calls, 1)
        self.assertIn("latest.json", self.github.names("v1.0.0"))
        self.assertNotIn("latest.json", self.github.names("v1.1.0"))

    def test_dry_run_compares_the_manifest_too(self):
        api = FakeApi(R100)
        api.manifest_status = 204

        with self.assertRaisesRegex(sync.SyncError, "update manifest"):
            self.run_sync(api, dry_run=True)

    def test_new_release_interrupted_before_the_manifest_stays_a_draft_and_is_resumed(self):
        self.github.interrupt = "latest.json"
        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100))
        self.assertEqual(self.github.published(), [])
        self.github.interrupt = None
        self.github.writes.clear()
        self.downloads.urls.clear()

        self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.uploads(), [("v1.0.0", "latest.json")])
        self.assertEqual(self.downloads.urls, [])
        self.assertEqual(self.github.published(), ["v1.0.0"])

    def test_completion_interrupted_before_the_manifest_is_resumed(self):
        self.run_sync(FakeApi(installer_only(R100)))
        self.github.interrupt = "latest.json"
        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100))
        self.github.interrupt = None
        self.github.writes.clear()
        self.downloads.urls.clear()

        self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.uploads(), [("v1.0.0", "latest.json")])
        self.assertEqual(self.downloads.urls, [])
        self.assertEqual(len(self.github.names("v1.0.0")), 3)

    def test_an_upload_that_never_finished_is_replaced(self):
        self.run_sync(FakeApi(R100))
        stuck = self.github.asset("v1.0.0", ".app.tar.gz")
        stuck.update(state="starter", size=0, digest=None)
        self.github.writes.clear()

        self.run_sync(FakeApi(R100))

        self.assertEqual([w[0] for w in self.github.writes], ["delete_asset", "upload"])
        self.assertEqual(self.github.asset("v1.0.0", ".app.tar.gz")["state"], "uploaded")

    def test_changed_published_archive_or_manifest_stops_the_run(self):
        for ending in (".app.tar.gz", "latest.json"):
            with self.subTest(ending=ending):
                self.github = FakeGitHub()
                self.run_sync(FakeApi(R100))
                self.github.asset("v1.0.0", ending)["digest"] = "sha256:" + "f" * 64
                self.github.writes.clear()

                with self.assertRaisesRegex(sync.SyncError, "differs from the API"):
                    self.run_sync(FakeApi(R100, R110))

                self.assertEqual(self.github.writes, [])

    def test_after_the_newest_is_hidden_latest_has_its_own_manifest(self):
        self.run_sync(FakeApi(R100, R110, R120))

        self.run_sync(FakeApi(R100, R110))

        self.assertEqual(self.github.latest, self.github.by_tag("v1.1.0")["id"])
        manifest = json.loads(self.github.asset("v1.1.0", "latest.json")["data"])
        self.assertEqual(manifest["version"], "1.1.0+20")

    def test_a_withdrawn_release_is_not_completed(self):
        self.run_sync(FakeApi(installer_only(R100), installer_only(R110)))

        self.run_sync(FakeApi(R100))

        self.assertTrue(self.github.by_tag("v1.1.0")["draft"])
        self.assertEqual(self.github.names("v1.1.0"), ["Diffgrove_1.1.0-20_aarch64.dmg"])


class LinuxTest(SyncTestCase):
    """The AppImage for Linux on ARM and its signature, part of the release of the same version."""

    def test_a_release_with_linux_gets_the_appimage_and_its_signature_before_the_manifest(self):
        self.run_sync(FakeApi(with_linux(R100)))

        self.assertEqual(self.github.names("v1.0.0"), [
            "Diffgrove_1.0.0-10_aarch64.dmg",
            "Diffgrove_1.0.0-10_aarch64.app.tar.gz",
            "Diffgrove_1.0.0-10_aarch64.AppImage",
            "Diffgrove_1.0.0-10_aarch64.AppImage.sig",
            "latest.json",
        ])
        self.assertEqual(self.github.asset("v1.0.0", ".AppImage")["data"], appimage("1.0.0+10"))
        self.assertEqual(self.github.asset("v1.0.0", ".sig")["data"],
                         signature("installer of 1.0.0+10").encode())

    def test_linux_published_with_the_release_has_the_folder_of_the_release(self):
        self.run_sync(FakeApi(with_linux(R100, folder="")))

        self.assertIn("Diffgrove_1.0.0-10_aarch64.AppImage", self.github.names("v1.0.0"))

    def test_the_manifest_stays_the_one_for_the_mac(self):
        self.run_sync(FakeApi(with_linux(R100)))

        manifest = json.loads(self.github.asset("v1.0.0", "latest.json")["data"])
        self.assertEqual(list(manifest["platforms"]), ["darwin-aarch64"])

    def test_the_text_says_which_file_is_for_which_system(self):
        self.run_sync(FakeApi(with_linux(R100)))

        body = self.github.by_tag("v1.0.0")["body"]
        self.assertIn("macOS 26 or later, Apple silicon · Linux beta on ARM64, glibc 2.38 or later", body)
        self.assertIn("**macOS:** `Diffgrove_1.0.0-10_aarch64.dmg` below.", body)
        self.assertIn("**Linux beta:** `Diffgrove_1.0.0-10_aarch64.AppImage` below", body)
        self.assertIn(hashlib.sha256(appimage("1.0.0+10")).hexdigest(), body)
        self.assertIn(R100["artifacts"][1]["sha256"], body)

    def test_the_text_of_a_release_without_linux(self):
        self.run_sync(FakeApi(R100))

        self.assertEqual(self.github.by_tag("v1.0.0")["body"], "\n".join([
            "<!-- release 1.0.0+10 -->",
            "Released 25 November 2026 · version 1.0.0 (build 10) · macOS 26 or later, Apple silicon",
            "",
            "- Something changed.",
            "",
            "---",
            "**Download:** `Diffgrove_1.0.0-10_aarch64.dmg` below.",
            f"**SHA-256:** `{R100['artifacts'][1]['sha256']}`",
            "",
            'The "Source code" archives that GitHub adds to every release do not contain the app.',
            "",
            OPEN_SOURCE_LINE,
        ]))

    def test_linux_that_joins_later_is_added_to_the_published_release(self):
        self.run_sync(FakeApi(R100, R110))
        self.github.writes.clear()
        self.downloads.urls.clear()

        self.run_sync(FakeApi(R100, with_linux(R110)))

        appimage_name, sig_name = linux_files("1.1.0+20")
        self.assertEqual(self.github.uploads(), [("v1.1.0", appimage_name), ("v1.1.0", sig_name)])
        self.assertEqual([w[0] for w in self.github.writes], ["upload", "upload", "update"])
        self.assertEqual(len(self.downloads.urls), 1)
        self.assertIn("**Linux beta:**", self.github.by_tag("v1.1.0")["body"])
        self.assertEqual(self.github.latest, self.github.by_tag("v1.1.0")["id"])

    def test_the_next_run_after_linux_joined_writes_nothing(self):
        api = FakeApi(with_linux(R100))
        self.run_sync(api)
        self.github.writes.clear()

        self.run_sync(api)

        self.assertEqual(self.github.writes, [])

    def test_withdrawn_linux_takes_its_files_and_leaves_the_mac(self):
        self.run_sync(FakeApi(R100, with_linux(R110)))
        self.github.writes.clear()

        self.run_sync(FakeApi(R100, R110))

        self.assertEqual(self.github.names("v1.1.0"), [
            "Diffgrove_1.1.0-20_aarch64.dmg", "Diffgrove_1.1.0-20_aarch64.app.tar.gz", "latest.json",
        ])
        self.assertEqual([w[0] for w in self.github.writes],
                         ["delete_asset", "delete_asset", "update"])
        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0"])
        self.assertNotIn("Linux", self.github.by_tag("v1.1.0")["body"])
        self.assertEqual(self.github.latest, self.github.by_tag("v1.1.0")["id"])

    def test_restored_linux_is_uploaded_again(self):
        self.run_sync(FakeApi(with_linux(R100)))
        self.run_sync(FakeApi(R100))

        self.run_sync(FakeApi(with_linux(R100)))

        self.assertEqual(self.github.names("v1.0.0")[-2:], linux_files("1.0.0+10"))
        self.assertIn("**Linux beta:**", self.github.by_tag("v1.0.0")["body"])

    def test_withdrawn_linux_goes_even_when_publishing_something_else_fails(self):
        self.run_sync(FakeApi(with_linux(R100)))
        self.downloads.broken = {"1.1.0+20"}

        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeApi(R100, R110))

        self.assertNotIn(linux_files("1.0.0+10")[0], self.github.names("v1.0.0"))

    def test_withdrawn_linux_of_a_draft_is_removed_before_it_is_public_again(self):
        self.run_sync(FakeApi(R100, with_linux(R110)))
        self.run_sync(FakeApi(R100))
        self.github.writes.clear()

        self.run_sync(FakeApi(R100, R110))

        self.assertEqual(self.github.published(), ["v1.0.0", "v1.1.0"])
        self.assertNotIn(linux_files("1.1.0+20")[0], self.github.names("v1.1.0"))
        writes = self.github.writes
        first_delete = next(n for n, w in enumerate(writes) if w[0] == "delete_asset")
        published = next(n for n, w in enumerate(writes) if w[0] == "update" and "draft" in w[2])
        self.assertLess(first_delete, published)

    def test_linux_missing_from_the_list_but_still_served_is_not_removed(self):
        api = FakeApi(with_linux(R100))
        self.run_sync(api)
        self.github.writes.clear()
        lying = FakeApi(with_linux(R100))
        lying.list_without_linux = True

        with self.assertRaisesRegex(sync.SyncError, "Linux"):
            self.run_sync(lying)

        self.assertEqual(self.github.writes, [])

    def test_removing_linux_from_many_releases_needs_the_explicit_switch(self):
        many = [release(f"1.{n}.0+{n}", f"2026-12-0{n}T10:00:00Z") for n in range(1, 4)]
        self.run_sync(FakeApi(*map(with_linux, many)))
        self.github.writes.clear()

        with self.assertRaisesRegex(sync.SyncError, "at once"):
            self.run_sync(FakeApi(*many))
        self.assertEqual(self.github.writes, [])

        self.run_sync(FakeApi(*many), allow_bulk_hide=True)
        self.assertEqual(sum(w[0] == "delete_asset" for w in self.github.writes), 6)

    def test_dry_run_removes_nothing(self):
        self.run_sync(FakeApi(with_linux(R100)))
        self.github.writes.clear()

        self.run_sync(FakeApi(R100), dry_run=True)

        self.assertEqual(self.github.writes, [])

    def test_a_release_for_linux_alone_is_not_copied(self):
        alone = with_linux(release("2.0.0+40", "2026-12-03T10:00:00Z"), folder="")
        alone["artifacts"] = [a for a in alone["artifacts"] if a["platform"] == "linux"]

        self.run_sync(FakeApi(R100, alone))

        self.assertEqual(self.github.published(), ["v1.0.0"])
        self.assertEqual(self.github.names("v1.0.0")[0], "Diffgrove_1.0.0-10_aarch64.dmg")

    def test_a_published_appimage_that_differs_stops_the_run(self):
        self.run_sync(FakeApi(with_linux(R100)))
        self.github.asset("v1.0.0", ".AppImage")["digest"] = "sha256:" + "f" * 64
        self.github.writes.clear()

        with self.assertRaisesRegex(sync.SyncError, "differs from the API"):
            self.run_sync(FakeApi(with_linux(R100)))

        self.assertEqual(self.github.writes, [])

    def test_wrong_appimage_publishes_nothing(self):
        self.downloads.broken_appimage = True

        with self.assertRaisesRegex(sync.SyncError, "AppImage: the SHA-256"):
            self.run_sync(FakeApi(with_linux(R100)))

        self.assertEqual(self.github.writes, [])

    def test_unexpected_appimage_metadata_is_refused(self):
        good = with_linux(R100)["artifacts"][2]["url"]
        for field, value in (
            ("url", "https://example.com/Diffgrove_1.0.0-10_aarch64.AppImage"),
            ("url", good.replace("-linux-arm64/", "-linux-x86_64/")),
            ("url", good.replace("1.0.0-10-linux", "1.1.0-20-linux")),
            ("size", 0),
            ("sha256", "A" * 64),
            ("signature", None),
            ("signature", "not base64!"),
            ("min_os", "2.x"),
        ):
            with self.subTest(field=field, value=value):
                bad = with_linux(R100)
                bad["artifacts"][2][field] = value

                with self.assertRaises(sync.SyncError):
                    self.run_sync(FakeApi(bad))

                self.assertEqual(self.github.writes, [])


class TwoLinuxBuildsTest(SyncTestCase):
    """ARM64 and x86-64 join a release one after the other, and each leaves alone."""

    def test_both_builds_are_uploaded_before_the_manifest_and_named_in_the_text(self):
        self.run_sync(FakeApi(with_linux(with_linux(R100), arch="x86_64")))

        self.assertEqual(self.github.names("v1.0.0"), [
            "Diffgrove_1.0.0-10_aarch64.dmg",
            "Diffgrove_1.0.0-10_aarch64.app.tar.gz",
            *linux_files("1.0.0+10"),
            *linux_files("1.0.0+10", "x86_64"),
            "latest.json",
        ])
        self.assertEqual(self.github.asset("v1.0.0", "x86_64.AppImage")["data"],
                         appimage("1.0.0+10 x86_64"))
        body = self.github.by_tag("v1.0.0")["body"]
        self.assertIn("Linux beta on ARM64 and x86-64, glibc 2.38 or later", body)
        self.assertIn("**Linux beta, ARM64:** `Diffgrove_1.0.0-10_aarch64.AppImage` below", body)
        self.assertIn("**Linux beta, x86-64:** `Diffgrove_1.0.0-10_x86_64.AppImage` below", body)
        x86_part = body[body.index("**Linux beta, x86-64:**"):]
        self.assertIn(sync.X86_LIMITS, x86_part)
        self.assertEqual(body.count(sync.X86_LIMITS), 1)

    def test_the_limits_sentence_goes_with_x86_only(self):
        self.run_sync(FakeApi(with_linux(R100), with_linux(R110, arch="x86_64")))

        self.assertNotIn(sync.X86_LIMITS, self.github.by_tag("v1.0.0")["body"])
        self.assertIn(sync.X86_LIMITS, self.github.by_tag("v1.1.0")["body"])

    def test_x86_that_joins_later_adds_its_two_files_once(self):
        self.run_sync(FakeApi(with_linux(R100)))
        before = copy.deepcopy(self.github.by_tag("v1.0.0"))
        self.github.writes.clear()
        self.downloads.urls.clear()
        api = FakeApi(with_linux(with_linux(R100), arch="x86_64"))

        self.run_sync(api)

        self.assertEqual(self.github.uploads(),
                         [("v1.0.0", name) for name in linux_files("1.0.0+10", "x86_64")])
        self.assertEqual([w[0] for w in self.github.writes], ["upload", "upload", "update"])
        self.assertEqual(len(self.downloads.urls), 1)
        after = self.github.by_tag("v1.0.0")
        self.assertEqual(after["assets"][:len(before["assets"])], before["assets"])
        digest = hashlib.sha256(appimage("1.0.0+10")).hexdigest()
        self.assertIn(digest, before["body"])
        self.assertIn(digest, after["body"])
        self.assertIn(hashlib.sha256(appimage("1.0.0+10 x86_64")).hexdigest(), after["body"])
        self.github.writes.clear()
        self.run_sync(api)
        self.assertEqual(self.github.writes, [])

    def test_x86_taken_back_leaves_arm_and_its_text(self):
        self.run_sync(FakeApi(with_linux(R100)))
        arm_only = self.github.by_tag("v1.0.0")["body"]
        self.run_sync(FakeApi(with_linux(with_linux(R100), arch="x86_64")))

        self.run_sync(FakeApi(with_linux(R100)))

        names = self.github.names("v1.0.0")
        self.assertEqual([n for n in names if "AppImage" in n], linux_files("1.0.0+10"))
        self.assertEqual(self.github.by_tag("v1.0.0")["body"], arm_only)

    def test_x86_missing_from_the_list_but_still_served_is_not_removed(self):
        both = with_linux(with_linux(R100), arch="x86_64")
        self.run_sync(FakeApi(both))
        self.github.writes.clear()
        lying = FakeApi(both)
        lying.list_without_linux = True

        with self.assertRaisesRegex(sync.SyncError, "does not agree"):
            self.run_sync(lying)

        self.assertEqual(self.github.writes, [])


class OpenSourceLineTest(SyncTestCase):
    """The line about the open source parts, and how releases published before it get it."""

    def setUp(self):
        super().setUp()
        self.many = [release(f"1.{n}.0+{n}", f"2026-11-{n:02}T10:00:00Z") for n in range(1, 26)]

    def publish_without_the_line(self):
        self.run_sync(FakeApi(*self.many))
        for row in self.github.releases:
            row["body"] = row["body"].removesuffix("\n\n" + OPEN_SOURCE_LINE)
        self.github.writes.clear()
        self.downloads.urls.clear()

    def with_the_line(self):
        return [r["tag_name"] for r in self.github.releases if r["body"].endswith(OPEN_SOURCE_LINE)]

    def test_a_new_release_ends_with_the_line(self):
        for item in (R100, with_linux(R110)):
            self.github = FakeGitHub()
            self.run_sync(FakeApi(item))

            self.assertTrue(self.github.releases[0]["body"].endswith("\n\n" + OPEN_SOURCE_LINE))

    def test_older_releases_get_it_a_few_per_run_newest_first_and_no_file_is_touched(self):
        self.publish_without_the_line()
        files = [copy.deepcopy(r["assets"]) for r in self.github.releases]
        api = FakeApi(*self.many)

        for done in (10, 20, 25):
            self.run_sync(api)
            self.assertEqual(sorted(self.with_the_line()),
                             sorted(f"v1.{n}.0" for n in range(26 - done, 26)))

        self.assertEqual({w[0] for w in self.github.writes}, {"update"})
        self.assertEqual(self.downloads.urls, [])
        self.assertEqual([r["assets"] for r in self.github.releases], files)
        self.github.writes.clear()
        self.run_sync(api)
        self.assertEqual(self.github.writes, [])

    def test_the_run_says_how_many_texts_wait(self):
        self.publish_without_the_line()
        lines = []

        sync.sync(FakeApi(*self.many), self.github, self.downloads, log=lines.append)

        self.assertIn("15 texts wait for the next runs", lines[-1])

    def test_a_release_that_gets_files_gets_its_text_in_the_same_run(self):
        self.publish_without_the_line()
        oldest = self.many[0]

        self.run_sync(FakeApi(with_linux(oldest), *self.many[1:]))

        self.assertIn("**Linux beta:**", self.github.by_tag("v1.1.0")["body"])
        self.assertEqual(len(self.with_the_line()), 11)


class TransportTest(unittest.TestCase):
    """The two adapters that talk to the outside, with the outside replaced."""

    def test_no_content_from_the_release_api_is_a_status_not_a_parse_error(self):
        response = io.BytesIO(b"")
        response.status = 204
        with mock.patch.object(sync, "open_url", return_value=response):
            self.assertEqual(sync.ReleaseApi().get_json("/x"), (204, {}))

    def test_every_file_is_uploaded_with_its_content_type(self):
        done = subprocess.CompletedProcess([], 0, stdout="{}", stderr="")
        with mock.patch.object(sync.subprocess, "run", return_value=done) as run:
            for name in ("a.dmg", "a.app.tar.gz", "latest.json", "a.AppImage", "a.AppImage.sig"):
                sync.GitHub("o/r").upload_asset(1, "/tmp/" + name, name)

        headers = [call.args[0][call.args[0].index("--header") + 1] for call in run.call_args_list]
        self.assertEqual(headers, [
            "Content-Type: application/x-apple-diskimage",
            "Content-Type: application/gzip",
            "Content-Type: application/json",
            "Content-Type: application/octet-stream",
            "Content-Type: text/plain",
        ])


if __name__ == "__main__":
    unittest.main()
