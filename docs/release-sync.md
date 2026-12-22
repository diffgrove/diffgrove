# How releases get here

The workflow **Sync releases** (`.github/workflows/sync-releases.yml`) reads the public release API, downloads each installer, checks its size and SHA-256 and creates the GitHub Release with the notes. A release the API no longer offers is turned back into a **draft**, which hides it from everyone but maintainers. Nightly builds and other platforms are not copied. The workflow uses only its own `GITHUB_TOKEN`; there is no other secret.

## Run it by hand

In the browser: **Actions → Sync releases → Run workflow**. Or:

```sh
gh workflow run sync-releases.yml --repo diffgrove/diffgrove
```

To see what it would do without writing anything (downloads and verifies every file):

```sh
python3 -B scripts/sync_releases.py --dry-run
```

Running it twice is safe: the second run changes nothing.

## Schedule

The workflow also runs by itself every hour, at minute 23. GitHub can start a scheduled run late, or skip it under load.

GitHub **turns a schedule off** in a public repository after 60 days without activity and sends an e-mail. Turn it on again in **Actions → Sync releases → Enable workflow**, or with `gh workflow enable sync-releases.yml --repo diffgrove/diffgrove`.

## A release was withdrawn

The next run hides it, and the newest remaining release becomes "latest". To hide it at once, run the workflow by hand, but wait about two minutes after the withdrawal first: the public release list is cached, and a run that still reads the old list keeps the release published, or publishes it again if you have already hidden it by hand. When the release is restored, the next run publishes the same draft again.

## When a run fails

The run stops and says why. Nothing is published that was not verified.

| Message | Meaning and what to do |
|---|---|
| `the release list answered …`, `the latest release answered …` (a 4xx or 5xx status, for example 502 or 530) | The server, or the way to it, is down or refuses the request. Nothing was changed. Run it again later; the next scheduled run does so anyway. |
| `the release list is empty` | Releases are switched off on the server, or the API is broken. Nothing was changed. If all releases really must disappear, hide them by hand. |
| `the list and the latest release disagree` | A release was being published during the run. Run it again. |
| `would be hidden at once` | More than two releases are missing from the API. Check the website. If it is intended, run again with **allow_bulk_hide**. |
| `is not listed but answers` | The API contradicts itself. Nothing was hidden. Run again later. |
| `the size does not match`, `the SHA-256 does not match` | The downloaded file is not the released one. Do not upload it by hand. Report it to the maintainers of the server. |
| `the published file differs from the API` | A file on GitHub and the API disagree. Find out which is right before deleting anything; to copy it again, delete the asset from that release, set the release to draft and run again. |
| anything from GitHub, a timeout, a cancelled run | Run it again: it continues where it stopped. |

## Undo

- Stop the copying: `gh workflow disable sync-releases.yml --repo diffgrove/diffgrove`.
- Hide one release: `gh release edit v1.2.3 --draft --repo diffgrove/diffgrove` (a run publishes it again while the API still offers it, so stop the copying first).
