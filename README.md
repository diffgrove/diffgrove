<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo-light.svg" alt="Diffgrove logo" width="80">
  </picture>
</p>

<h1 align="center">Diffgrove</h1>

<p align="center">
  A Git client for macOS for developers who run several coding agents in worktrees<br>
  and want to review and commit that work themselves.
</p>

<p align="center">
  <a href="https://github.com/diffgrove/diffgrove/releases/latest"><img src="assets/download.svg" alt="Download Diffgrove for macOS" width="240" height="48"></a>
</p>

<p align="center">
  <a href="https://diffgrove.dev">Website</a> ·
  <a href="https://diffgrove.dev/docs">Documentation</a> ·
  <a href="https://github.com/diffgrove/diffgrove/releases">Release notes</a> ·
  <a href="https://github.com/diffgrove/diffgrove/issues/new/choose">Report a bug</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/review-dark.png">
  <img src="assets/review-light.png" alt="Reviewing a change hunk by hunk while the diff stays live">
</picture>

**Diffgrove is not open source.** The source code of the app is not public. This repository holds the release notes, the downloads and the issue tracker. The app includes open source software: [licenses and source code of those parts](https://diffgrove.dev/open-source).

## What it does

- **Live review.** The diff follows the files on disk while an agent is still writing. Watching takes no Git locks, so it does not get in the agent's way.
- **Review by hunk.** Mark what you have read. A mark belongs to the content: if a hunk changes, it is unread again, and **New only** hides what you have already reviewed.
- **Curated commits.** Commit the hunks or single lines you choose. The rest stays in your working copy.
- **Comments back to the agent.** Write comments on lines of the diff and send them to a connected Claude Code or Codex session as one review.
- **Worktrees.** See every worktree of a project and what changed in it, and clean up the ones you no longer need.
- **GitLab merge requests and pipelines.** Review them in the same app. Git works with any remote, GitHub included; GitHub pull requests are not supported yet.
- **History, conflicts and undo.** Browse history, resolve conflicts and take back many operations with <kbd>⌘Z</kbd>. A push cannot be undone.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/commit-dark.png">
  <img src="assets/commit-light.png" alt="Choosing the lines of one commit; the rest is listed as left out">
</picture>

<sub>Pictures of version 1.10.0 with a demo repository.</sub>

## Requirements

- macOS 26 or later
- A Mac with Apple silicon

Git comes with the app. For Linux there is a beta for Ubuntu 24.04 on ARM64 that does less than the Mac app; its file and its limits are in the [releases](https://github.com/diffgrove/diffgrove/releases) here. Linux on x86-64 and Windows are planned, without a date; support for Intel Macs is not promised. Details: [system requirements](https://diffgrove.dev/docs/system-requirements).

## Install

1. Download the `.dmg` file of the [latest release](https://github.com/diffgrove/diffgrove/releases/latest).
2. Check its SHA-256 (below).
3. Open it and drag Diffgrove to Applications.

The current release is signed with a Developer ID and notarized by Apple. The app looks for new versions on the Diffgrove server, and in the releases of this repository when the server does not answer; it downloads a new version from here first. You can turn the check off in **Settings › Updates**. More: [install guide](https://diffgrove.dev/docs/install).

### Check the download

```sh
shasum -a 256 ~/Downloads/Diffgrove_*_aarch64.dmg
```

The result must be the same as the **SHA-256** in the notes of that release, which is also shown on [diffgrove.dev/download](https://diffgrove.dev/download) for the current version. If it differs, do not open the file and [tell us](SECURITY.md).

## What is free

Diffgrove is free to download and use, for personal and commercial work, and Git features need no account. Plans and their limits are described on the [pricing page](https://diffgrove.dev/pricing).

## Privacy

Your code and diffs never go to the Diffgrove server, and the app has no telemetry, analytics or crash reporting. If you turn on AI review, ask about a change or hand work to an agent, the Claude Code or Codex you installed sends what it reads to its own provider under your account. Full text: [privacy](https://diffgrove.dev/privacy).

## Help and bug reports

- **A bug or an idea:** [open an issue](https://github.com/diffgrove/diffgrove/issues/new/choose). The tracker is public, so read [what not to paste](CONTRIBUTING.md#what-not-to-paste).
- **A question or your account:** see [SUPPORT.md](SUPPORT.md).
- **A security problem:** report it privately, see [SECURITY.md](SECURITY.md).

## Documentation

[Documentation](https://diffgrove.dev/docs) · [Install](https://diffgrove.dev/docs/install) · [System requirements](https://diffgrove.dev/docs/system-requirements) · [Troubleshooting and FAQ](https://diffgrove.dev/docs/troubleshooting-and-faq) · [Security](https://diffgrove.dev/security) · [Privacy](https://diffgrove.dev/privacy) · [Terms](https://diffgrove.dev/terms)
