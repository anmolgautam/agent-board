# Branches and merging

This page explains where code lives, how a change moves from your own branch to a release, and who approves it. Commands assume you cloned from GitHub, so the remote is named `origin`.

## The branches

```
<developer-username>/dev ── PR ──► dev ── PR, for a release ──► main ──► tag, then publish by hand
                                    ▲                            ▲
                                    └── fix/…, feat/…, hotfix/…  └── hotfix/… (made from main,
                                        (made from dev)              only when very urgent)
```

| Branch | What it holds | Who pushes to it | Must it always work? |
| --- | --- | --- | --- |
| `main` | Released code. Each version tag such as `v0.5.0` points here. | Nobody directly. Only pull requests from `dev`, or from a `hotfix/…` branch when it is very urgent. | Yes |
| `dev` | Finished, tested work that is ready to release. | Nobody directly. Only pull requests. | Yes |
| `<developer-username>/dev` | One developer's own work: fixes, experiments, half-done ideas. | Only its owner. | No |
| `fix/<issue>-<name>`, `feat/<issue>-<name>` | One finished piece of work copied from a personal branch. | Its author. | Yes, before the pull request |
| `hotfix/<issue>-<name>` | An urgent fix for released code. | Its author. | Yes, before the pull request |

The one rule that keeps this safe: **if you would not release it today, it does not go into `dev`.** Because `dev` is always ready to release, it can go on to `main` whenever the owner decides to release, and an urgent fix can start from `dev` without carrying unfinished work into a release.

## Who approves what

- Every pull request into `dev` needs an approval from the code owner, @anmolgautam. [CODEOWNERS](../.github/CODEOWNERS) names him, and the `dev` ruleset requires a code owner's review.
- A commit pushed after the approval needs a new approval.
- Every pull request into `main` also needs an approval from the code owner: the `main` ruleset requires a code owner's review. For a pull request from `dev` this is a quick second look, because the full review happened on the way into `dev`. It matters most for a `hotfix/…` branch, which skips `dev`, and for any change to CI (`.github/`, the CI scripts and the lock files).
- CI fails a pull request into `main` that comes from any branch other than `dev` or `hotfix/…`.
- No pull request into `dev` or `main` can merge until the **All checks passed** check is green. That check fails when any CI job fails or is cancelled, and it is the only one the rulesets require.
- Nobody can push directly to `dev` or `main`, force-push them or delete them.

## Set up your own branch

Do this once. In every command on this page, put your GitHub username in place of `<developer-username>`, for example `git switch -c alex/dev origin/dev`.

```sh
git fetch origin
git switch -c <developer-username>/dev origin/dev
git push -u origin <developer-username>/dev
```

Push only to your own personal branch. GitHub does not enforce this on a personal-account repository, so it is a team agreement.

## Every day

Start by taking in what has been merged since yesterday, then work and commit as often as you like.

```sh
git switch <developer-username>/dev
git fetch origin
git merge origin/dev
```

CI runs when you push your branch. Its result is for your information and blocks nothing.

Keep one idea per commit, and put a fix and its test in the same commit or in neighbouring ones. Start the message with the issue number, for example `#42 Fix the select class`. Small, separate commits are what make the next step easy.

## Send finished work to `dev`

Before you open a pull request, take in `dev` and run the local checks from a clean checkout:

```sh
git fetch origin
git merge origin/dev
scripts/ci-local.sh
```

### When everything on your branch is ready

```sh
git push
gh pr create --base dev --head <developer-username>/dev --title "#42 Fix the select class"
```

### When only part of it is ready

Make a branch from `dev` and copy in only the finished commits, oldest first.

```sh
git fetch origin
git log --oneline origin/dev..<developer-username>/dev        # your commits that dev does not have
git switch -c fix/42-select-class origin/dev
git cherry-pick <commit> <commit>
scripts/ci-local.sh
git push -u origin fix/42-select-class
gh pr create --base dev --title "#42 Fix the select class"
```

The half-done work stays on `<developer-username>/dev`. After the merge, delete the feature branch and carry on. A later `git merge origin/dev` into your branch is usually clean, because Git sees the same change on both sides.

```sh
git switch <developer-username>/dev
git branch -D fix/42-select-class
git merge origin/dev
```

### In the pull request

Describe what changed and why, link the issue (`Fixes #42`), say how you tested it and name anything risky. When CI is green and @anmolgautam has approved, choose **Create a merge commit**.

Use merge commits, not squash, for pull requests from a personal branch. A squash copies your changes into one new commit that Git does not connect to your branch, so your next pull request shows the old work again and conflicts with itself.

## Move `dev` to `main`

Finished work waits on `dev` until the owner decides to release. Then open the pull request into `main`, with the new version and changelog entry already on `dev`. Merge it with a merge commit once its checks pass and the code owner has approved it.

```sh
gh pr create --base main --head dev --title "Release 0.5.0"
```

Each release adds a merge commit to `main` that `dev` does not have, so GitHub shows `dev` as some commits behind `main`. That is expected: right after a release the files are the same, and `git diff origin/main origin/dev` prints nothing.

## Release

Neither a merge into `main` nor a tag publishes anything. The owner publishes to PyPI by hand. To release, set `version` in `pyproject.toml` and add the release to [CHANGELOG.md](../CHANGELOG.md) through the usual path into `dev` and `main`, then tag `main`:

```sh
git fetch origin
git tag v0.5.0 origin/main
git push origin v0.5.0
```

The owner then builds, checks and uploads the packages by following [Publish Agent Board](release.md).

## Urgent fixes

Because `dev` is always ready to release, an urgent fix takes the same path as any other change, only faster.

```sh
git fetch origin
git switch -c hotfix/60-crash-on-start origin/dev
# fix, commit, run scripts/ci-local.sh
git push -u origin hotfix/60-crash-on-start
gh pr create --base dev --title "#60 Stop the crash on start"
```

After it merges into `dev`, move `dev` to `main` and tag a patch release such as `v0.5.1`.

### When it cannot wait for `dev`

If the fix cannot wait for the usual path through `dev`, make the hotfix from `main` and open the pull request straight into `main`. It still needs passing checks and the code owner's approval.

```sh
git fetch origin
git switch -c hotfix/60-crash-on-start origin/main
# fix, commit, run scripts/ci-local.sh
git push -u origin hotfix/60-crash-on-start
gh pr create --base main --title "#60 Stop the crash on start"
```

After it merges, tag the patch release, then bring the fix into `dev` at once, so the next move from `dev` to `main` does not leave it out:

```sh
gh pr create --base dev --head main --title "Bring the hotfix from main into dev"
```

## When something goes wrong

| What you see | What it means | What to do |
| --- | --- | --- |
| This branch has conflicts that must be resolved | `dev` changed the same lines as you | Run `git merge origin/dev` on your machine, fix the files `git status` lists, commit and push |
| The merge button is grey | CI is not green, or the approval is missing | The pull request page says which |
| The pull request shows work that was already merged | An earlier pull request from this branch was squashed | Ask for help before merging. Use merge commits from now on |
| `git cherry-pick` stops with a conflict | The copied commit depends on another one you left out | Run `git cherry-pick --abort`, then copy the missing commit too |
