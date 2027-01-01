# How releases get here

The workflow **Sync releases** (`.github/workflows/sync-releases.yml`) reads the public release API, downloads the files of each release, checks their size and SHA-256 and creates the GitHub Release with the notes. A release the API no longer offers is turned back into a **draft**, which hides it from everyone but maintainers. Nightly builds are not copied, and neither is a release for Linux alone. The workflow uses only its own `GITHUB_TOKEN`; there is no other secret, and no signing key.

## What a release holds

| File | What it is |
|---|---|
| `Diffgrove_X.Y.Z-B_aarch64.dmg` | The installer. |
| `Diffgrove_X.Y.Z-B_aarch64.app.tar.gz` | The archive the app updates itself from, the same bytes as on the Diffgrove server. |
| `latest.json` | The update manifest of this release, with the same content as the server's. Its download address points at the server. |
| `Diffgrove_X.Y.Z-B_aarch64.AppImage` | The Linux beta for ARM64, when the API offers it for this version. |
| `Diffgrove_X.Y.Z-B_aarch64.AppImage.sig` | Its signature, written from the API. |
| `Diffgrove_X.Y.Z-B_x86_64.AppImage` | The Linux beta for x86-64, when the API offers it for this version. |
| `Diffgrove_X.Y.Z-B_x86_64.AppImage.sig` | Its signature, written from the API. |

So `releases/latest/download/latest.json` is the manifest of the release marked "Latest". A release the API offers without an update archive gets the installer alone. The signature in `latest.json` is copied from the API; the app is what checks it.

Linux usually joins a release later than the Mac, ARM64 and x86-64 each on its own: the next run adds the two files of that build to the release that is there already, and the text then says which file is for which system. `latest.json` is for the Mac alone.

Every text ends with a line that links the licenses and the source code of the open source parts of the app. When the text of releases that are already public has to change, a run rewrites at most 10 of them, the newest first, says how many wait, and leaves their files alone. A release that gets a file in that run gets its text at once.

A new release stays a draft until it has all its files. A published release that lacks a file gets it, `latest.json` last. A published file that differs from the API is never replaced.

Before it uploads the newest `latest.json`, the run compares it with what the server answers at that moment (`GET /v1/updates/stable/latest.json`). If they differ, nothing is published. Withdrawn releases are hidden before this comparison, so it never keeps one public.

## Run it by hand

In the browser: **Actions → Sync releases → Run workflow**. Or:

```sh
gh workflow run sync-releases.yml --repo diffgrove/diffgrove
```

To see what it would do without writing anything (downloads and verifies every file of every release, well over a gigabyte):

```sh
python3 -B scripts/sync_releases.py --dry-run
```

Running it twice is safe: the second run changes nothing.

## Check a release from outside

After a release, check what anybody gets. The expected files come from the signed `release.json` of the release, not from the server. Give the one of the Mac, and one for each Linux build that joined the release; the release must hold no file of a Linux build whose `release.json` is not given, which is the check after a withdrawal. The script asks the API one thing only: an x86-64 build it offers without its `release.json` given is a failure.

```sh
python3 -B scripts/check_release.py path/to/mac/release.json
python3 -B scripts/check_release.py path/to/mac/release.json path/to/linux-arm64/release.json path/to/linux-x86_64/release.json
```

It downloads every file of the release without signing in. Exit status 0: all passed; 1: a check failed; 2: it could not check.

## Schedule

The workflow also runs by itself every hour, at minute 37. GitHub can start a scheduled run late, or skip it under load.

GitHub **turns a schedule off** in a public repository after 60 days without activity and sends an e-mail. Turn it on again in **Actions → Sync releases → Enable workflow**, or with `gh workflow enable sync-releases.yml --repo diffgrove/diffgrove`.

## Only Linux was withdrawn

The release stays public with the Mac files and the other Linux build. The next run removes the `.AppImage` and its `.sig` of the withdrawn build and takes it out of the text. As for hiding, it first asks the API for that one version, and it does not remove the files of more than two releases at once without **allow_bulk_hide**.

To do it at once, wait two minutes after the withdrawal and run the workflow by hand. By hand on GitHub instead (never before those two minutes, a run would upload the files again):

```sh
gh release delete-asset v1.2.3 Diffgrove_1.2.3-45_aarch64.AppImage --yes --repo diffgrove/diffgrove
gh release delete-asset v1.2.3 Diffgrove_1.2.3-45_aarch64.AppImage.sig --yes --repo diffgrove/diffgrove
```

For x86-64 the files end in `_x86_64.AppImage` and `_x86_64.AppImage.sig`.

## A release was withdrawn

The next run hides it, all its files at once, and the newest remaining release becomes "latest", with its own `latest.json`. To hide it at once, run the workflow by hand, but wait about two minutes after the withdrawal first: the public release list is cached, and a run that still reads the old list keeps the release published, or publishes it again if you have already hidden it by hand. When the release is restored, the next run publishes the same draft again.

**While the server is down** it cannot take the withdrawal, and the app may ask GitHub instead. In this order:

1. `gh workflow disable sync-releases.yml --repo diffgrove/diffgrove`, or a run after the server is back publishes the release again.
2. `gh release edit v1.2.3 --draft --repo diffgrove/diffgrove`, then check without signing in that the files cannot be downloaded.
3. When the server is back, withdraw the release there, wait two minutes and enable the workflow again.

**A build that must not be installed** is also deleted here, every file of it, not only the installer: `gh release delete-asset v1.2.3 <file> --repo diffgrove/diffgrove`. Withdraw it on the server first, or a run uploads the files again.

## When a run fails

The run stops and says why. Nothing is published that was not verified.

| Message | Meaning and what to do |
|---|---|
| `the release list answered …`, `the latest release answered …` (a 4xx or 5xx status, for example 502 or 530) | The server, or the way to it, is down or refuses the request. Nothing was changed. Run it again later; the next scheduled run does so anyway. |
| `the release list is empty` | Releases are switched off on the server, or the API is broken. Nothing was changed. If all releases really must disappear, hide them by hand. |
| `the list and the latest release disagree` | A release was being published during the run. Run it again. |
| `the update manifest answered …` | The server offers no update (204) or cannot answer. Withdrawn releases were hidden; nothing was published. Run it again later. |
| `latest.json would differ from the live update manifest` | The release list and the manifest disagree. Usually a release was being published or withdrawn during the run (the answers are cached for a minute), and the next run passes. If it stays, report it to the maintainers of the server. |
| `Linux files of … releases would be removed at once` | As the line below, for the Linux files. |
| `the list has no Linux file, the release itself … does not agree` | The API contradicts itself. Nothing was removed. Run again later. |
| `would be hidden at once` | More than two releases are missing from the API. Check the website. If it is intended, run again with **allow_bulk_hide**. |
| `is not listed but answers` | The API contradicts itself. Nothing was hidden. Run again later. |
| `the size does not match`, `the SHA-256 does not match` | The downloaded file is not the released one. Do not upload it by hand. Report it to the maintainers of the server. |
| `the published file differs from the API` | A file on GitHub and the API disagree; the message names it. Find out which is right before deleting anything; to copy it again, delete that file from the release and run again. |
| anything from GitHub, a timeout, a cancelled run | Run it again: it continues where it stopped. |

## Undo

- Stop the copying: `gh workflow disable sync-releases.yml --repo diffgrove/diffgrove`.
- Hide one release: `gh release edit v1.2.3 --draft --repo diffgrove/diffgrove` (a run publishes it again while the API still offers it, so stop the copying first).
