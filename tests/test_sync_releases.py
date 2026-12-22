"""Tests of scripts/sync_releases.py against an in-memory release API and an in-memory GitHub."""

import copy
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import sync_releases as sync  # noqa: E402


def payload(version):
    return ("dmg of " + version).encode()


def release(version, released_at, notes="- Something changed."):
    xyz, build = version.split("+")
    name = f"Diffgrove_{xyz}-{build}_aarch64.dmg"
    data = payload(version)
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
                "url": f"https://diffgrove.dev/releases/{xyz}-{build}/{name[:-4]}.app.tar.gz",
                "sha256": "0" * 64,
                "size": 1,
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
        self.list_status = 200

    def get_json(self, path):
        rows = sorted(self.releases, key=order, reverse=True)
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
        data = Path(path).read_bytes()
        self.counter += 1
        asset = {
            "id": self.counter,
            "name": name,
            "size": len(data),
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "state": "uploaded",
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


class Downloads:
    def __init__(self):
        self.urls = []
        self.broken = set()

    def __call__(self, url, target, limit):
        self.urls.append(url)
        name = url.rsplit("/", 1)[1]
        xyz, build = name[len("Diffgrove_"):-len("_aarch64.dmg")].split("-")
        data = payload(f"{xyz}+{build}")
        if f"{xyz}+{build}" in self.broken:
            data = b"x" * len(data)
        Path(target).write_bytes(data[:limit])


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.downloads = Downloads()

    def run_sync(self, api, **options):
        return sync.sync(api, self.github, self.downloads, log=lambda line: None, **options)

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
        self.assertEqual(kinds, ["tag", "create", "upload", "update"])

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
        self.run_sync(FakeApi(R100))
        self.github.writes.clear()

        self.run_sync(FakeApi(release("1.0.0+10", "2026-11-25T06:00:10Z", "- Corrected.")))

        self.assertEqual(self.github.writes, [("update", "v1.0.0", ["body", "name"])])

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
        self.assertEqual(len(self.downloads.urls), 2)


if __name__ == "__main__":
    unittest.main()
