#!/usr/bin/env python3
"""Mirror the stable Diffgrove releases of the public release API to GitHub Releases.

The API is the source of truth. A release it offers is published here with its installer and notes; a
release it no longer offers is turned back into a draft, which hides it. Everything that comes from
the API is treated as untrusted input: strict patterns for what becomes a name or an address, the
installer checked by size and SHA-256 before anything is published, and the notes only ever sent as
JSON data. Running it again changes nothing. See docs/release-sync.md.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.diffgrove.dev"
DOWNLOAD_BASE = "https://diffgrove.dev/releases/"
USER_AGENT = "release-sync/1.0"
# Hiding more than this many releases in one run needs --allow-bulk-hide.
MAX_HIDE = 2
MAX_SIZE = 1_000_000_000
MAX_NOTES = 60_000

NUMBER = r"(?:0|[1-9][0-9]{0,8})"
VERSION = re.compile(rf"({NUMBER}\.{NUMBER}\.{NUMBER})\+({NUMBER})")
SHA256 = re.compile(r"[0-9a-f]{64}")
OS_VERSION = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){0,2}")
# The first line of every release this script owns. Releases without it are never touched.
MARKER = re.compile(r"<!-- release ([0-9.]+\+[0-9]+) -->")


class SyncError(Exception):
    """Something does not add up. The run stops and fails."""


class Release:
    def __init__(self, item):
        try:
            version = item["version"]
            match = VERSION.fullmatch(version)
            if not match or item["channel"] != "stable":
                raise SyncError(f"unexpected version or channel: {version!r}")
            self.version = version
            self.number, self.build = match.group(1), match.group(2)
            self.released_at = item["released_at"]
            self.date = datetime.datetime.strptime(self.released_at, "%Y-%m-%dT%H:%M:%SZ")
            notes = item["notes_md"]
            if not isinstance(notes, str) or len(notes) > MAX_NOTES:
                raise SyncError(f"{version}: notes are missing or too long")
            self.notes = notes
            self.installer = self._installer(item["artifacts"])
        except (KeyError, TypeError, ValueError) as problem:
            raise SyncError(f"malformed release in the API answer: {problem!r}") from problem

    def _installer(self, artifacts):
        found = [
            a for a in artifacts
            if (a["platform"], a["arch"], a["kind"]) == ("macos", "arm64", "installer")
        ]
        if not found:
            return None  # a release without a Mac installer is not copied
        if len(found) > 1:
            raise SyncError(f"{self.version}: more than one installer")
        artifact = found[0]
        name = f"Diffgrove_{self.number}-{self.build}_aarch64.dmg"
        url = f"{DOWNLOAD_BASE}{self.number}-{self.build}/{name}"
        size, digest, min_os = artifact["size"], artifact["sha256"], artifact["min_os"]
        if artifact["url"] != url:
            raise SyncError(f"{self.version}: unexpected download address {artifact['url']!r}")
        if type(size) is not int or not 0 < size <= MAX_SIZE:
            raise SyncError(f"{self.version}: unexpected size {size!r}")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise SyncError(f"{self.version}: unexpected SHA-256")
        if not isinstance(min_os, str) or not OS_VERSION.fullmatch(min_os):
            raise SyncError(f"{self.version}: unexpected minimum system")
        return {"name": name, "url": url, "size": size, "sha256": digest, "min_os": min_os}

    @property
    def order(self):
        return tuple(int(part) for part in self.number.split(".")) + (int(self.build),)


def neutralize(text):
    """Stop GitHub from turning words of the notes into mentions and issue links."""
    text = text.replace("\r\n", "\n").replace("<!--", "&lt;!--")
    text = re.sub(r"(?<![A-Za-z0-9_.])@(?=[A-Za-z0-9])", "@\u200b", text)
    text = re.sub(r"#(?=[0-9])", "#\u200b", text)
    return re.sub(r"\b(GH-)(?=[0-9])", "\\1\u200b", text, flags=re.IGNORECASE)


def title(release):
    return f"Diffgrove {release.number}"


def body(release):
    installer = release.installer
    system = installer["min_os"].removesuffix(".0")
    day = f"{release.date.day} {release.date.strftime('%B %Y')}"
    return "\n".join([
        f"<!-- release {release.version} -->",
        f"Released {day} · version {release.number} (build {release.build}) · "
        f"macOS {system} or later, Apple silicon",
        "",
        neutralize(release.notes).strip(),
        "",
        "---",
        f"**Download:** `{installer['name']}` below.",
        f"**SHA-256:** `{installer['sha256']}`",
        "",
        "The \"Source code\" archives that GitHub adds to every release do not contain the app.",
    ])


def fetch(api):
    """Every stable release the API offers, newest version first, and the newest Mac release."""
    releases, after = [], None
    for _ in range(100):
        query = {"channel": "stable", "limit": "100"}
        if after is not None:
            query["after"] = after
        status, page = api.get_json("/v1/releases?" + urllib.parse.urlencode(query))
        if status != 200 or not isinstance(page.get("items"), list):
            raise SyncError(f"the release list answered {status}")
        releases += [Release(item) for item in page["items"]]
        after = page.get("next")
        if after is None:
            break
    else:
        raise SyncError("the release list does not end")
    if not releases:
        raise SyncError("the release list is empty: nothing is changed")
    if len({r.version for r in releases}) != len(releases):
        raise SyncError("the release list repeats a version")

    status, item = api.get_json("/v1/releases/latest?platform=macos&arch=arm64")
    if status != 200:
        raise SyncError(f"the latest release answered {status}")
    latest = Release(item)
    with_installer = [r for r in releases if r.installer]
    if not with_installer or max(with_installer, key=lambda r: r.order).version != latest.version:
        raise SyncError(f"the list and the latest release ({latest.version}) disagree")
    return releases, latest


def marked_version(row):
    first = (row.get("body") or "").split("\n", 1)[0].strip()
    match = MARKER.fullmatch(first)
    return match.group(1) if match else None


def owned_releases(github):
    owned = {}
    for row in github.list_releases():
        version = marked_version(row)
        if version is None:
            continue
        if version in owned:
            raise SyncError(f"two releases on GitHub carry version {version}: delete one by hand")
        owned[version] = row
    return owned


def has_asset(row, installer):
    """True when the file is there and is the right one, False when it has to be uploaded."""
    for asset in row["assets"]:
        if asset["name"] != installer["name"]:
            continue
        same = asset.get("state") == "uploaded" and asset["size"] == installer["size"]
        if same and asset.get("digest") not in (None, "sha256:" + installer["sha256"]):
            same = False
        return same
    return False


def verified_download(download, installer, directory):
    path = os.path.join(directory, installer["name"])
    download(installer["url"], path, installer["size"] + 1)
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    if os.path.getsize(path) != installer["size"]:
        raise SyncError(f"{installer['name']}: the size does not match")
    if digest.hexdigest() != installer["sha256"]:
        raise SyncError(f"{installer['name']}: the SHA-256 does not match")
    return path


def free_tag(github, taken, release):
    """v1.2.3, or v1.2.3+45 when another build of 1.2.3 already holds it."""
    for tag in (f"v{release.number}", f"v{release.version}"):
        if tag not in taken and github.tag_message(tag) in (None, f"Release {release.version}"):
            return tag
    raise SyncError(f"{release.version}: no free tag")


def sync(api, github, download, *, log=print, dry_run=False, allow_bulk_hide=False):
    releases, latest = fetch(api)
    owned = owned_releases(github)
    offered = {r.version for r in releases}

    withdrawn = [v for v, row in owned.items() if v not in offered and not row["draft"]]
    if len(withdrawn) > MAX_HIDE and not allow_bulk_hide:
        raise SyncError(f"{len(withdrawn)} releases would be hidden at once: {', '.join(withdrawn)}")
    for version in withdrawn:
        status, _ = api.get_json("/v1/releases/" + urllib.parse.quote(version, safe=""))
        if status != 404:
            raise SyncError(f"{version} is not listed but answers {status}: nothing is hidden")

    # Hide first: a failure further down must not keep a withdrawn release public.
    for version in withdrawn:
        log(f"hide {version}: the API no longer offers it")
        if not dry_run:
            github.update_release(owned[version]["id"], draft=True)

    # A published file is never replaced: a difference means somebody has to look.
    for release in releases:
        row = owned.get(release.version)
        if row and release.installer and not row["draft"] and not has_asset(row, release.installer):
            raise SyncError(f"{release.version}: the published file differs from the API")

    pending = sorted(
        (r for r in releases
         if r.installer and (r.version not in owned or owned[r.version]["draft"])),
        key=lambda r: r.order,
    )
    with tempfile.TemporaryDirectory() as directory:
        # Verify every file that is about to be uploaded before the first one is published.
        paths = {}
        for release in pending:
            row = owned.get(release.version)
            if row is None or not has_asset(row, release.installer):
                log(f"verify {release.installer['name']}")
                paths[release.version] = verified_download(download, release.installer, directory)

        taken = {row["tag_name"] for row in github.list_releases()}
        for release in pending:
            row = owned.get(release.version)
            log(f"publish {release.version}")
            if dry_run:
                continue
            if row is None:
                tag = free_tag(github, taken, release)
                taken.add(tag)
                if github.tag_message(tag) is None:
                    github.create_tag(tag, f"Release {release.version}", release.released_at)
                row = github.create_draft(tag, title(release), body(release))
            if release.version in paths:
                for asset in row["assets"]:
                    if asset["name"] == release.installer["name"]:
                        github.delete_asset(asset["id"])
                asset = github.upload_asset(
                    row["id"], paths[release.version], release.installer["name"]
                )
                if not has_asset({"assets": [asset]}, release.installer):
                    raise SyncError(f"{release.version}: the uploaded file does not match")
            github.update_release(
                row["id"], draft=False, name=title(release), body=body(release),
                make_latest="true" if release.version == latest.version else "false",
            )

    published_now = {r.version for r in pending}
    for release in releases:
        row = owned.get(release.version)
        if not row or not release.installer or release.version in published_now:
            continue
        wanted = {"name": title(release), "body": body(release)}
        if wanted["name"] != row["name"] or wanted["body"] != row["body"].replace("\r\n", "\n"):
            log(f"update the notes of {release.version}")
            if not dry_run:
                github.update_release(row["id"], **wanted)

    if not dry_run:
        newest = owned_releases(github).get(latest.version)
        if newest is None or newest["draft"]:
            raise SyncError(f"{latest.version} is not published")
        if github.latest_release_id() != newest["id"]:
            log(f"mark {latest.version} as latest")
            github.update_release(newest["id"], make_latest="true")
    log(f"done: {len(releases)} offered, {len(pending)} published, {len(withdrawn)} hidden"
        + (" (dry run, nothing written)" if dry_run else ""))


def open_url(url, timeout=120):
    """GET with a few retries for the errors that pass on their own."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(4):
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500 or attempt == 3:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 3:
                raise
        time.sleep(5 * (attempt + 1))


class ReleaseApi:
    def get_json(self, path):
        try:
            with open_url(API_BASE + path) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, {}
        except (urllib.error.URLError, TimeoutError, ValueError) as problem:
            raise SyncError(f"the release API cannot be read: {problem}") from problem


def download_file(url, target, limit):
    try:
        with open_url(url) as response, open(target, "wb") as file:
            left = limit
            while left > 0:
                chunk = response.read(min(left, 1 << 20))
                if not chunk:
                    break
                file.write(chunk)
                left -= len(chunk)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as problem:
        raise SyncError(f"download failed: {url}: {problem}") from problem


class GitHub:
    """The repository, through the `gh` command and the token it finds in GH_TOKEN."""

    # The only file behind a release tag, so that the "Source code" archives explain themselves.
    NOTE = (
        "# Diffgrove\n\nThe source code of the app is not public, and this archive does not contain it.\n"
        "Download the app (the .dmg file) from the release page.\n"
    )
    AUTHOR = {"name": "Diffgrove", "email": "support@diffgrove.dev"}

    def __init__(self, repository):
        if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", repository):
            raise SyncError(f"unexpected repository name {repository!r}")
        self.base = f"repos/{repository}"

    def _call(self, method, path, payload=None, extra=(), missing_ok=False):
        command = ["gh", "api", "--method", method, path, *extra]
        if payload is not None:
            command += ["--input", "-"]
        done = subprocess.run(
            command,
            input=None if payload is None else json.dumps(payload),
            capture_output=True, text=True, check=False,
        )
        if done.returncode != 0:
            if missing_ok and "HTTP 404" in done.stderr:
                return None
            raise SyncError(f"GitHub {method} {path}: {done.stderr.strip()[:500]}")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def list_releases(self):
        rows = []
        for page in range(1, 51):
            chunk = self._call("GET", f"{self.base}/releases?per_page=100&page={page}")
            rows += chunk
            if len(chunk) < 100:
                return rows
        raise SyncError("too many releases on GitHub")

    def tag_message(self, tag):
        quoted = urllib.parse.quote(tag, safe="")
        ref = self._call("GET", f"{self.base}/git/ref/tags/{quoted}", missing_ok=True)
        if ref is None:
            return None
        if ref["object"]["type"] != "commit":
            return ""
        commit = self._call("GET", f"{self.base}/git/commits/{ref['object']['sha']}")
        return commit["message"].strip()

    def create_tag(self, tag, message, date):
        """A tag on a small commit of its own: GitHub orders releases by the date of that commit."""
        tree = self._call("POST", f"{self.base}/git/trees", {"tree": [
            {"path": "README.md", "mode": "100644", "type": "blob", "content": self.NOTE}
        ]})
        author = dict(self.AUTHOR, date=date)
        commit = self._call("POST", f"{self.base}/git/commits", {
            "message": message, "tree": tree["sha"], "parents": [],
            "author": author, "committer": author,
        })
        self._call("POST", f"{self.base}/git/refs", {"ref": f"refs/tags/{tag}", "sha": commit["sha"]})

    def create_draft(self, tag, name, body):
        return self._call("POST", f"{self.base}/releases",
                          {"tag_name": tag, "name": name, "body": body, "draft": True})

    def update_release(self, release_id, **fields):
        self._call("PATCH", f"{self.base}/releases/{int(release_id)}", fields)

    def upload_asset(self, release_id, path, name):
        url = (f"https://uploads.github.com/{self.base}/releases/{int(release_id)}/assets"
               f"?name={urllib.parse.quote(name)}")
        return self._call("POST", url, extra=(
            "--header", "Content-Type: application/x-apple-diskimage", "--input", path))

    def delete_asset(self, asset_id):
        self._call("DELETE", f"{self.base}/releases/assets/{int(asset_id)}")

    def latest_release_id(self):
        row = self._call("GET", f"{self.base}/releases/latest", missing_ok=True)
        return None if row is None else row["id"]


class NoGitHub:
    """A dry run without a repository: as if nothing were published yet."""

    def list_releases(self):
        return []


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--repo", help="owner/name of the repository to publish to")
    parser.add_argument("--dry-run", action="store_true",
                        help="read and verify, write nothing; without --repo GitHub counts as empty")
    parser.add_argument("--allow-bulk-hide", action="store_true",
                        help=f"allow hiding more than {MAX_HIDE} releases in one run")
    options = parser.parse_args(arguments)
    if not options.repo and not options.dry_run:
        parser.error("--repo is required unless --dry-run")
    try:
        github = GitHub(options.repo) if options.repo else NoGitHub()
        sync(ReleaseApi(), github, download_file,
             dry_run=options.dry_run, allow_bulk_hide=options.allow_bulk_hide,
             log=lambda line: print(line, flush=True))
    except SyncError as problem:
        print(f"::error::{problem}".replace("\n", " "), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
