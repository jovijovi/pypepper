# Release

Publish PyPepper to [PyPI](https://pypi.org/project/pypepper/) by pushing a Git tag. The package version in [`pyproject.toml`](https://github.com/jovijovi/pypepper/blob/main/pyproject.toml) is authoritative; the tag must match it.

## One-time setup

Do this once before the first tag-triggered release.

### GitHub

1. Open the repository **Settings → Environments**.
2. Create an environment named `pypi` (optional: restrict who can deploy).

### PyPI Trusted Publisher

1. Sign in to [PyPI](https://pypi.org/) as a project owner/maintainer of `pypepper`.
2. Open **Publishing** for the project (or pending publisher if the next version is new).
3. Add a **Trusted Publisher** (GitHub):
   - Owner: `jovijovi`
   - Repository: `pypepper`
   - Workflow name: `publish.yml`
   - Environment name: `pypi`

No long-lived API token is stored in the repository. A local `.pypirc` (gitignored and listed in `.dockerignore`) is only for manual uploads. If that file is exposed or you suspect a leak, revoke the token on PyPI / TestPyPI, create a new project-scoped token, and update your local `.pypirc`.

## Release checklist

1. Bump `version` in `pyproject.toml` and `_FALLBACK_VERSION` in `pypepper/__init__.py`, then run `uv lock` to refresh `uv.lock`.
2. Update [`CHANGELOG.md`](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md) and promote verified changes along the three-branch flow (`dev` → `dev-ci` CI gate → `main`).
3. On the release commit (usually `main` tip):

```shell
git tag vX.Y.Z
git push origin vX.Y.Z
```

Example: if `pyproject.toml` has `version = "0.8.0"`, the tag must be `v0.8.0`.

4. Watch **Actions → Publish to PyPI**. The workflow runs lint, docs, dependency audit (`scripts/pip_audit.py`), and core-only install verification (`scripts/check_core_imports.py`) on Python 3.13, then pretest on **Python 3.11 and 3.14** (sample ends of the supported range); the `publish` job verifies `twine check --strict dist/*` before upload with package-scoped Trusted Publisher permissions. A failing check, pretest, or tag/`pyproject.toml` version mismatch blocks upload.
5. Confirm the version on [https://pypi.org/project/pypepper/](https://pypi.org/project/pypepper/).

## Manual fallback

Local publish (uses your machine credentials / `.pypirc`; prefer Trusted Publisher for tagged releases):

```shell
make publish-test   # TestPyPI
make publish        # PyPI
```

Automated TestPyPI publishing from tags is not configured; use `make publish-test` when needed.
