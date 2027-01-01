#!/usr/bin/env python3
"""Mirror the stable Diffgrove releases of the public release API to GitHub Releases.

The API is the source of truth. A release it offers for the Mac is published here with its installer,
the archive the app updates itself from, the update manifest (latest.json) and the notes, and with the
AppImages for Linux (ARM64, x86-64) and their signatures once the API offers them for that version. A
release the API no longer offers is turned back into a draft, which hides it; when only a Linux build
is taken back, only its two files are removed. Everything that comes from the API is treated as
untrusted input: strict patterns for what becomes a name or an address, every file checked by size
and SHA-256 before anything is published, and the notes only ever sent as JSON data. Running it again
changes nothing. See docs/release-sync.md.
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
# The Linux builds a release can have: the API's architecture, its name in file names, its name in text.
LINUX = (("arm64", "aarch64", "ARM64"), ("x86_64", "x86_64", "x86-64"))
# Added under the x86-64 file.
X86_LIMITS = "The limits of the Linux beta in the notes above apply to this build too."
# Hiding more than this many releases, or removing the Linux files of more, needs --allow-bulk-hide.
MAX_HIDE = 2
# A change of the text every release has reaches old releases a few per run.
MAX_REWRITES = 10
# The app includes programs under the GPL and the LGPL: every release says where their sources are.
OPEN_SOURCE = ("Diffgrove includes open source software. Licenses and source code of those parts: "
               "https://diffgrove.dev/open-source")
MAX_SIZE = 1_000_000_000
MAX_NOTES = 60_000

NUMBER = r"(?:0|[1-9][0-9]{0,8})"
VERSION = re.compile(rf"({NUMBER}\.{NUMBER}\.{NUMBER})\+({NUMBER})")
SHA256 = re.compile(r"[0-9a-f]{64}")
OS_VERSION = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){0,2}")
# The shape the release server accepts. Whether a signature is genuine is for the app to check.
SIGNATURE = re.compile(r"[A-Za-z0-9+/]+={0,2}")
MAX_SIGNATURE = 2048
MANIFEST = "latest.json"
MANIFEST_PATH = "/v1/updates/stable/latest.json"
CONTENT_TYPES = {
    ".dmg": "application/x-apple-diskimage",
    ".tar.gz": "application/gzip",
    ".json": "application/json",
    ".AppImage": "application/octet-stream",
    ".sig": "text/plain",
}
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
            stem = f"Diffgrove_{self.number}-{self.build}_aarch64"
            folder = f"{self.number}-{self.build}"
            self.installer = self._artifact(
                item["artifacts"], "macos", "installer", f"{stem}.dmg", [folder])
            self.updater = self._artifact(
                item["artifacts"], "macos", "updater", f"{stem}.app.tar.gz", [folder])
            # A release for Linux alone is not copied, so its files are not looked at. Linux that
            # joined the release later is in its own folder, Linux published with it is not.
            self.linux_names, self.linux = {}, {}
            for arch, file_arch, _ in LINUX:
                name = f"Diffgrove_{self.number}-{self.build}_{file_arch}.AppImage"
                self.linux_names[arch] = [name, f"{name}.sig"]
                if self.installer is not None:
                    found = self._artifact(item["artifacts"], "linux", "installer", name,
                                           [f"{folder}-linux-{arch}", folder], arch)
                    if found:
                        self.linux[arch] = found
            self.files = self._files()
        except (KeyError, TypeError, ValueError) as problem:
            raise SyncError(f"malformed release in the API answer: {problem!r}") from problem

    def _artifact(self, artifacts, platform, kind, name, folders, arch="arm64"):
        """The artifact of one system, kind and architecture, checked, or None when there is none."""
        found = [
            a for a in artifacts
            if (a["platform"], a["arch"], a["kind"]) == (platform, arch, kind)
        ]
        if not found:
            return None
        if len(found) > 1:
            raise SyncError(f"{self.version}: more than one {kind}")
        artifact = found[0]
        url = artifact["url"]
        size, digest, min_os = artifact["size"], artifact["sha256"], artifact["min_os"]
        if url not in [f"{DOWNLOAD_BASE}{folder}/{name}" for folder in folders]:
            raise SyncError(f"{self.version}: unexpected download address {artifact['url']!r}")
        if type(size) is not int or not 0 < size <= MAX_SIZE:
            raise SyncError(f"{self.version}: unexpected {kind} size {size!r}")
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise SyncError(f"{self.version}: unexpected {kind} SHA-256")
        if not isinstance(min_os, str) or not OS_VERSION.fullmatch(min_os):
            raise SyncError(f"{self.version}: unexpected minimum system")
        checked = {"name": name, "url": url, "size": size, "sha256": digest, "min_os": min_os}
        if kind == "updater" or platform == "linux":
            signature = artifact["signature"]
            if (not isinstance(signature, str) or len(signature) > MAX_SIGNATURE
                    or not SIGNATURE.fullmatch(signature)):
                raise SyncError(f"{self.version}: unexpected signature")
            checked["signature"] = signature
        return checked

    def _files(self):
        """What the release on GitHub has to hold, in upload order: the manifest comes last, so that
        it never names an archive that is not there yet. A release without a Mac installer is not
        copied, one without an updater archive gets no manifest, one without Linux no AppImage."""
        if self.installer is None:
            return []
        files = [self.installer]
        if self.updater is not None:
            files.append(self.updater)
        for arch, linux in self.linux.items():
            # The signature file holds the signature the API gives: the app of Linux checks it.
            signature = linux["signature"].encode("ascii")
            files += [linux, self._written(self.linux_names[arch][1], signature)]
        if self.updater is not None:
            files.append(self._written(MANIFEST, self._manifest()))
        return files

    @staticmethod
    def _written(name, data):
        """A file this script writes itself, not one it downloads."""
        return {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "data": data}

    def _manifest(self):
        """latest.json with the content of the server's manifest: the addresses stay the server's,
        the notes stay as written. The bytes depend only on the release, so another run produces
        the same file."""
        updater = self.updater
        content = {
            "version": self.version,
            "pub_date": self.released_at,
            "notes": self.notes,
            "platforms": {"darwin-aarch64": {
                "url": updater["url"], "signature": updater["signature"],
            }},
            "min_os": {"darwin-aarch64": updater["min_os"]},
        }
        return json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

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
    installer, linux = release.installer, release.linux
    system = installer["min_os"].removesuffix(".0")
    day = f"{release.date.day} {release.date.strftime('%B %Y')}"
    head = (f"Released {day} · version {release.number} (build {release.build}) · "
            f"macOS {system} or later, Apple silicon")
    if not linux:
        download = [
            f"**Download:** `{installer['name']}` below.",
            f"**SHA-256:** `{installer['sha256']}`",
        ]
    else:
        words = {arch: word for arch, _, word in LINUX}
        glibc = max((a["min_os"] for a in linux.values()),
                    key=lambda v: tuple(int(part) for part in v.split(".")))
        head += (f" · Linux beta on {' and '.join(words[arch] for arch in linux)}, "
                 f"glibc {glibc} or later")
        download = [
            f"**macOS:** `{installer['name']}` below.",
            f"**SHA-256:** `{installer['sha256']}`",
        ]
        for arch, build in linux.items():
            label = "Linux beta" if len(linux) == 1 else f"Linux beta, {words[arch]}"
            download += [
                "",
                f"**{label}:** `{build['name']}` below, "
                f"its signature in `{release.linux_names[arch][1]}`.",
                f"**SHA-256:** `{build['sha256']}`",
            ]
            # The signed notes of a release may name ARM64 alone: say that their limits hold here.
            if arch == "x86_64":
                download.append(X86_LIMITS)
    return "\n".join([
        f"<!-- release {release.version} -->",
        head,
        "",
        neutralize(release.notes).strip(),
        "",
        "---",
        *download,
        "",
        "The \"Source code\" archives that GitHub adds to every release do not contain the app.",
        "",
        OPEN_SOURCE,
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


def find_asset(row, name):
    return next((asset for asset in row["assets"] if asset["name"] == name), None)


def is_same(asset, file):
    """An asset that is complete and carries exactly this file."""
    return (asset.get("state") == "uploaded" and asset["size"] == file["size"]
            and asset.get("digest") in (None, "sha256:" + file["sha256"]))


def differing(row, release):
    """The files of a release that hold something else than they should. An upload that never
    finished is not one of them: nobody can download it, so it is uploaded again."""
    names = []
    for file in release.files:
        asset = find_asset(row, file["name"])
        if asset and asset.get("state") == "uploaded" and not is_same(asset, file):
            names.append(file["name"])
    return names


def lacking(row, release):
    """The files still to be uploaded to a release; row is None before the release exists."""
    if row is None:
        return release.files
    return [
        file for file in release.files
        if not (asset := find_asset(row, file["name"])) or not is_same(asset, file)
    ]


def verified_download(download, file, directory):
    path = os.path.join(directory, file["name"])
    download(file["url"], path, file["size"] + 1)
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    if os.path.getsize(path) != file["size"]:
        raise SyncError(f"{file['name']}: the size does not match")
    if digest.hexdigest() != file["sha256"]:
        raise SyncError(f"{file['name']}: the SHA-256 does not match")
    return path


def prepare(download, file, directory):
    """A local copy of one file to upload: downloaded and verified, or written here (latest.json)."""
    if "data" not in file:
        return verified_download(download, file, directory)
    path = os.path.join(directory, file["name"])
    with open(path, "wb") as stream:
        stream.write(file["data"])
    return path


def check_live_manifest(api, release):
    """latest.json of the newest release has to say what the server says right now. Anything else
    (a difference, no manifest, an error) means nothing may be published."""
    status, live = api.get_json(MANIFEST_PATH)
    if status != 200:
        raise SyncError(f"the update manifest answered {status}: nothing is published")
    if live != json.loads(next(f["data"] for f in release.files if f["name"] == MANIFEST)):
        raise SyncError(f"{release.version}: latest.json would differ from the live update "
                        "manifest: nothing is published")


def linux_taken_back(api, releases, owned, allow_bulk_hide):
    """The releases on GitHub that still hold files of Linux the API no longer offers, each with
    those files. As for hiding, the API has to say so twice, and not for too many at once."""
    found = []
    for release in releases:
        row = owned.get(release.version)
        if row and release.installer:
            assets = [a for arch, names in release.linux_names.items() if arch not in release.linux
                      for name in names if (a := find_asset(row, name))]
            if assets:
                found.append((release, row, assets))
    if len(found) > MAX_HIDE and not allow_bulk_hide:
        versions = ", ".join(release.version for release, _, _ in found)
        raise SyncError(f"Linux files of {len(found)} releases would be removed at once: {versions}")
    for release, _, assets in found:
        status, item = api.get_json("/v1/releases/" + urllib.parse.quote(release.version, safe=""))
        removed = {asset["name"] for asset in assets}
        if status != 200 or any(removed & set(release.linux_names[arch])
                                for arch in Release(item).linux):
            raise SyncError(f"{release.version}: the list has no Linux file, the release itself "
                            f"answers {status} and does not agree: nothing is removed")
    return found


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

    for release, row, assets in linux_taken_back(api, releases, owned, allow_bulk_hide):
        log(f"remove {', '.join(a['name'] for a in assets)} from {release.version}: "
            "the API no longer offers Linux")
        if dry_run:
            continue
        for asset in assets:
            github.delete_asset(asset["id"])
        row["assets"] = [a for a in row["assets"] if a not in assets]
        # The text goes with the files, so a failure further down cannot leave it behind.
        row["name"], row["body"] = title(release), body(release)
        github.update_release(row["id"], name=row["name"], body=row["body"])

    # A published file is never replaced: a difference means somebody has to look.
    for release in releases:
        row = owned.get(release.version)
        if row and not row["draft"] and (names := differing(row, release)):
            raise SyncError(
                f"{release.version}: the published file differs from the API: {', '.join(names)}")

    # New releases, drafts, and published releases that lack a file.
    pending = sorted(
        (r for r in releases
         if r.installer and (r.version not in owned or owned[r.version]["draft"]
                             or lacking(owned[r.version], r))),
        key=lambda r: r.order,
    )
    going_public = {
        r.version for r in pending if r.version not in owned or owned[r.version]["draft"]
    }

    # The newest release with an updater archive is the one the server's manifest names.
    newest_update = max(
        (r for r in releases if r.installer and r.updater), key=lambda r: r.order, default=None)
    if newest_update in pending:
        check_live_manifest(api, newest_update)

    with tempfile.TemporaryDirectory() as directory:
        # Verify every file that is about to be uploaded before the first one is published.
        paths = {}
        for release in pending:
            # Every release has its own latest.json, so every release has its own directory.
            place = os.path.join(directory, f"{release.number}-{release.build}")
            os.mkdir(place)
            for file in lacking(owned.get(release.version), release):
                if "url" in file:
                    log(f"verify {file['name']}")
                paths[release.version, file["name"]] = prepare(download, file, place)

        taken = {row["tag_name"] for row in github.list_releases()}
        for release in pending:
            row = owned.get(release.version)
            missing = lacking(row, release)
            if release.version in going_public:
                log(f"publish {release.version}")
            else:
                log(f"add {', '.join(f['name'] for f in missing)} to {release.version}")
            if dry_run:
                continue
            if row is None:
                tag = free_tag(github, taken, release)
                taken.add(tag)
                if github.tag_message(tag) is None:
                    github.create_tag(tag, f"Release {release.version}", release.released_at)
                row = github.create_draft(tag, title(release), body(release))
            for file in missing:
                old = find_asset(row, file["name"])
                if old:
                    github.delete_asset(old["id"])
                asset = github.upload_asset(
                    row["id"], paths[release.version, file["name"]], file["name"])
                if not is_same(asset, file):
                    raise SyncError(
                        f"{release.version}: the uploaded {file['name']} does not match")
            if release.version in going_public:
                github.update_release(
                    row["id"], draft=False, name=title(release), body=body(release),
                    make_latest="true" if release.version == latest.version else "false",
                )

    # Newest first. A release that got files in this run gets its text too, whatever the limit.
    completed = {r.version for r in pending} - going_public
    rewritten = waiting = 0
    for release in sorted(releases, key=lambda r: r.order, reverse=True):
        row = owned.get(release.version)
        if not row or not release.installer or release.version in going_public:
            continue
        wanted = {"name": title(release), "body": body(release)}
        if wanted["name"] != row["name"] or wanted["body"] != row["body"].replace("\r\n", "\n"):
            if release.version not in completed:
                if rewritten == MAX_REWRITES:
                    waiting += 1
                    continue
                rewritten += 1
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
    log(f"done: {len(releases)} offered, {len(going_public)} published, "
        f"{len(pending) - len(going_public)} completed, {len(withdrawn)} hidden"
        + (f", {waiting} texts wait for the next runs" if waiting else "")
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
                if response.status == 204:  # the manifest of a channel without an update
                    return response.status, {}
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
        "Download the app from the release page: the .dmg file for macOS, the .AppImage file for Linux.\n"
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
        content = next(kind for ending, kind in CONTENT_TYPES.items() if name.endswith(ending))
        return self._call("POST", url, extra=(
            "--header", f"Content-Type: {content}", "--input", path))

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
                        help=f"allow hiding, or removing Linux from, more than {MAX_HIDE} releases")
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
