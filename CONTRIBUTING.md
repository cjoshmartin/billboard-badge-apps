# Contributing

## PR titles set the badge's version

A merge to `main` that changes what goes on the photo badge makes a release by itself (D-29; [`remote/RELEASING.md`](remote/RELEASING.md)), and the badge installs it. Its version number comes from the **titles of the PRs** in it, in the [Conventional Commits](https://www.conventionalcommits.org/) style:

| Title | Version | Use it for |
|---|---|---|
| `fix: …` | patch: 1.2.0 → 1.2.1 | a bug fix |
| `feat: …` | minor: 1.2.0 → 1.3.0 | something new |
| `feat!: …`, `fix!: …` (any `type!:`), or a line in the PR description starting `BREAKING CHANGE:` | major: 1.2.0 → 2.0.0 | a change that needs something done by hand, for example a new settings format, or code that also needs a USB install |
| anything else (`docs: …`, `chore: …`, no prefix) | patch | |

A scope is fine: `feat(photos): …`. When several PRs land in one release, the biggest bump wins.

The title is what counts, so set it before merging (it's the PR's title, not the commit messages). Use **Create a merge commit** or **Squash and merge**: the release finds the PR either way. A commit pushed straight to `main` uses its own first line the same way.

PRs that only touch docs, the bridge, tests or `tools/` make no release, whatever their title.

## The rest

* Phases, briefs and handoffs: [`docs/phases/README.md`](docs/phases/README.md).
* Keep the README in sync with any feature change, in the same PR.
* This repo is public: no Immich address, tokens, LAN IPs, Wi-Fi names or real photos in git.
