#!/usr/bin/env python3
"""Check from outside what anybody gets from the newest release on GitHub.

The expected files come from the signed release.json of the release, not from the server: give the
one of the Mac, and one for each Linux build that joined the release. Without it the release must hold
no file of that build, which is what it looks like before it joins and after it is withdrawn. The
release API is asked one thing only: a build for x86-64 it offers without its release.json given is
a failure.
Reads only, without any credential. See docs/release-sync.md.
"""

import argparse
import hashlib
import json
import sys
import urllib.parse

import sync_releases as sync


def read(url):
    with sync.open_url(url) as response:
        return response.read(sync.MAX_SIZE)


def expected(releases):
    """What the release on GitHub has to hold, by file name, as the release.json files say."""
    versions = sorted({r["version"] for r in releases})
    if len(versions) != 1:
        raise ValueError(f"the release files are of two versions: {', '.join(versions)}")
    found = {
        (a["platform"], a["arch"], a["kind"]): a
        for release in releases for a in release["artifacts"]
    }
    if ("macos", "arm64", "installer") not in found:
        raise ValueError("no .dmg: the release file of the Mac is missing")
    wanted = [found["macos", "arm64", "installer"], found["macos", "arm64", "updater"]]
    linux = [found["linux", arch, "installer"] for arch, _, _ in sync.LINUX
             if ("linux", arch, "installer") in found]
    wanted += linux
    files = {a["path"].rsplit("/", 1)[1]: a for a in wanted}
    return versions[0], files, found["macos", "arm64", "updater"]["signature"], linux


def offers_x86(fetch, version):
    """Whether the release API offers a build of Linux for x86-64 in this version right now."""
    item = json.loads(fetch(f"{sync.API_BASE}/v1/releases/{urllib.parse.quote(version, safe='')}"))
    return any((a["platform"], a["arch"], a["kind"]) == ("linux", "x86_64", "installer")
               for a in item["artifacts"])


def check(fetch, repository, releases):
    """Every check as (passed, what it says)."""
    version, files, mac_signature, linux = expected(releases)
    given = any((a["platform"], a["arch"], a["kind"]) == ("linux", "x86_64", "installer")
                for release in releases for a in release["artifacts"])
    appimages = [a["path"].rsplit("/", 1)[1] for a in linux]
    signatures = {f"{name}.sig": a["signature"] for name, a in zip(appimages, linux)}
    names = sorted([*files, "latest.json", *signatures])
    results = []

    def say(passed, text):
        results.append((bool(passed), text))

    row = json.loads(fetch(f"https://api.github.com/repos/{repository}/releases/latest"))
    # The server is only asked the other way round: a build it offers must not go unchecked.
    if not given and offers_x86(fetch, version):
        say(False, "the API offers Linux for x86-64: give its release.json too")
    say(sync.marked_version(row) == version,
        f"the latest release is {version}: tag {row['tag_name']}")
    say(not row["draft"] and not row["prerelease"], "it is public, no draft, no prerelease")
    held = sorted(asset["name"] for asset in row["assets"])
    say(held == names, f"it holds exactly these files: {' '.join(names)} (holds: {' '.join(held)})")
    say(("**Linux beta" in row["body"]) == bool(linux)
        and (len(linux) < 2 or all(name in row["body"] for name in appimages)),
        f"its text {'names' if linux else 'does not name'} the Linux download")

    download = f"https://github.com/{repository}/releases/latest/download/"
    for name in names:
        try:
            data = fetch(download + name)
        except OSError as problem:
            say(False, f"{name} cannot be downloaded: {problem}")
            continue
        if name in files:
            say(hashlib.sha256(data).hexdigest() == files[name]["sha256"],
                f"{name} has the SHA-256 of the release")
        elif name in signatures:
            say(data == signatures[name].encode("ascii"), f"{name} is the signature of the release")
        else:
            manifest = json.loads(data)
            say(manifest["version"] == version
                and manifest["platforms"]["darwin-aarch64"]["signature"] == mac_signature,
                f"{name} names {version} with the signature of its archive")
    return results


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("release", nargs="+", type=argparse.FileType("r", encoding="utf-8"),
                        help="release.json of the Mac, and of Linux when it joined")
    parser.add_argument("--repo", default="diffgrove/diffgrove")
    options = parser.parse_args(arguments)
    try:
        releases = [json.load(file) for file in options.release]
        results = check(read, options.repo, releases)
    except (OSError, ValueError, KeyError) as problem:
        print(f"could not check: {problem!r}", file=sys.stderr)
        return 2
    for passed, text in results:
        print(f"{'OK  ' if passed else 'FAIL'} {text}")
    failed = sum(not passed for passed, _ in results)
    print(f"== result: {len(results) - failed} OK, {failed} FAIL")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
