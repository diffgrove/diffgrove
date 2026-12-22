# How releases get here

The workflow **Sync releases** (`.github/workflows/sync-releases.yml`) reads the public release API, downloads the files of each release, checks their size and SHA-256 and creates the GitHub Release with the notes. A release the API no longer offers is turned back into a **draft**, which hides it from everyone but maintainers. Nightly builds and other platforms are not copied. The workflow uses only its own `GITHUB_TOKEN`; there is no other secret, and no signing key.

## What a release holds

| File | What it is |
|---|---|
| `Diffgrove_X.Y.Z-B_aarch64.dmg` | The installer. |
| `Diffgrove_X.Y.Z-B_aarch64.app.tar.gz` | The archive the app updates itself from, the same bytes as on the Diffgrove server. |
| `latest.json` | The update manifest of this release, with the same content as the server's. Its download address points at the server. |

So `releases/latest/download/latest.json` is the manifest of the release marked "Latest". A release the API offers without an update archive gets the installer alone. The signature in `latest.json` is copied from the API; the app is what checks it.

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

## Schedule

The workflow also runs by itself every hour, at minute 37. GitHub can start a scheduled run late, or skip it under load.

GitHub **turns a schedule off** in a public repository after 60 days without activity and sends an e-mail. Turn it on again in **Actions → Sync releases → Enable workflow**, or with `gh workflow enable sync-releases.yml --repo diffgrove/diffgrove`.

## A release was withdrawn

The next run hides it, all its files at once, and the newest remaining release becomes "latest", with its own `latest.json`. To hide it at once, run the workflow by hand, but wait about two minutes after the withdrawal first: the public release list is cached, and a run that still reads the old list keeps the release published, or publishes it again if you have already hidden it by hand. When the release is restored, the next run publishes the same draft again.

**While the server is down** it cannot take the withdrawal, and the app may ask GitHub instead. In this order:

1. `gh workflow disable sync-releases.yml --repo diffgrove/diffgrove`, or a run after the server is back publishes the release again.
2. `gh release edit v1.2.3 --draft --repo diffgrove/diffgrove`, then check without signing in that the files cannot be downloaded.
3. When the server is back, withdraw the release there, wait two minutes and enable the workflow again.

**A build that must not be installed** is also deleted here, all three files, not only the installer: `gh release delete-asset v1.2.3 <file> --repo diffgrove/diffgrove`. Withdraw it on the server first, or a run uploads the files again.

## When a run fails

The run stops and says why. Nothing is published that was not verified.

| Message | Meaning and what to do |
|---|---|
| `the release list answered …`, `the latest release answered …` (a 4xx or 5xx status, for example 502 or 530) | The server, or the way to it, is down or refuses the request. Nothing was changed. Run it again later; the next scheduled run does so anyway. |
| `the release list is empty` | Releases are switched off on the server, or the API is broken. Nothing was changed. If all releases really must disappear, hide them by hand. |
| `the list and the latest release disagree` | A release was being published during the run. Run it again. |
| `the update manifest answered …` | The server offers no update (204) or cannot answer. Withdrawn releases were hidden; nothing was published. Run it again later. |
| `latest.json would differ from the live update manifest` | The release list and the manifest disagree. Usually a release was being published or withdrawn during the run (the answers are cached for a minute), and the next run passes. If it stays, report it to the maintainers of the server. |
| `would be hidden at once` | More than two releases are missing from the API. Check the website. If it is intended, run again with **allow_bulk_hide**. |
| `is not listed but answers` | The API contradicts itself. Nothing was hidden. Run again later. |
| `the size does not match`, `the SHA-256 does not match` | The downloaded file is not the released one. Do not upload it by hand. Report it to the maintainers of the server. |
| `the published file differs from the API` | A file on GitHub and the API disagree; the message names it. Find out which is right before deleting anything; to copy it again, delete that file from the release and run again. |
| anything from GitHub, a timeout, a cancelled run | Run it again: it continues where it stopped. |

## Undo

- Stop the copying: `gh workflow disable sync-releases.yml --repo diffgrove/diffgrove`.
- Hide one release: `gh release edit v1.2.3 --draft --repo diffgrove/diffgrove` (a run publishes it again while the API still offers it, so stop the copying first).
