# Publish Agent Board

The owner publishes from a clean checkout of the reviewed release commit on `main`. Use Python 3.12 or later. Set the release version in `pyproject.toml` before building. PyPI and TestPyPI use separate accounts and credentials. Keep publishing credentials in your local credential manager or enter them at Twine's hidden prompt.

## Build and check

Run these commands from the repository root in the same shell. They build the wheel from the source distribution and keep both files together for the two uploads.

```sh
release_dir=$(mktemp -d)
python3 -m venv "$release_dir/tools"
release_python="$release_dir/tools/bin/python"
"$release_python" -m pip install build twine pytest
"$release_python" -m pytest -q --noconftest tests/packaging_smoke.py
"$release_python" -m build --outdir "$release_dir/dist" .
"$release_python" -m twine check --strict "$release_dir"/dist/*
release_version=$("$release_python" -c 'import tomllib; print(tomllib.loads(open("pyproject.toml").read())["project"]["version"])')
```

The smoke test builds both archives, checks the packaged skill, web bundle and templates, installs the wheel with its dependencies into a fresh virtual environment, checks `board --version`, and starts and stops a disposable board.

## Rehearse on TestPyPI

Upload the artifacts and download the wheel by name from TestPyPI. Compare it with the local artifact, then install that wheel with runtime dependencies from PyPI.

```sh
"$release_python" -m twine upload --repository testpypi "$release_dir"/dist/*
"$release_python" -m pip download --no-deps --only-binary=:all: \
  --index-url https://test.pypi.org/simple/ --dest "$release_dir/from-test" \
  "agent-board-cli==$release_version"
cmp "$release_dir"/dist/*.whl "$release_dir"/from-test/*.whl
python3 -m venv "$release_dir/check"
"$release_dir/check/bin/python" -m pip install --index-url https://pypi.org/simple/ \
  "$release_dir"/from-test/*.whl
"$release_dir/check/bin/board" --version
```

Confirm the printed version matches the release. If an artifact needs a change, choose a new version and repeat from the build step.

## Publish to PyPI

Use the same checked files. Run the final install check in a fresh pipx environment so it verifies the public distribution.

```sh
"$release_python" -m twine upload --repository pypi "$release_dir"/dist/*
PIPX_HOME="$release_dir/pipx" PIPX_BIN_DIR="$release_dir/bin" \
  pipx install --index-url https://pypi.org/simple/ "agent-board-cli==$release_version"
"$release_dir/bin/board" --version
```

The packaging guide covers distribution metadata and upload credentials. [Packaging Python Projects](https://packaging.python.org/en/latest/tutorials/packaging-projects/) · [Using TestPyPI](https://packaging.python.org/en/latest/guides/using-testpypi/)
