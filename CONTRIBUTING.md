# Contributing to Agent Board

Start with a small issue describing the behavior you want to change and how someone would notice the difference. Discuss changes to commands, state transitions or storage before implementing them. For sensitive reports, follow [SECURITY.md](SECURITY.md).

## Prepare your checkout

Use Python 3.12 or newer and Git. Create a virtual environment in your checkout and install the development dependencies.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

The hash-locked CI dependencies live in [requirements](requirements/). For interface changes, use the Node version in [web-v2/.nvmrc](web-v2/.nvmrc).

## Make and test a change

- Work on a dedicated branch and open your pull request into `dev`. [Branches and merging](docs/branching.md) explains the branches, who approves and how a change reaches a release. When several agents work together, give each builder a separate worktree and agree on file ownership.
- Write a failing regression test, check why it fails, then make it pass. Use a temporary database and isolated home and state directories. Keep tests independent of any running board.
- Keep state changes, events and inbox entries in one transaction. Use the injectable clock in tests and give waits, retries and lists a bound.
- Annotate public functions. Use specific board errors and stable error codes. Limit logs to codes, IDs and counts.
- Keep credentials, sign-in links, private paths and real message text out of issues, fixtures, logs and screenshots. Avoid opening private configuration files.

Run the Python checks from the repository root.

```bash
python -m ruff check .
python -m mypy --strict
python -m pytest -q --cov=agent_board --cov-fail-under=86
```

For changes in the React interface, run the checks in its directory.

```bash
cd web-v2
npm ci
npx vitest run
npx tsc -b
npm run build
```

From the repository root, `scripts/build-web.sh` rebuilds the browser assets shipped in the Python package. Include the resulting changes to `src/agent_board/web_dist` with interface changes. From a clean checkout, run `scripts/ci-local.sh --help` for the Python and Node requirements of the complete local CI runner.

## Submit for review

Use small commits with imperative titles. Use your own name and email in your Git identity and any author trailer. The maintainer's footer below is reserved for the maintainer's own commits. For maintainer-authored changes made with Codex, use the following footer.

```text
Authored-By: Anmol Gautam <anmolgautam2428@gmail.com>
Assisted-By: Codex
```

For maintainer-authored Claude changes, use `Assisted-By: Claude <noreply@anthropic.com>` on the second line. Describe the behavior, the checks you ran, exact results and any limitations in the pull request. Ask someone else to review the proposed commit and leave the merge to the maintainer.

## Release checklist for maintainers

- Install the candidate in a fresh virtual environment, run the [walkthrough](docs/guide.md#try-a-complete-task) and check the owner page on a disposable board.
- Run the Python and web checks, review the release notes and verify that the license and skill are present in the package.
- Enable private vulnerability reporting on the public repository before inviting reports.
- After the first green CI run on the public repository, switch the README's static workflow badge to the live status badge.
